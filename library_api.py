"""Library API v1: lets a library app search MAM, request books & follow them until they're delivered"""
import json
import os
import re
from datetime import datetime

from flask import Blueprint, jsonify, request

from api import quiet_api_log, require_api_key_or_login
from logger import setup_logger

logger = setup_logger(__name__)

library_api = Blueprint('library_api', __name__, url_prefix='/api/library/v1')

PROTOCOL = 1
KINDS = {"ebooks": 14, "audiobooks": 13}
KIND_BY_MAIN_CAT = {v: k for k, v in KINDS.items()}
SCOPES = ["both", "title", "author"]
PER_PAGE = 100
OPTIONS = [
    {"key": "freeleech_only", "label": "Freeleech only", "type": "bool", "default": False,
     "help": "Refuse torrents that would count against your ratio."},
    {"key": "use_fl_wedge", "label": "Use a freeleech wedge", "type": "bool", "default": False,
     "help": "Spend a wedge on torrents that aren't already freeleech."},
]
NOTES = {"VIP_ONLY": "VIP only", "NOT_FREELEECH": "Not freeleech", "FREELEECH_UNKNOWN": "Freeleech unknown"}
_SIZE = re.compile(r"\s*([\d.,]+)\s*([KMGT]?i?B)\s*", re.IGNORECASE)
_SIZE_UNITS = {"B": 1, "KB": 1000, "MB": 1000 ** 2, "GB": 1000 ** 3, "TB": 1000 ** 4,
               "KIB": 1024, "MIB": 1024 ** 2, "GIB": 1024 ** 3, "TIB": 1024 ** 4}
_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


def ok(data, status=200):
    return jsonify({"success": True, "timestamp": datetime.now().isoformat(), "data": data}), status


def refuse(message, code, status=400):
    return jsonify({"success": False, "timestamp": datetime.now().isoformat(), "error": message, "code": code}), status


def _options(data) -> dict:
    options = data.get("options")
    if options is None:
        options = {}
    if not isinstance(options, dict):
        raise ValueError("options must be an object")
    return {o["key"]: bool(options.get(o["key"], o["default"])) for o in OPTIONS}


#----------------------------------------------------------------------------#
# Rows
#----------------------------------------------------------------------------#

def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _flag(row, key) -> bool:
    from search_rows import flag
    return bool(flag(row, key))


def _json_dict(raw):
    if isinstance(raw, str) and raw:
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _authors(row) -> list:
    if isinstance(row.get("authors"), list):
        return [a for a in row["authors"] if isinstance(a, str) and a]
    return [a for a in _json_dict(row.get("author_info")).values() if isinstance(a, str) and a]


def _series(row):
    """series_info is {"<id>": ["<name>", "<number>"]}"""
    for value in _json_dict(row.get("series_info")).values():
        if isinstance(value, list) and value and isinstance(value[0], str) and value[0]:
            return {"name": value[0], "index": str(value[1]) if len(value) > 1 and value[1] else None}
    return None


def size_bytes(text):
    """'2.3 MiB' -> 2411724"""
    m = _SIZE.fullmatch(str(text or ""))
    if not m:
        return None
    try:
        return int(float(m.group(1).replace(",", "")) * _SIZE_UNITS[m.group(2).upper()])
    except (ValueError, KeyError):
        return None


