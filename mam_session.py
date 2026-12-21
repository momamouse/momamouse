import hashlib
import json
import os
import re
import threading
from datetime import datetime, timedelta
from urllib.parse import urljoin, urlsplit

import requests

from constants import CONFIG_DIR, MAM_COOKIE_LIFETIME_DAYS, MAM_EXPIRY_WARNING_DAYS, UNREACHABLE_PINGS_BEFORE_ALERT
from logger import setup_logger
logger = setup_logger(__name__)

SEEDBOX_URL = "https://t.myanonamouse.net/json/dynamicSeedbox.php"
USER_AGENT = "momamouse"
MAX_REDIRECTS = 5
STATE_FILE = os.path.join(CONFIG_DIR, "mam_session.json")

# So two requests can't send the same cookie while it's being rotated
_lock = threading.RLock()

_COOKIE_FORMAT = re.compile(r"[A-Za-z0-9_%.-]{64,}")

OK_MESSAGES = {"completed", "no change"}
THROTTLED_MESSAGES = {"last change too recent"}
# Only a new MAM ID fixes these
DEAD_SESSION_MESSAGES = {
    "no session cookie",
    "invalid session - invalid cookie",
    "invalid session - other",
    "incorrect session type - not allowed this function",
    "incorrect session type - non-api session",
}

#----------------------------------------------------------------------------#
# Requests
#----------------------------------------------------------------------------#

def get_stored_cookie() -> str | None:
    from constants import get_mam_id
    return get_mam_id() or None


def is_mam_url(url: str) -> bool:
    """Only https myanonamouse.net urls get the mam_id"""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        parts.port  # raises ValueError on a malformed port
    except ValueError:
        return False
    if parts.scheme != "https" or parts.username or parts.password:
        return False
    return host == "myanonamouse.net" or host.endswith(".myanonamouse.net")


def mam_request(method: str, url: str, *, timeout: float = 30, allow_redirects: bool = True, **kwargs) -> requests.Response:
    """Sends a request to MAM & saves the new mam_id if MAM sends one back"""
    with _lock:
        response = _send(method, url, timeout, kwargs)
        # Follow redirects manually so each one sends the current mam_id
        hops = 0
        while allow_redirects and response.is_redirect and hops < MAX_REDIRECTS:
            next_url = urljoin(response.url or url, response.headers["Location"])
            if not is_mam_url(next_url):
                logger.warning(f"Not following a redirect from MAM to another host: {urlsplit(next_url).hostname}")
                break
            url = next_url
            if response.status_code in (301, 302, 303) and method.upper() != "HEAD":
                method = "GET"
                kwargs = {k: v for k, v in kwargs.items() if k not in ("json", "data", "files")}
            response = _send(method, url, timeout, kwargs)
            hops += 1
        return response


def _send(method: str, url: str, timeout: float, kwargs: dict) -> requests.Response:
    # Only ever send the cookie to MAM
    sent = get_stored_cookie() if is_mam_url(url) else None
    headers = {"User-Agent": USER_AGENT, **(kwargs.get("headers") or {})}
    headers.pop("Cookie", None)
    if sent:
        headers["Cookie"] = f"mam_id={sent}"
    request_kwargs = {k: v for k, v in kwargs.items() if k != "headers"}
    response = requests.request(method, url, headers=headers, timeout=timeout, allow_redirects=False, **request_kwargs)
    _adopt_rotated_cookie(sent, response)
    return response


def _rotated_cookie(response: requests.Response) -> str | None:
    value = None
    for cookie in response.cookies:
        if cookie.name == "mam_id" and cookie.value:
            value = cookie.value
    return value


def _adopt_rotated_cookie(sent: str | None, response: requests.Response) -> None:
    new = _rotated_cookie(response)
    if not sent or not new or new == sent:
        return
    if response.status_code >= 500 or not _COOKIE_FORMAT.fullmatch(new):
        logger.warning(f"Ignoring a mam_id cookie from MAM that doesn't look like a session (HTTP {response.status_code})")
        return
    if get_stored_cookie() != sent:
        logger.info("The MAM ID was changed while a request was in flight; keeping the newly entered one")
        return

    from settings import SettingsDB
    SettingsDB().update_single_setting("mam_id", new)
    now = datetime.now()
    state = load_state()
    state.update(fingerprint=fingerprint(new), since=now.isoformat(), source="rotated",
                 last_rotation=now.isoformat(), rotations=state.get("rotations", 0) + 1,
                 expiry_warned=None)
    save_state(state)
    logger.info("MAM rotated the session cookie; saved the new value")

