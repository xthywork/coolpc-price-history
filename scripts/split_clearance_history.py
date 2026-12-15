"""一次性修復：把歷史資料中混在一般商品裡的福利品拆成獨立商品。

背景見 migrations/versions/0008_product_names_clearance.py。migration 只依
「商品目前所在分類」標記 product_names.is_clearance；曾在一般分類與「福利品
出清」之間出現過的同名商品，價格歷史已經混在一起，資料庫本身分不出每一筆
來自哪個分類，只能回頭讀原始 HTML。

做法（全部是確定性規則）：
1. 掃描所有成功快照的原始 HTML，記錄每個名稱出現在福利品／一般分類的情形。
2. 依掃描結果校正每個名稱的 is_clearance（只出現在福利品 → True）。
3. 同一名稱兩種分類都出現過：原商品保留為一般商品，另建福利品商品，
   並把來自福利品列表的價格紀錄移過去。同一份快照中，某商品的價格紀錄
   是依 HTML 出現順序寫入的（id 遞增），所以第 k 筆紀錄對應該商品在 HTML
   中的第 k 次出現。
4. 重新計算兩邊的目前價格、狀態、分類、最後出現時間與是否上架。

用法（先停掉抓取排程，並先備份資料庫）：
    uv run python scripts/split_clearance_history.py            # 只報告
    uv run python scripts/split_clearance_history.py --apply    # 實際寫入
"""
from __future__ import annotations

import argparse
import collections
import sys

from coolpc.db.models import (
    PriceHistory, Product, ProductName, ScrapeSnapshot,
)
from coolpc.db.session import get_engine, get_session_factory
from coolpc.ingest.service import (
    get_or_create_category, get_or_create_subcategory, guess_brand, guess_model,
    is_clearance_category,
)
from coolpc.parser.html_parser import parse_html


