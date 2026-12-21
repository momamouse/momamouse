from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional
from urllib.parse import quote, urlsplit

from logger import setup_logger

logger = setup_logger(__name__)

EVENTS_PATH = "/api/v1/momamouse/events"
DELIVER_PATH = "/api/v1/momamouse/deliver"
TIMEOUT = 5  # seconds
PROGRESS_STEP = 0.05  # percent
PROGRESS_INTERVAL = 10  # seconds
DELIVERY_FAILED_CODES = (401, 404, 413, 415)  # not worth retrying


class PushConfigError(Exception):
    """Missing or bad push settings"""


def has_client_ref(client_ref: Optional[str]) -> bool:
    return isinstance(client_ref, str) and bool(client_ref.strip())


def push_configured(app_settings: Dict[str, Any]) -> bool:
    return bool((app_settings.get("push_url") or "").strip() and app_settings.get("push_secret"))


def http_delivery(app_settings: Dict[str, Any]) -> bool:
    return (app_settings.get("import_delivery") or "folder") == "http"


def sign_event(secret: str, ts: str, raw_body: bytes) -> str:
    digest = hmac.new(secret.encode(), f"{ts}.".encode() + raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def sign_delivery(secret: str, ts: str, client_ref: str, filename_header: str, content_length: int) -> str:
    message = f"{ts}.{client_ref}.{filename_header}.{content_length}".encode()
    return f"sha256={hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()}"


def _target(base_url: str, path: str):
    """Splits the url into connection class, host, port & path"""
    parts = urlsplit((base_url or "").strip().rstrip("/"))
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise PushConfigError("The push URL must start with http:// or https://")
    conn_cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    return conn_cls, parts.hostname, parts.port, (parts.path or "") + path


def _post(base_url: str, path: str, body, headers: Dict[str, str], timeout: float = TIMEOUT):
    """POSTs and returns (status, text)"""
    conn_cls, host, port, full_path = _target(base_url, path)
    conn = conn_cls(host, port, timeout=timeout)
    try:
        conn.request("POST", full_path, body=body, headers=headers)
        resp = conn.getresponse()
        return resp.status, resp.read(65536).decode("utf-8", "replace")
    finally:
        conn.close()


def _error_text(status: int, text: str) -> str:
    """Gets the error message out of the response"""
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            for key in ("error", "message", "description"):
                value = data.get(key)
                if isinstance(value, dict):
                    value = value.get("message")
                if isinstance(value, str) and value.strip():
                    return f"The library app answered {status}: {value.strip()}"
    except ValueError:
        pass
    snippet = " ".join((text or "").split())[:200]
    return f"The library app answered {status}" + (f": {snippet}" if snippet else "")


def _config(app_settings: Dict[str, Any]):
    url = (app_settings.get("push_url") or "").strip().rstrip("/")
    secret = app_settings.get("push_secret") or ""
    if not url or not secret:
        raise PushConfigError("Set the push URL and the shared secret first")
    return url, secret


#----------------------------------------------------------------------------#
# Status events
#----------------------------------------------------------------------------#

def send_event(app_settings: Dict[str, Any], payload: Dict[str, Any]) -> tuple[bool, str]:
    """Sends one signed event, returns (ok, message)"""
    try:
        url, secret = _config(app_settings)
        raw = json.dumps(payload, separators=(",", ":")).encode()
        ts = str(int(time.time()))
        headers = {
            "Content-Type": "application/json",
            "Content-Length": str(len(raw)),
            "X-Momamouse-Timestamp": ts,
            "X-Momamouse-Signature": sign_event(secret, ts, raw),
        }
        status, text = _post(url, EVENTS_PATH, raw, headers)
    except PushConfigError as e:
        return False, str(e)
    except Exception as e:  # network errors, timeouts, TLS
        message = f"Could not reach the library app: {e}"
        logger.warning(f"Push event {payload.get('event')} failed: {message}")
        return False, message
    if 200 <= status < 300:
        return True, f"The library app answered {status}"
    message = _error_text(status, text)
    logger.warning(f"Push event {payload.get('event')} failed: {message}")
    return False, message


def send_ping(app_settings: Dict[str, Any]) -> tuple[bool, str]:
    return send_event(app_settings, {"event": "ping"})


def status_event(torrent_hash: str, client_ref: str, status: Dict[str, Any]) -> Dict[str, Any]:
    return {"event": "torrent.status", "client_ref": client_ref, "torrent_hash": torrent_hash, "status": status}


class StatusEventTracker:
    """Works out which status changes are worth sending"""

    def __init__(self, send: Callable[[Dict[str, Any]], Any], clock: Callable[[], float] = time.time):
        self._send = send
        self._clock = clock
        self._last: Dict[str, Dict[str, Any]] = {}

    def observe(self, torrent_hash: str, client_ref: Optional[str], status: Dict[str, Any], force: bool = False) -> bool:
        """Sends an event if this status is worth one"""
        if not has_client_ref(client_ref):
            return False
        now = self._clock()
        last = self._last.get(torrent_hash)
        state, progress = status.get("state"), status.get("progress")
        if not force and last is not None and last["state"] == state:
            if not (isinstance(progress, (int, float)) and isinstance(last["progress"], (int, float))):
                return False
            if abs(progress - last["progress"]) < PROGRESS_STEP or now - last["sent_at"] < PROGRESS_INTERVAL:
                return False
        # saved even if it failed, no retries
        self._last[torrent_hash] = {"state": state, "progress": progress, "sent_at": now}
        self._send(status_event(torrent_hash, client_ref, status))
        return True

    def forget(self, torrent_hash: str) -> None:
        self._last.pop(torrent_hash, None)


#----------------------------------------------------------------------------#
# Delivery
#----------------------------------------------------------------------------#

@dataclass
class DeliveryResult:
    outcome: str  # transferred, failed or retry
    message: str
    status: Optional[int] = None


def deliver_file(app_settings: Dict[str, Any], path: str, transfer: Dict[str, Any],
                 timeout: float = TIMEOUT) -> DeliveryResult:
    """Streams one book file to the library app"""
    client_ref = transfer.get("client_ref") or ""
    if not has_client_ref(client_ref):
        return DeliveryResult("failed", "Only API requests with a client_ref can be delivered over HTTP")
    try:
        url, secret = _config(app_settings)
        _target(url, DELIVER_PATH)
    except PushConfigError as e:
        return DeliveryResult("failed", str(e))

    filename_header = quote(os.path.basename(path), safe="")
    try:
        size = os.path.getsize(path)
    except OSError as e:
        return DeliveryResult("retry", f"Could not read {os.path.basename(path)}: {e}")
    ts = str(int(time.time()))
    headers = {
        "Content-Type": "application/octet-stream",
        "Content-Length": str(size),
        "X-Momamouse-Client-Ref": client_ref,
        "X-Momamouse-Filename": filename_header,
        "X-Momamouse-Torrent-Hash": transfer.get("torrent_hash") or "",
        "X-Momamouse-Timestamp": ts,
        "X-Momamouse-Signature": sign_delivery(secret, ts, client_ref, filename_header, size),
    }
    if transfer.get("mam_torrent_id"):
        headers["X-Momamouse-Mam-Id"] = str(transfer["mam_torrent_id"])

    try:
        with open(path, "rb") as f:
            status, text = _post(url, DELIVER_PATH, f, headers, timeout=timeout)
    except Exception as e:
        return DeliveryResult("retry", f"Could not deliver to the library app: {e}")

    if status in (202, 409):
        return DeliveryResult("transferred", f"The library app answered {status}", status)
    message = _error_text(status, text)
    if status >= 500:
        return DeliveryResult("retry", message, status)
    if 400 <= status < 500:
        return DeliveryResult("failed", message, status)
    return DeliveryResult("retry", message, status)