#----------------------------------------------------------------------------#
# Dynamic seedbox ping
#----------------------------------------------------------------------------#

def ping_seedbox() -> dict:
    """Updates the seedbox IP on MAM"""
    result = {"connection": False, "success": False, "msg": "", "ip": None, "asn": None, "as_org": None}
    try:
        response = mam_request("GET", SEEDBOX_URL, allow_redirects=False)
    except requests.exceptions.Timeout:
        return result | {"msg": "Timeout Error"}
    except requests.exceptions.RequestException as e:
        logger.error(f"Could not reach MAM: {e}")
        return result | {"msg": "Could not reach MAM (network error)"}

    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or not body.get("msg"):
        logger.error(f"Unexpected dynamicSeedbox response: HTTP {response.status_code}, {response.text[:200]!r}")
        return result | {"msg": f"Unexpected response from MAM (HTTP {response.status_code})"}

    asn = body.get("ASN", body.get("asn"))
    return result | {
        "connection": True,
        "success": bool(body.get("Success")),
        "msg": str(body["msg"]),
        "ip": body.get("ip"),
        "asn": int(asn) if str(asn or "").isdigit() else None,
        "as_org": body.get("AS"),
    }


def classify(result: dict) -> str:
    """ok | throttled | dead | rejected | unreachable"""
    if not result.get("connection"):
        return "unreachable"
    msg = (result.get("msg") or "").strip().lower()
    if msg in OK_MESSAGES:
        return "ok"
    if msg in THROTTLED_MESSAGES:
        return "throttled"
    if msg in DEAD_SESSION_MESSAGES:
        return "dead"
    if msg.startswith("invalid session") or msg.startswith("incorrect session"):
        return "rejected"
    return "unreachable"

#----------------------------------------------------------------------------#
# Session State
#----------------------------------------------------------------------------#

def fingerprint(cookie: str | None) -> str | None:
    return hashlib.sha256(cookie.encode()).hexdigest()[:16] if cookie else None


def load_state() -> dict:
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, STATE_FILE)


def _synced_state(cookie: str | None) -> dict:
    """Session state for the current cookie, resets if the MAM ID changed"""
    state = load_state()
    fp = fingerprint(cookie)
    if state.get("fingerprint") != fp:
        state = {
            "fingerprint": fp,
            "since": datetime.now().isoformat(),
            "source": "user",
            "rotations": state.get("rotations", 0),
            "last_rotation": state.get("last_rotation"),
        }
        if cookie:
            save_state(state)
    return state


def is_paused() -> bool:
    """Pings are paused after MAM says the session is dead"""
    with _lock:
        return bool(_synced_state(get_stored_cookie()).get("paused"))


def record_ping_result(result: dict) -> None:
    """Updates the session state after a ping & sends alerts"""
    with _lock:
        state = _synced_state(get_stored_cookie())
        kind = classify(result)
        alert = None

        if kind == "unreachable":
            state["unreachable_count"] = state.get("unreachable_count", 0) + 1
            state["last_error"] = result.get("msg")
            if state["unreachable_count"] == UNREACHABLE_PINGS_BEFORE_ALERT:
                alert = (f"⚠️ Momamouse couldn't reach MAM on the last {UNREACHABLE_PINGS_BEFORE_ALERT} pings "
                         f"(last error: {result.get('msg')}). If Gluetun restarted, restart the momamouse container; "
                         "if you just changed the MAM ID, check it's the cookie of an API session.")
                state["unreachable_alerted"] = True
        else:
            reachable_again = state.get("unreachable_alerted")
            state.update(unreachable_count=0, unreachable_alerted=False)
            state.update(status=kind, msg=result.get("msg"), ip=result.get("ip"), asn=result.get("asn"),
                         as_org=result.get("as_org"), at=datetime.now().isoformat())
            if kind in ("dead", "rejected") and state.get("alerted_msg") != result.get("msg"):
                alert = "⚠️ Momamouse: " + _problem_text(state)
                state["alerted_msg"] = result.get("msg")
            elif kind in ("ok", "throttled") and state.get("alerted_msg"):
                alert = f"✅ Momamouse: the MAM session is working again ({result.get('msg')})."
                state["alerted_msg"] = None
            elif reachable_again and kind in ("ok", "throttled"):
                alert = "✅ Momamouse can reach MAM again."
            state["paused"] = kind == "dead"

        save_state(state)

    if kind == "dead":
        logger.error("MAM says the session is no longer valid. Automatic pings are paused until a new MAM ID is entered.")
    if alert:
        _notify(alert)


