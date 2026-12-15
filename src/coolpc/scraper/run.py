from __future__ import annotations
import datetime
import glob
import json
import os
from sqlalchemy.orm import sessionmaker, Session
from coolpc.db.session import get_engine, get_session_factory
from coolpc.db.models import ScrapeSnapshot
from coolpc.parser.html_parser import parse_html
from coolpc.parser.models import ParseError
from coolpc.ingest.service import ingest_snapshot
from coolpc.scraper.fetcher import fetch_html, save_raw_html, FetchError
from coolpc.scraper.lock import ScraperLock


class ScrapeSkipped(Exception):
    pass


class ScrapeUnchanged(ScrapeSkipped):
    """估價時間與資料庫既有快照相同：視為沒有變化，什麼都不儲存。"""

    def __init__(self, fetched_at: datetime.datetime):
        super().__init__(f"估價時間未變（{fetched_at:%Y-%m-%d %H:%M}），不儲存")
        self.fetched_at = fetched_at


class ScrapeFailureSuppressed(ScrapeSkipped):
    """連續失敗中的後續失敗：只有第一筆寫入資料庫，其餘只回報不記錄。"""


# 每 3 分鐘抓一次時，一次斷線一小時就會留下 20 筆失敗紀錄與一堆解析失敗的
# HTML。所以「連續失敗」只記第一筆；只要有一次成功抓到並解析（不論估價時間
# 有沒有變）就算恢復，下次失敗再記一筆。狀態不能靠資料庫最新一筆快照判斷：
# 估價時間沒變的那幾次不會寫入資料庫，看不出已經恢復過。
def _default_state_path(lock_path: str) -> str:
    return os.path.join(os.path.dirname(lock_path) or ".", "scraper_state.json")


def _in_failure_streak(state_path: str) -> bool:
    try:
        with open(state_path, encoding="utf-8") as f:
            return bool(json.load(f).get("failing"))
    except (OSError, ValueError):
        return False


def _set_failure_streak(state_path: str, failing: bool) -> None:
    tmp = f"{state_path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"failing": failing,
                   "updated_at": datetime.datetime.utcnow().isoformat(timespec="seconds")}, f)
    os.replace(tmp, state_path)


def _record_failure(session_factory: sessionmaker[Session], scrape_type: str,
                     error_message: str, raw_html_path: str | None) -> ScrapeSnapshot:
    with session_factory() as session:
        snapshot = ScrapeSnapshot(
            fetched_at=datetime.datetime.utcnow(), scrape_type=scrape_type,
            raw_html_path=raw_html_path, status="failed", error_message=error_message,
            created_at=datetime.datetime.utcnow(),
        )
        session.add(snapshot)
        session.commit()
        session.refresh(snapshot)
        return snapshot


def run_scrape(
    scrape_type: str = "scheduled",
    session_factory: sessionmaker[Session] | None = None,
    url: str | None = None,
    lock_path: str = "data/scraper.lock",
    raw_html_base_dir: str = "data/raw_html",
    state_path: str | None = None,
) -> ScrapeSnapshot:
    session_factory = session_factory or get_session_factory(get_engine())
    state_path = state_path or _default_state_path(lock_path)
    lock = ScraperLock(lock_path)
    if not lock.acquire():
        raise ScrapeSkipped("已有抓取程序正在執行中，本次跳過")
    try:
        failing = _in_failure_streak(state_path)

        def fail(message: str, raw_bytes: bytes | None = None,
                 saved_path: str | None = None) -> ScrapeSnapshot:
            if failing:
                if saved_path and os.path.exists(saved_path):
                    os.remove(saved_path)
                raise ScrapeFailureSuppressed(f"{message}（連續失敗中，不另記錄）")
            if raw_bytes is not None and saved_path is None:
                saved_path = save_raw_html(raw_bytes, datetime.datetime.utcnow(),
                                           base_dir=raw_html_base_dir)
            _set_failure_streak(state_path, True)
            return _record_failure(session_factory, scrape_type, message, saved_path)

        try:
            raw_bytes = fetch_html(url=url)
        except FetchError as exc:
            return fail(str(exc))

        try:
            parsed = parse_html(raw_bytes)
        except ParseError as exc:
            return fail(str(exc), raw_bytes=raw_bytes)

        def recovered() -> None:
            # 走到「估價時間未變」或「寫入成功」才算恢復；只解析成功但寫入
            # 失敗（例如資料庫問題）仍屬同一輪失敗，不另記錄
            if failing:
                _set_failure_streak(state_path, False)

        # 判斷有沒有變化只看原價屋的估價時間：已有同一個估價時間的成功
        # （或 partial）快照就什麼都不存。必須在存原始 HTML 之前判斷，
        # 否則每次都會多一份內容相同的 *-1.html。
        with session_factory() as session:
            exists = (
                session.query(ScrapeSnapshot.id)
                .filter(ScrapeSnapshot.fetched_at == parsed.fetched_at,
                        ScrapeSnapshot.status.in_(["success", "partial"]))
                .first()
            )
        if exists is not None:
            recovered()
            raise ScrapeUnchanged(parsed.fetched_at)

        raw_html_path = save_raw_html(raw_bytes, parsed.fetched_at, base_dir=raw_html_base_dir)

        with session_factory() as session:
            try:
                snapshot = ingest_snapshot(session, parsed, scrape_type, raw_html_path)
                session.commit()
                session.refresh(snapshot)
            except Exception as exc:
                session.rollback()
                return fail(str(exc), saved_path=raw_html_path)
        recovered()
        return snapshot
    finally:
        lock.release()


def import_html_file(path: str, session_factory: sessionmaker[Session] | None = None) -> ScrapeSnapshot:
    session_factory = session_factory or get_session_factory(get_engine())
    with open(path, "rb") as f:
        raw_bytes = f.read()
    try:
        parsed = parse_html(raw_bytes)
    except ParseError as exc:
        return _record_failure(session_factory, "import", str(exc), path)

    with session_factory() as session:
        try:
            snapshot = ingest_snapshot(session, parsed, "import", path)
            session.commit()
            session.refresh(snapshot)
            return snapshot
        except Exception as exc:
            session.rollback()
            return _record_failure(session_factory, "import", str(exc), path)


def import_html_dir(dir_path: str,
                     session_factory: sessionmaker[Session] | None = None) -> list[ScrapeSnapshot]:
    session_factory = session_factory or get_session_factory(get_engine())
    files = sorted(glob.glob(os.path.join(dir_path, "**", "*.html"), recursive=True))
    return [import_html_file(path, session_factory=session_factory) for path in files]