def _plain(html, limit=600):
    text = _SPACE.sub(" ", _TAG.sub(" ", html or "")).strip()
    for entity, char in (("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&#39;", "'")):
        text = text.replace(entity, char)
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def library_item(row: dict, options: dict, account_vip) -> dict | None:
    """One MAM search row as a Library API item"""
    from download_clients import TorrentRequestError, plan_download

    tid = _int(row.get("id"))
    if not tid or tid <= 0:
        return None
    filetypes = row.get("filetype") or row.get("filetypes") or ""
    free = _flag(row, "free") or _flag(row, "personal_freeleech")
    vip = _flag(row, "vip")

    requestable, note = True, None
    try:
        plan_download(tid, None, options["use_fl_wedge"], options["freeleech_only"], row, account_vip)
    except TorrentRequestError as e:
        requestable, note = False, NOTES.get(e.code, str(e))

    badges = []
    if free:
        badges.append({"label": "Freeleech", "tone": "accent"})
    if vip:
        badges.append({"label": "VIP", "tone": "muted"})
    if _flag(row, "my_snatched"):
        badges.append({"label": "Snatched", "tone": "warning"})

    item = {
        "id": str(tid),
        "title": row.get("title") or "",
        "authors": _authors(row),
        "series": _series(row),
        "formats": [f.lower() for f in str(filetypes).replace(",", " ").split() if f],
        "size": row.get("size") if isinstance(row.get("size"), str) else None,
        "size_bytes": size_bytes(row.get("size")),
        "files": _int(row.get("numfiles")),
        "language": row.get("lang_code") if isinstance(row.get("lang_code"), str) else None,
        "isbn": row.get("isbn") or None,
        "kind": KIND_BY_MAIN_CAT.get(_int(row.get("main_cat"))),
        "description": _plain(row.get("description")) or None,
        "badges": badges,
        "stats": [{"label": "Seeders", "value": _int(row.get("seeders")) or 0},
                  {"label": "Leechers", "value": _int(row.get("leechers")) or 0},
                  {"label": "Snatches", "value": _int(row.get("times_completed")) or 0}],
        "requestable": requestable,
        "note": note,
    }
    return item


#----------------------------------------------------------------------------#
# Routes
#----------------------------------------------------------------------------#

@library_api.route('/info', methods=['GET'])
@require_api_key_or_login
def info():
    """What this source offers: kinds, search scopes & request options"""
    from download_clients import DownloadClient
    notice = None
    try:
        if not DownloadClient().client_settings.get("downloads_enabled"):
            notice = "Downloads are turned off in Momamouse's settings, so requests will be refused."
    except Exception as e:
        notice = f"Momamouse can't read its download client settings: {e}"
    return ok({
        "name": "Momamouse",
        "version": os.environ.get("APP_VERSION") or "dev",
        "protocol": PROTOCOL,
        "kinds": list(KINDS),
        "scopes": SCOPES,
        "options": OPTIONS,
        "notice": notice,
    })


@library_api.route('/search', methods=['POST'])
@require_api_key_or_login
def search():
    """Searches MAM, one page of items in the Library API's shape"""
    from download_clients import cached_account_is_vip
    from mam_api import mam_torrent_search

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return refuse("Request body must be JSON", "INVALID_REQUEST")
    query = data.get("query")
    if not isinstance(query, str) or not query.strip():
        return refuse("query is required", "MISSING_QUERY")
    kind = data.get("kind") or "ebooks"
    if kind not in KINDS:
        return refuse(f"kind must be one of: {', '.join(KINDS)}", "INVALID_KIND")
    scope = data.get("scope") or "both"
    if scope not in SCOPES:
        return refuse(f"scope must be one of: {', '.join(SCOPES)}", "INVALID_SCOPE")
    page = data.get("page", 1)
    if not isinstance(page, int) or isinstance(page, bool) or page < 1:
        return refuse("page must be a positive integer", "INVALID_PAGE")
    try:
        options = _options(data)
    except ValueError as e:
        return refuse(str(e), "INVALID_OPTIONS")

    try:
        results = mam_torrent_search(query=query.strip(), formats=[kind], page=page, search_scope=scope)
    except Exception as e:
        logger.exception("Library search failed")
        return refuse(f"The MAM search failed: {e}", "SEARCH_FAILED", 502)
    if results == "NO RESULTS FOUND":
        return ok({"items": [], "found": 0, "has_more": False})
    if not isinstance(results, dict):
        return refuse("The MAM search failed, see Momamouse's logs", "SEARCH_FAILED", 502)

    rows = results.get("data") if isinstance(results.get("data"), list) else []
    found = _int(results.get("found", results.get("total_found")))
    if found is None:
        found = len(rows)
    account_vip = cached_account_is_vip()
    items = [i for i in (library_item(r, options, account_vip) for r in rows if isinstance(r, dict)) if i]
    return ok({"items": items, "found": found, "has_more": page * PER_PAGE < found})