def check_expiry() -> None:
    """Warns once if MAM hasn't rotated the mam_id in a while"""
    with _lock:
        cookie = get_stored_cookie()
        if not cookie:
            return
        state = _synced_state(cookie)
        expires = _expected_expiry(state)
        if not expires or state.get("expiry_warned") == state["fingerprint"]:
            return
        if datetime.now() < expires - timedelta(days=MAM_COOKIE_LIFETIME_DAYS - MAM_EXPIRY_WARNING_DAYS):
            return
        state["expiry_warned"] = state["fingerprint"]
        save_state(state)
    _notify(f"⏳ Momamouse: MAM hasn't sent a new session cookie for {MAM_EXPIRY_WARNING_DAYS} days. "
            f"The current MAM ID will probably stop working around {expires:%d %b %H:%M}.")


def _expected_expiry(state: dict) -> datetime | None:
    try:
        return datetime.fromisoformat(state["since"]) + timedelta(days=MAM_COOKIE_LIFETIME_DAYS)
    except (KeyError, TypeError, ValueError):
        return None


def _problem_text(state: dict) -> str:
    msg = state.get("msg") or ""
    network = ""
    if state.get("asn"):
        network = f"AS{state['asn']}" + (f" ({state['as_org']})" if state.get("as_org") else "")
    if msg.lower() == "invalid session - asn mismatch":
        return (f"MAM rejected the session because of an ASN mismatch. The current network is {network or 'unknown'}"
                f"{', IP ' + state['ip'] if state.get('ip') else ''}. Add that ASN to the session in "
                "MAM → Preferences → Security → Manage Session.")
    if msg.lower() == "invalid session - ip mismatch":
        return ("MAM rejected the session because it is locked to a single IP. Create an ASN-locked session "
                "in MAM → Preferences → Security and paste its mam_id into Momamouse.")
    if state.get("status") == "dead":
        return (f"MAM says the session is no longer valid (\"{msg}\"). Automatic seedbox updates are paused. "
                "Create a new ASN-locked session in MAM → Preferences → Security, with \"Allow session to set "
                "dynamic seedbox\" on, and paste its mam_id into Momamouse. (\"Ping now\" retries the current one.)")
    return f"MAM rejected the session (\"{msg}\")."


def _notify(text: str) -> None:
    from notifications import send_telegram
    try:
        send_telegram(text)
    except Exception as e:
        logger.error(f"Failed to send notification: {type(e).__name__}")

#----------------------------------------------------------------------------#
# Banner
#----------------------------------------------------------------------------#

def session_alert() -> dict | None:
    """Banner info if there's a session problem"""
    cookie = get_stored_cookie()
    if not cookie:
        return None
    with _lock:
        state = _synced_state(cookie)

    status = state.get("status")
    if status in ("dead", "rejected"):
        return {"level": "danger", "title": "MAM session problem", "detail": _problem_text(state)}
    if state.get("unreachable_alerted"):
        return {"level": "warning", "title": "Can't reach MAM",
                "detail": f"The last {state.get('unreachable_count')} pings couldn't reach MAM. "
                          f"Last error: {state.get('last_error')}. If Gluetun restarted, restart the momamouse container."}
    expires = _expected_expiry(state)
    if expires and datetime.now() >= expires - timedelta(days=MAM_COOKIE_LIFETIME_DAYS - MAM_EXPIRY_WARNING_DAYS):
        return {"level": "warning", "title": "MAM ID expiring",
                "detail": f"MAM hasn't sent a new session cookie since {datetime.fromisoformat(state['since']):%d %b}. "
                          f"The current MAM ID will probably stop working around {expires:%d %b %H:%M}."}
    return None