def scan(session):
    """回傳 {snapshot_id: [(name, is_clearance, product), ...]}（依 HTML 順序）。"""
    snapshots = (
        session.query(ScrapeSnapshot)
        .filter(ScrapeSnapshot.status.in_(["success", "partial"]))
        .order_by(ScrapeSnapshot.fetched_at)
        .all()
    )
    listings = {}
    for i, snap in enumerate(snapshots, 1):
        with open(snap.raw_html_path, "rb") as f:
            parsed = parse_html(f.read())
        if parsed.fetched_at != snap.fetched_at:
            raise SystemExit(f"快照 {snap.id} 的 HTML 估價時間不符：{parsed.fetched_at}")
        listings[snap.id] = (snap, [(p.name, is_clearance_category(p.category_name), p)
                                    for p in parsed.products])
        if i % 100 == 0:
            print(f"  已掃描 {i}/{len(snapshots)} 份", file=sys.stderr)
    return listings


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="實際寫入資料庫")
    args = ap.parse_args()

    session = get_session_factory(get_engine())()
    listings = scan(session)
    latest_snapshot_id = max(listings, key=lambda sid: listings[sid][0].fetched_at)

    kinds = collections.defaultdict(set)  # name -> {True, False}
    for _, items in listings.values():
        for name, clearance, _ in items:
            kinds[name].add(clearance)

    # 2. 校正 is_clearance
    fixed_flags = 0
    for pn in session.query(ProductName).all():
        k = kinds.get(pn.name)
        if not k:
            continue
        if k == {True, False} and session.query(ProductName).filter_by(name=pn.name).count() > 1:
            continue  # 已拆分過：一般與福利品兩筆名稱各自正確
        want = k == {True}
        if pn.is_clearance != want:
            pn.is_clearance = want
            fixed_flags += 1
    session.flush()
    print(f"校正 is_clearance：{fixed_flags} 個名稱")

    # 3. 拆開兩種分類都出現過的名稱
    mixed = sorted(n for n, k in kinds.items() if k == {True, False})
    moved_total = split_count = 0
    for name in mixed:
        if session.query(ProductName).filter_by(name=name, is_clearance=True).count():
            print(f"已拆分過，略過：{name}")
            continue
        normal_pn =session.query(ProductName).filter_by(name=name, is_clearance=False).one()
        product = session.get(Product, normal_pn.product_id)
        other_names = {pn.name for pn in session.query(ProductName).filter_by(product_id=product.id)}

        clearance_seen = []  # (snapshot, parsed_product, price_history_row)
        normal_seen = []
        for sid, (snap, items) in listings.items():
            mine = [(n, c, p) for n, c, p in items if n in other_names]
            if not any(n == name and c for n, c, _ in mine):
                if any(n == name for n, _, _ in mine):
                    normal_seen.append((snap, [p for n, c, p in mine if n == name][-1], None))
                continue
            rows = (session.query(PriceHistory)
                    .filter_by(product_id=product.id, snapshot_id=sid)
                    .order_by(PriceHistory.id).all())
            if len(rows) != len(mine):
                raise SystemExit(f"{name}：快照 {sid} 價格紀錄 {len(rows)} 筆，HTML 出現 {len(mine)} 次，無法對應")
            for (n, c, p), row in zip(mine, rows):
                if row.price != p.price:
                    raise SystemExit(f"{name}：快照 {sid} 價格 {row.price} 與 HTML {p.price} 不符")
                if n == name and c:
                    clearance_seen.append((snap, p, row))
                elif n == name:
                    normal_seen.append((snap, p, row))

        first, last = clearance_seen[0], clearance_seen[-1]
        cat = get_or_create_category(session, last[1].category_name)
        sub = get_or_create_subcategory(session, cat, last[1].subcategory_name)
        clearance_product = Product(
            category_id=cat.id, subcategory_id=sub.id, current_name=name,
            brand=guess_brand(name), model=guess_model(name),
            current_status=last[2].status, current_price=last[2].price,
            is_active=last[0].id == latest_snapshot_id, last_seen_at=last[0].fetched_at,
            created_at=first[0].fetched_at,
        )
        session.add(clearance_product)
        session.flush()
        session.add(ProductName(product_id=clearance_product.id, name=name, is_clearance=True,
                                first_seen_at=first[0].fetched_at, last_seen_at=last[0].fetched_at))
        for _, _, row in clearance_seen:
            row.product_id = clearance_product.id
        moved_total += len(clearance_seen)
        split_count += 1
        session.flush()

        # 原商品重新以剩下的價格紀錄計算目前狀態
        latest_row = (session.query(PriceHistory).filter_by(product_id=product.id)
                      .order_by(PriceHistory.scraped_at.desc(), PriceHistory.id.desc()).first())
        product.current_price = latest_row.price
        product.current_status = latest_row.status
        product.last_seen_at = latest_row.scraped_at
        product.is_active = latest_row.snapshot_id == latest_snapshot_id
        last_normal = [p for snap, p, _ in normal_seen if snap.fetched_at == latest_row.scraped_at]
        if last_normal:
            ncat = get_or_create_category(session, last_normal[-1].category_name)
            product.category_id = ncat.id
            product.subcategory_id = get_or_create_subcategory(
                session, ncat, last_normal[-1].subcategory_name).id
        if normal_seen:
            normal_pn.first_seen_at = normal_seen[0][0].fetched_at
            normal_pn.last_seen_at = normal_seen[-1][0].fetched_at
        session.flush()
        print(f"拆分 #{product.id} → 福利品 #{clearance_product.id}：移動 {len(clearance_seen)} 筆，"
              f"一般 {product.current_price} 元（上架 {product.is_active}），"
              f"福利品 {clearance_product.current_price} 元（上架 {clearance_product.is_active}）  {name}")

    print(f"共拆分 {split_count} 個商品，移動 {moved_total} 筆價格紀錄")
    if args.apply:
        session.commit()
        print("已寫入資料庫")
    else:
        session.rollback()
        print("未寫入（加上 --apply 才會寫入）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
