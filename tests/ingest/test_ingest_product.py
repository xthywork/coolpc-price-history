import datetime
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from coolpc.db.models import Base, Product, ProductName, PriceHistory
from coolpc.ingest.service import (
    get_or_create_category, get_or_create_subcategory, ingest_product,
    guess_brand, guess_model,
)
from coolpc.parser.models import ParsedProduct

def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return Session(engine)

def test_ingest_new_product_creates_all_records():
    session = _session()
    t0 = datetime.datetime(2026, 2, 1, 21, 40)
    cat = get_or_create_category(session, "顯示卡VGA")
    sub = get_or_create_subcategory(session, cat, "NVIDIA")
    parsed = ParsedProduct(category_name="顯示卡VGA", subcategory_name="NVIDIA",
                            name="ASUS DUAL-RTX3050-O6G", price=7990, status=None, badges="◆ ★")
    product, is_new, delta = ingest_product(session, parsed, cat, sub, t0, snapshot_id=1)
    session.flush()

    assert is_new is True
    assert delta == 0
    assert product.current_price == 7990
    assert session.query(ProductName).filter_by(name="ASUS DUAL-RTX3050-O6G").count() == 1
    assert session.query(PriceHistory).filter_by(product_id=product.id).count() == 1

def test_ingest_existing_product_updates_price_and_reactivates():
    session = _session()
    t0 = datetime.datetime(2026, 2, 1, 21, 40)
    t1 = datetime.datetime(2026, 2, 2, 0, 0)
    cat = get_or_create_category(session, "顯示卡VGA")
    sub = get_or_create_subcategory(session, cat, "NVIDIA")
    parsed = ParsedProduct(category_name="顯示卡VGA", subcategory_name="NVIDIA",
                            name="ASUS DUAL-RTX3050-O6G", price=7990, status=None, badges="◆ ★")
    product, _, _ = ingest_product(session, parsed, cat, sub, t0, snapshot_id=1)
    session.flush()
    product.is_active = False  # 模擬曾經下架

    parsed2 = ParsedProduct(category_name="顯示卡VGA", subcategory_name="NVIDIA",
                             name="ASUS DUAL-RTX3050-O6G", price=8490, status=None, badges="◆ ★ 熱賣")
    product2, is_new2, delta2 = ingest_product(session, parsed2, cat, sub, t1, snapshot_id=2)
    session.flush()

    assert is_new2 is False
    assert product2.id == product.id
    assert delta2 == 500
    assert product2.current_price == 8490
    assert product2.is_active is True
    assert product2.last_seen_at == t1
    assert session.query(ProductName).count() == 1  # 沒有新增歷史名稱
    assert session.query(PriceHistory).filter_by(product_id=product.id).count() == 2

def test_guess_brand_matches_known_prefix():
    assert guess_brand("ASUS DUAL-RTX3050-O6G") == "ASUS"
    assert guess_brand("微星 N730-2GD3V3") == "微星"
    assert guess_brand("不知名品牌的東西") is None

def test_guess_model_extracts_bracket_code():
    assert guess_model("ASUS【H-V500MV-31315U042W】i3-1315U") == "H-V500MV-31315U042W"
    assert guess_model("沒有型號代碼的商品") is None


# ---- 福利品分開處理：福利品出清分類的同名商品視為不同商品 ----

from coolpc.ingest.service import is_clearance_category


def _ingest(session, category, name, price, t, snapshot_id, sub="", status=None):
    cat = get_or_create_category(session, category)
    subcat = get_or_create_subcategory(session, cat, sub)
    parsed = ParsedProduct(category_name=category, subcategory_name=sub,
                           name=name, price=price, status=status, badges=None)
    product, is_new, delta = ingest_product(session, parsed, cat, subcat, t, snapshot_id=snapshot_id)
    session.flush()
    return product, is_new, delta


def _cat_name(session, product):
    from coolpc.db.models import Category
    return session.get(Category, product.category_id).name


def test_is_clearance_category():
    assert is_clearance_category("福利品出清") is True
    assert is_clearance_category("螢幕｜投影機｜壁掛") is False


def test_clearance_listing_with_same_name_is_a_separate_product():
    session = _session()
    t0 = datetime.datetime(2026, 12, 15, 9, 50)
    name = "｛Acer SA273 P1｝〈1A1H/IPS/144Hz/含喇叭/白色〉"
    normal, new1, _ = _ingest(session, "螢幕｜投影機｜壁掛", name, 2999, t0, 1)
    clearance, new2, _ = _ingest(session, "福利品出清", name, 2899, t0, 1)

    assert new1 is True and new2 is True
    assert normal.id != clearance.id
    assert normal.current_price == 2999
    assert clearance.current_price == 2899
    assert _cat_name(session, normal) == "螢幕｜投影機｜壁掛"
    assert _cat_name(session, clearance) == "福利品出清"
    names = session.query(ProductName).filter_by(name=name).all()
    assert {(n.product_id, n.is_clearance) for n in names} == {(normal.id, False), (clearance.id, True)}
    assert session.query(PriceHistory).filter_by(product_id=normal.id).count() == 1
    assert session.query(PriceHistory).filter_by(product_id=clearance.id).count() == 1


def test_clearance_and_normal_histories_stay_separate_over_time():
    session = _session()
    t0 = datetime.datetime(2026, 12, 14, 22, 41)
    t1 = datetime.datetime(2026, 12, 15, 9, 50)
    name = "｛AOC 22B15H2｝〈1A1H/IPS/120Hz〉"
    clearance, _, _ = _ingest(session, "福利品出清", name, 1990, t0, 1)
    # 下一份報價只剩一般分類：要建立一般商品，不可沿用福利品
    normal, is_new, delta = _ingest(session, "螢幕｜投影機｜壁掛", name, 2490, t1, 2)
    assert is_new is True and delta == 0
    assert normal.id != clearance.id
    assert clearance.current_price == 1990
    assert _cat_name(session, clearance) == "福利品出清"
    # 福利品再次出現：回到原本的福利品商品
    again, is_new3, delta3 = _ingest(session, "福利品出清", name, 1890, t1, 2)
    assert again.id == clearance.id and is_new3 is False and delta3 == -100
