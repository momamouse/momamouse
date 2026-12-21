import json
import threading
from collections import OrderedDict

from logger import setup_logger
logger = setup_logger(__name__)

MAX_ROWS = 5000
_KEYS = ("id", "dl", "free", "vip", "fl_vip", "personal_freeleech", "title")

_lock = threading.Lock()
_by_id: "OrderedDict[str, dict]" = OrderedDict()
_dl_to_id: dict[str, str] = {}


def _slim(row: dict) -> dict:
    return {k: row.get(k) for k in _KEYS}


def remember(rows) -> None:
    """Stores the flags for every row in the results"""
    if not isinstance(rows, list):
        return
    with _lock:
        for row in rows:
            if not isinstance(row, dict) or row.get("id") in (None, ""):
                continue
            tid = str(row["id"])
            slim = _slim(row)
            _by_id[tid] = slim
            _by_id.move_to_end(tid)
            if slim.get("dl"):
                _dl_to_id[str(slim["dl"])] = tid
        while len(_by_id) > MAX_ROWS:
            _, old = _by_id.popitem(last=False)
            if old.get("dl"):
                _dl_to_id.pop(str(old["dl"]), None)


def _from_memory(tid: str | None, dl: str | None) -> dict | None:
    with _lock:
        if tid and tid in _by_id:
            return dict(_by_id[tid])
        if dl and dl in _dl_to_id:
            return dict(_by_id.get(_dl_to_id[dl]) or {}) or None
    return None


def _from_query_cache(tid: str | None, dl: str | None) -> dict | None:
    try:
        from cache import CacheDB
        con, cur = CacheDB().get_db_connection()
        try:
            cur.execute("SELECT data FROM queryCache ORDER BY requestAt DESC LIMIT 50")
            rows = cur.fetchall()
        finally:
            con.close()
    except Exception as e:
        logger.debug(f"Query cache lookup failed: {e}")
        return None
    for (data,) in rows:
        try:
            results = json.loads(data).get("data", [])
        except (TypeError, ValueError, AttributeError):
            continue
        for row in results if isinstance(results, list) else []:
            if not isinstance(row, dict):
                continue
            if (tid and str(row.get("id")) == tid) or (dl and row.get("dl") == dl):
                return _slim(row)
    return None


def lookup(tid=None, dl=None) -> dict | None:
    """Gets the stored row for a torrent id or dl hash"""
    tid = str(tid) if tid not in (None, "") else None
    dl = str(dl) if dl else None
    if not tid and not dl:
        return None
    return _from_memory(tid, dl) or _from_query_cache(tid, dl)


def flag(row: dict | None, key: str) -> bool | None:
    """0/1 flag as a bool, None if unknown"""
    if not row or row.get(key) in (None, ""):
        return None
    try:
        return int(row[key]) == 1
    except (TypeError, ValueError):
        return str(row[key]).lower() in ("true", "yes")


def clear() -> None:
    with _lock:
        _by_id.clear()
        _dl_to_id.clear()