@library_api.route('/requests', methods=['POST'])
@require_api_key_or_login
def create_request():
    """Sends a MAM torrent to the download client for a library app"""
    from download_clients import (TorrentClientError, TorrentRequestError, _optional_text, parse_torrent_id,
                                  request_torrent)

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return refuse("Request body must be JSON", "INVALID_REQUEST")
    try:
        client_ref = _optional_text(data, "client_ref")
        if not client_ref:
            raise TorrentRequestError("client_ref is required", "MISSING_CLIENT_REF")
        requested_by = _optional_text(data, "requested_by")
        if data.get("kind") not in (None, *KINDS):
            raise TorrentRequestError(f"kind must be one of: {', '.join(KINDS)}", "INVALID_KIND")
        try:
            options = _options(data)
        except ValueError as e:
            raise TorrentRequestError(str(e), "INVALID_OPTIONS")
        tid = parse_torrent_id(data.get("id"))
        if not tid:
            raise TorrentRequestError("id is required", "MISSING_ID")
        authors = data.get("authors") if isinstance(data.get("authors"), list) else []
        meta = {"title": data.get("title") if isinstance(data.get("title"), str) else None,
                "author": ", ".join(a for a in authors if isinstance(a, str)) or None}

        logger.info(f"Library request for torrent {tid} ({client_ref})")
        added = request_torrent(tid, None, client_ref=client_ref, requested_by=requested_by,
                                use_fl_wedge=options["use_fl_wedge"], freeleech_only=options["freeleech_only"], meta=meta)
    except TorrentRequestError as e:
        # 401 & 403 mean a bad key in this API, so refusals become 409
        return refuse(str(e), e.code, 409 if e.status in (401, 403) else e.status)
    except TorrentClientError as e:
        return refuse(str(e), "DOWNLOAD_CLIENT_ERROR", 502)
    except Exception as e:
        logger.exception("Unexpected error in a library request")
        return refuse(f"Unexpected error: {e}", "INTERNAL_ERROR", 500)

    if not added["torrent_hash"]:
        return refuse("The download client took the torrent but didn't say its hash", "NO_TORRENT_HASH", 502)
    message = added["result"].get("message") or ("Already in the download client" if added["duplicate"] else "Added")
    return ok({"remote_id": added["torrent_hash"].lower(), "duplicate": added["duplicate"], "message": message}, 202)


@library_api.route('/requests/<client_ref>', methods=['GET'])
@require_api_key_or_login
@quiet_api_log
def request_status(client_ref):
    """Download & delivery state of a library request"""
    from download_clients import DownloadClient, MAX_CLIENT_REF_LENGTH, combine_torrent_status, library_status
    from torrent_stats import get_local_db, get_pending_db

    if not client_ref or len(client_ref) > MAX_CLIENT_REF_LENGTH:
        return refuse("Unknown request", "NOT_FOUND", 404)
    pending_db = get_pending_db()
    torrent_hash = pending_db.hash_for_client_ref(client_ref) or get_local_db().hash_for_client_ref(client_ref)
    if not torrent_hash:
        return refuse("Unknown request", "NOT_FOUND", 404)
    torrent_hash = torrent_hash.lower()

    info, client_error = None, None
    try:
        info = DownloadClient().get_torrent_info(torrent_hash)
    except Exception as e:
        client_error = f"Could not reach the download client: {e}"
        logger.warning(client_error)
    transfer_row = pending_db.get_transfer(torrent_hash)
    transfer = (transfer_row or {}).get("transfer_status")
    if client_error and transfer not in ("transferred", "failed"):
        return refuse(client_error, "DOWNLOAD_CLIENT_ERROR", 502)

    status = library_status(combine_torrent_status(info, transfer_row, client_error))
    return ok({**status, "remote_id": torrent_hash.lower()})
