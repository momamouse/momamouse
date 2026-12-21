#!/usr/bin/env python3
"""
Transfer Monitor - Lightweight on-demand script that monitors specific torrents
for completion and copies them to the import folder.

This script:
1. Checks pending_transfers table for torrents waiting for completion
2. Polls download client API every 10 seconds for those specific torrents
3. Copies one book file per completed torrent to the import folder (or pushes it to the library app over HTTP)
4. Marks the transfer as done, the torrent keeps seeding
5. Exits when no pending transfers remain

Supported Clients:
- qBittorrent (batch checks multiple hashes in single API call)
- Transmission (individual checks per hash)
- Deluge (individual checks per hash)
- rTorrent (individual checks per hash)

Date: November 24, 2025
"""

import json
import time
import sys
import os
import shutil
import signal
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional, Tuple

# Add parent directory to path for imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Separate log file so it doesn't rotate app.log
os.environ.setdefault("MOMAMOUSE_LOG_FILE", os.path.join(os.getenv('CONFIG_DIR', '/config'), 'transfer_monitor.log'))

from logger import set_log_level, setup_logger
from settings import SettingsDB
import http_push

logger = setup_logger(__name__)

#----------------------------------------------------------------------------#
# Configuration
#----------------------------------------------------------------------------#

CHECK_INTERVAL = 10  # seconds between completion checks
MAX_RETRIES = 3  # maximum retry attempts before marking as failed
IDLE_SLEEP_INTERVAL = 60  # seconds to sleep when queue is empty (keep-alive mode)
PID_FILE = "/tmp/transfer_monitor.pid"
PENDING_DB = os.path.join(os.getenv('CONFIG_DIR', '/config'), 'pending_transfers.db')
PENDING_SCHEMA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              'db_schemas', 'pending_transfers_schema.sql')

DEFAULT_MANIFEST_SUFFIX = '.momamouse.json'

# One file per torrent gets imported, picked in this order
EBOOK_EXTENSIONS = ['epub', 'azw3', 'mobi', 'pdf', 'fb2', 'cbz', 'cbr']
AUDIOBOOK_EXTENSIONS = ['m4b', 'm4a', 'mp4']

#----------------------------------------------------------------------------#
# PID Management
#----------------------------------------------------------------------------#

def is_already_running() -> bool:
    """Check if another instance is already running"""
    if not os.path.exists(PID_FILE):
        return False
    
    try:
        with open(PID_FILE, 'r') as f:
            pid = int(f.read().strip())
        
        # Check if process exists
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        # Process doesn't exist or invalid PID, remove stale file
        try:
            os.remove(PID_FILE)
        except:
            pass
        return False

def create_pid_file():
    """Create PID file with current process ID"""
    with open(PID_FILE, 'w') as f:
        f.write(str(os.getpid()))

def remove_pid_file():
    """Remove PID file"""
    try:
        if os.path.exists(PID_FILE):
            os.remove(PID_FILE)
    except:
        pass

#----------------------------------------------------------------------------#
# Signal Handling
#----------------------------------------------------------------------------#

shutdown_requested = False

def signal_handler(signum, frame):
    """Handle shutdown signals gracefully"""
    global shutdown_requested
    shutdown_requested = True
    print("[INFO] Shutdown signal received, finishing current operation and exiting...", flush=True)

signal.signal(signal.SIGTERM, signal_handler)
signal.signal(signal.SIGINT, signal_handler)

#----------------------------------------------------------------------------#
# Download Client Wrappers
#----------------------------------------------------------------------------#

def split_protocol(host: str, default: str = "http") -> Tuple[str, str]:
    """Splits a url into (scheme, host)"""
    host = (host or "").strip().rstrip("/")
    for scheme in ("http", "https"):
        prefix = f"{scheme}://"
        if host.lower().startswith(prefix):
            return scheme, host[len(prefix):]
    return default, host

def create_qbittorrent_client(config: Dict) -> Dict:
    """Create qBittorrent client wrapper with batch support"""
    import requests
    
    session = requests.Session()
    protocol, host = split_protocol(config['client_host'])
    base_url = f"{protocol}://{host}:{config['client_port']}/api/v2"
    timeout = config.get('client_connection_timeout', 10)
    
    # Authenticate
    try:
        response = session.post(
            f"{base_url}/auth/login",
            data={"username": config['client_username'], "password": config['client_password']},
            timeout=timeout
        )
        if response.status_code != 200 or response.text != "Ok.":
            raise Exception(f"Authentication failed: {response.text}")
    except Exception as e:
        print(f"[ERROR] Failed to authenticate with qBittorrent: {e}", flush=True)
        raise
    
    def check_completion_batch(hashes: List[str]) -> Dict[str, bool]:
        """Check multiple torrents for completion in single API call"""
        try:
            # qBittorrent supports comma-separated hashes
            hash_param = '|'.join(hashes)
            response = session.get(
                f"{base_url}/torrents/info",
                params={"hashes": hash_param},
                timeout=timeout
            )
            
            if response.status_code != 200:
                print(f"[ERROR] Failed to get torrent info: {response.status_code}", flush=True)
                return {}
            
            torrents = response.json()
            results = {}
            
            for torrent in torrents:
                # progress == 1.0 means 100% complete
                results[torrent['hash']] = torrent.get('progress', 0) >= 1.0
            
            return results
        except Exception as e:
            print(f"[ERROR] Error checking qBittorrent completion: {e}", flush=True)
            return {}
    
    def get_file_path(torrent_hash: str) -> Optional[str]:
        """Get file path for a specific torrent"""
        try:
            response = session.get(
                f"{base_url}/torrents/info",
                params={"hashes": torrent_hash},
                timeout=timeout
            )
            
            if response.status_code != 200:
                return None
            
            torrents = response.json()
            if not torrents:
                return None
            
            torrent = torrents[0]
            save_path = torrent['save_path']
            name = torrent['name']
            content_path = torrent.get('content_path', os.path.join(save_path, name))
            
            return content_path
        except Exception as e:
            print(f"[ERROR] Error getting file path from qBittorrent: {e}", flush=True)
            return None
    
    return {
        "check_completion_batch": check_completion_batch,
        "get_file_path": get_file_path
    }


def create_transmission_client(config: Dict) -> Dict:
    """Create Transmission client wrapper"""
    from transmission_rpc import Client
    
    protocol, host = split_protocol(config['client_host'])
    client = Client(
        protocol=protocol,
        host=host,
        port=config['client_port'],
        username=config['client_username'],
        password=config['client_password'],
        path=config.get('client_path', '/transmission/rpc'),
        timeout=config.get('client_connection_timeout', 10)
    )
    
    def check_completion_batch(hashes: List[str]) -> Dict[str, bool]:
        """Check multiple torrents (individually, Transmission doesn't support batch)"""
        results = {}
        for torrent_hash in hashes:
            try:
                torrent = client.get_torrent(torrent_hash)
                results[torrent_hash] = float(getattr(torrent, 'percent_done', 0) or 0) >= 1.0
            except Exception as e:
                print(f"[DEBUG] Error checking Transmission torrent {torrent_hash[:8]}: {e}", flush=True)
                results[torrent_hash] = False
        return results
    
    def get_file_path(torrent_hash: str) -> Optional[str]:
        """Get file path for a specific torrent"""
        try:
            torrent = client.get_torrent(torrent_hash)
            return os.path.join(torrent.downloadDir, torrent.name)
        except Exception as e:
            print(f"[ERROR] Error getting file path from Transmission: {e}", flush=True)
            return None
    
    return {
        "check_completion_batch": check_completion_batch,
        "get_file_path": get_file_path
    }


def create_deluge_client(config: Dict) -> Dict:
    """Create Deluge client wrapper"""
    from deluge_client import DelugeRPCClient
    
    client = DelugeRPCClient(
        config['client_host'],
        config['client_port'],
        config['client_username'],
        config['client_password'],
        decode_utf8=True
    )
    client.connect()
    
    if not client.connected:
        raise Exception("Failed to connect to Deluge")
    
    def check_completion_batch(hashes: List[str]) -> Dict[str, bool]:
        """Check multiple torrents (individually)"""
        results = {}
        for torrent_hash in hashes:
            try:
                status = client.call('core.get_torrent_status', torrent_hash, ['state'])
                # state == 'Seeding' means complete
                results[torrent_hash] = status.get('state') == 'Seeding'
            except Exception as e:
                print(f"[DEBUG] Error checking Deluge torrent {torrent_hash[:8]}: {e}", flush=True)
                results[torrent_hash] = False
        return results
    
    def get_file_path(torrent_hash: str) -> Optional[str]:
        """Get file path for a specific torrent"""
        try:
            info = client.call('core.get_torrent_status', torrent_hash, ['save_path', 'name'])
            return os.path.join(info['save_path'], info['name'])
        except Exception as e:
            print(f"[ERROR] Error getting file path from Deluge: {e}", flush=True)
            return None
    
    return {
        "check_completion_batch": check_completion_batch,
        "get_file_path": get_file_path
    }


def create_rtorrent_client(config: Dict) -> Dict:
    """Create rTorrent client wrapper"""
    from xmlrpc.client import ServerProxy
    
    url = f"http://{config['client_host']}:{config['client_port']}{config.get('client_path', '/RPC2')}"
    if config['client_username']:
        url = f"http://{config['client_username']}:{config['client_password']}@{config['client_host']}:{config['client_port']}{config.get('client_path', '/RPC2')}"
    
    server = ServerProxy(url)
    
    # Test connection
    try:
        server.system.listMethods()
    except Exception as e:
        raise Exception(f"Failed to connect to rTorrent: {e}")
    
    def check_completion_batch(hashes: List[str]) -> Dict[str, bool]:
        """Check multiple torrents (individually)"""
        results = {}
        for torrent_hash in hashes:
            try:
                # d.complete returns 1 for complete, 0 for incomplete
                is_complete = server.d.complete(torrent_hash.upper())
                results[torrent_hash] = is_complete == 1
            except Exception as e:
                print(f"[DEBUG] Error checking rTorrent torrent {torrent_hash[:8]}: {e}", flush=True)
                results[torrent_hash] = False
        return results
    
    def get_file_path(torrent_hash: str) -> Optional[str]:
        """Get file path for a specific torrent"""
        try:
            directory = server.d.directory(torrent_hash.upper())
            name = server.d.name(torrent_hash.upper())
            return os.path.join(directory, name)
        except Exception as e:
            print(f"[ERROR] Error getting file path from rTorrent: {e}", flush=True)
            return None
    
    return {
        "check_completion_batch": check_completion_batch,
        "get_file_path": get_file_path
    }


def get_client(client_type: str, config: Dict) -> Dict:
    """Factory function to create appropriate client wrapper"""
    clients = {
        'qBittorrent': create_qbittorrent_client,
        'Transmission': create_transmission_client,
        'Deluge': create_deluge_client,
        'rTorrent': create_rtorrent_client
    }
    
    if client_type not in clients:
        raise ValueError(f"Unsupported client: {client_type}")
    
    return clients[client_type](config)

#----------------------------------------------------------------------------#
# Database Operations
#----------------------------------------------------------------------------#

def get_pending_transfers() -> List[Dict]:
    """Get all pending transfers from database"""
    import sqlite3
    
    try:
        with sqlite3.connect(PENDING_DB) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("""
                SELECT torrent_hash, title, author, format, added_at,
                       last_checked, retry_count, error_message,
                       client_ref, requested_by, mam_torrent_id
                FROM pending_transfers
                WHERE retry_count < ? AND COALESCE(transfer_status, 'pending') = 'pending'
                ORDER BY added_at
            """, (MAX_RETRIES,))
            
            return [dict(row) for row in cursor.fetchall()]
    except Exception as e:
        print(f"[ERROR] Failed to get pending transfers: {e}", flush=True)
        return []


def update_last_checked(torrent_hash: str):
    """Update last_checked timestamp for a transfer"""
    import sqlite3
    
    try:
        with sqlite3.connect(PENDING_DB) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE pending_transfers
                SET last_checked = ?
                WHERE torrent_hash = ?
            """, (time.time(), torrent_hash))
            conn.commit()
    except Exception as e:
        print(f"[ERROR] Failed to update last_checked: {e}", flush=True)


def ensure_pending_schema():
    """Adds any missing columns to the queue table"""
    from base_db import BaseDB

    class _PendingDB(BaseDB):
        DB = PENDING_DB
        SCHEMA = PENDING_SCHEMA

        def ensure_no_db_schema_mismatch(self):
            # Skip the schema validation like PendingTransfersDB does
            self.db_info = self._get_db_info_from_db()

    _PendingDB()


def mark_transferred(torrent_hash: str, files: List[str]):
    """Marks a transfer as done, the row is kept for the API"""
    import sqlite3
    
    try:
        with sqlite3.connect(PENDING_DB) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE pending_transfers
                SET transfer_status = 'transferred', transferred_at = ?, transferred_files = ?,
                    error_message = NULL, last_checked = ?
                WHERE torrent_hash = ?
            """, (time.time(), json.dumps(files), time.time(), torrent_hash))
            conn.commit()
            print(f"[INFO] Marked {torrent_hash[:8]} as transferred", flush=True)
    except Exception as e:
        print(f"[ERROR] Failed to mark transfer as done: {e}", flush=True)


def mark_failed(torrent_hash: str, error_msg: str):
    """Fails a transfer straight away when retrying won't help"""
    import sqlite3

    try:
        with sqlite3.connect(PENDING_DB) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE pending_transfers
                SET transfer_status = 'failed', retry_count = MAX(retry_count, ?),
                    error_message = ?, last_checked = ?
                WHERE torrent_hash = ?
            """, (MAX_RETRIES, error_msg, time.time(), torrent_hash))
            conn.commit()
        print(f"[ERROR] Transfer failed: {torrent_hash[:8]} - {error_msg}", flush=True)
    except Exception as e:
        print(f"[ERROR] Failed to mark transfer as failed: {e}", flush=True)


def increment_retry_count(torrent_hash: str, error_msg: str):
    """Increment retry count and store error message"""
    import sqlite3
    
    try:
        with sqlite3.connect(PENDING_DB) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE pending_transfers
                SET retry_count = retry_count + 1,
                    error_message = ?,
                    last_checked = ?,
                    transfer_status = CASE WHEN retry_count + 1 >= ? THEN 'failed' ELSE transfer_status END
                WHERE torrent_hash = ?
            """, (error_msg, time.time(), MAX_RETRIES, torrent_hash))
            conn.commit()
            
            # Get updated retry count
            cursor.execute("SELECT retry_count FROM pending_transfers WHERE torrent_hash = ?", (torrent_hash,))
            row = cursor.fetchone()
            if row and row[0] >= MAX_RETRIES:
                print(f"[ERROR] Transfer failed after {MAX_RETRIES} retries: {torrent_hash[:8]} - {error_msg}", flush=True)
    except Exception as e:
        print(f"[ERROR] Failed to increment retry count: {e}", flush=True)

#----------------------------------------------------------------------------#
# File Operations
#----------------------------------------------------------------------------#

def map_client_path_to_local(client_path: Optional[str], base_path: str = "/torrents") -> Optional[str]:
    """Maps the path the client reports to the path in this container"""
    if not client_path:
        return None
    parts = [part for part in PurePosixPath(client_path).parts if part != "/"]
    for i in range(len(parts)):
        candidate = os.path.join(base_path, *parts[i:])
        if os.path.exists(candidate):
            return candidate
    return None


def _names_match(search_name: str, entry_name: str) -> bool:
    """Checks if two names match closely enough"""
    if search_name == entry_name:
        return True
    if len(search_name) >= 4 and search_name in entry_name:
        return True
    if len(entry_name) >= 8 and entry_name in search_name:
        return True
    return False


def find_torrent_in_directory(search_name: str, base_path: str = "/torrents") -> Optional[str]:
    """Searches base_path for a matching name if the client's path can't be used"""
    if not os.path.exists(base_path):
        print(f"[ERROR] Torrents directory doesn't exist: {base_path}", flush=True)
        print(f"[ERROR] Please bind your download client's save directory to /torrents in docker-compose.yml", flush=True)
        return None
    if not search_name or not search_name.strip():
        return None
    
    exact_matches = []
    dir_matches = []
    file_matches = []
    search_name_lower = search_name.strip().lower()
    
    # Walk the directory tree
    for root, dirs, files in os.walk(base_path):
        for name, matches in [(d, dir_matches) for d in dirs] + [(f, file_matches) for f in files]:
            name_lower = name.lower()
            if _names_match(search_name_lower, name_lower):
                full_path = os.path.join(root, name)
                entry = (full_path, os.path.getmtime(full_path))
                (exact_matches if name_lower == search_name_lower else matches).append(entry)
    
    for label, matches in (("exact", exact_matches), ("directory", dir_matches), ("file", file_matches)):
        if not matches:
            continue
        matches.sort(key=lambda x: x[1], reverse=True)
        if len(matches) > 1:
            print(f"[WARN] Multiple {label} matches found for '{search_name}', using most recent:", flush=True)
            for path, mtime in matches[:3]:
                print(f"[WARN]   - {path} (modified: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(mtime))})", flush=True)
        if label == "file":
            print(f"[WARN] Tip: Enable 'Create Subfolder' in your download client for better organization", flush=True)
        print(f"[INFO] Found {label} match: {matches[0][0]}", flush=True)
        return matches[0][0]
    
    print(f"[ERROR] No matches found for '{search_name}' in {base_path}", flush=True)
    return None


class UnsupportedTorrentError(Exception):
    """Nothing in the torrent that can be imported"""


def _extension(path: str) -> str:
    return os.path.splitext(path)[1].lower().lstrip('.')


def pick_book_file(source_path: str) -> str:
    """Picks the one file to import"""
    if os.path.isdir(source_path):
        files = []
        for root, _, names in os.walk(source_path):
            files.extend(os.path.join(root, n) for n in names if not n.startswith('.'))
    else:
        files = [source_path]

    by_ext: Dict[str, List[str]] = {}
    for f in files:
        by_ext.setdefault(_extension(f), []).append(f)

    for ext in EBOOK_EXTENSIONS:
        if by_ext.get(ext):
            return max(by_ext[ext], key=lambda f: os.path.getsize(f))

    for ext in AUDIOBOOK_EXTENSIONS:
        candidates = by_ext.get(ext) or []
        if len(candidates) == 1:
            return candidates[0]
        if len(candidates) > 1:
            raise UnsupportedTorrentError(
                f"Audiobook is split into {len(candidates)} .{ext} files; only single-file m4b/m4a/mp4 "
                f"audiobooks can be imported")

    found = ', '.join(f"{len(v)} .{k or '(no extension)'}" for k, v in sorted(by_ext.items())) or 'no files'
    raise UnsupportedTorrentError(
        f"No supported book file in the torrent (found: {found}). Supported: "
        f"{', '.join(EBOOK_EXTENSIONS)} ebooks or a single {'/'.join(AUDIOBOOK_EXTENSIONS)} audiobook")


def _free_destination(ingest_path: str, filename: str, torrent_hash: str) -> str:
    dest = os.path.join(ingest_path, filename)
    if not os.path.exists(dest) and not os.path.exists(dest + '.part'):
        return dest
    stem, ext = os.path.splitext(filename)
    return os.path.join(ingest_path, f"{stem} ({torrent_hash[:8]}){ext}")


def write_manifest(final_path: str, transfer: Dict, suffix: str = DEFAULT_MANIFEST_SUFFIX) -> str:
    """Writes the manifest file next to the book"""
    manifest = {
        "action": "import",
        "source": "momamouse",
        "client_ref": transfer.get('client_ref'),
        "mam_torrent_id": transfer.get('mam_torrent_id'),
        "torrent_hash": transfer.get('torrent_hash'),
    }
    if not suffix or '/' in suffix or '\\' in suffix:
        suffix = DEFAULT_MANIFEST_SUFFIX
    manifest_path = final_path + suffix
    tmp = manifest_path + '.part'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(manifest, f)
    os.replace(tmp, manifest_path)
    return manifest_path


def copy_to_ingest(source_file: str, ingest_path: str, transfer: Dict, manifest_suffix: str = DEFAULT_MANIFEST_SUFFIX) -> str:
    """Copies one book file into the import folder"""
    if shutdown_requested:
        raise InterruptedError("Shutdown requested, aborting copy operation")

    os.makedirs(ingest_path, exist_ok=True)
    final_path = _free_destination(ingest_path, os.path.basename(source_file), transfer.get('torrent_hash') or 'unknown')
    part_path = final_path + '.part'
    print(f"[INFO] Copying: {source_file} -> {final_path}", flush=True)
    try:
        shutil.copy2(source_file, part_path)
        if transfer.get('client_ref'):
            write_manifest(final_path, transfer, manifest_suffix)
        os.replace(part_path, final_path)
    except BaseException:
        try:
            if os.path.exists(part_path):
                os.remove(part_path)
        except OSError:
            pass
        raise
    print(f"[INFO] ✅ Copied: {os.path.basename(final_path)}", flush=True)
    return final_path

#----------------------------------------------------------------------------#
# HTTP Push
#----------------------------------------------------------------------------#

def torrent_status(torrent_hash: str) -> Dict:
    """Same status as GET /api/torrents/<hash> returns"""
    from download_clients import DownloadClient, combine_torrent_status
    from torrent_stats import get_pending_db

    info, client_error = None, None
    try:
        info = DownloadClient().get_torrent_info(torrent_hash)
    except Exception as e:
        client_error = f"Could not reach the download client: {e}"
    return combine_torrent_status(info, get_pending_db().get_transfer(torrent_hash), client_error)


class Pusher:
    """Handles status events & HTTP delivery"""

    def __init__(self):
        self.app_settings: Dict = {}
        self.tracker = http_push.StatusEventTracker(lambda payload: http_push.send_event(self.app_settings, payload))

    def update_settings(self, app_settings: Dict) -> None:
        self.app_settings = app_settings

    @property
    def events_enabled(self) -> bool:
        return http_push.push_configured(self.app_settings)

    def wants_http(self, transfer: Dict) -> bool:
        return http_push.http_delivery(self.app_settings) and http_push.has_client_ref(transfer.get('client_ref'))

    def report(self, transfer: Dict, force_state: Optional[str] = None) -> None:
        """Sends a status event if the status changed enough"""
        if not self.events_enabled or not http_push.has_client_ref(transfer.get('client_ref')):
            return
        torrent_hash = transfer['torrent_hash']
        try:
            status = torrent_status(torrent_hash)
        except Exception as e:
            print(f"[WARN] Could not build the status of {torrent_hash[:8]} to push: {e}", flush=True)
            return
        if force_state:
            status = dict(status, state=force_state)
        self.tracker.observe(torrent_hash, transfer.get('client_ref'), status)
        if status.get('state') in ('transferred', 'failed'):
            self.tracker.forget(torrent_hash)

    def deliver(self, book_file: str, transfer: Dict) -> None:
        """Streams the book to the library app & records the result"""
        torrent_hash = transfer['torrent_hash']
        self.report(transfer, force_state='transferring')  # already sent when the torrent completed
        print(f"[INFO] Delivering over HTTP: {os.path.basename(book_file)}", flush=True)
        result = http_push.deliver_file(self.app_settings, book_file, transfer)
        if result.outcome == 'transferred':
            print(f"[INFO] ✅ Delivered ({result.message}): {os.path.basename(book_file)}", flush=True)
            mark_transferred(torrent_hash, [os.path.basename(book_file)])
        elif result.outcome == 'failed':
            mark_failed(torrent_hash, f"The library app refused the book: {result.message}")
        else:
            print(f"[ERROR] Delivery failed: {result.message}", flush=True)
            increment_retry_count(torrent_hash, f"Delivery failed: {result.message}")
        self.report(transfer)

#----------------------------------------------------------------------------#
# Main Monitor Loop
#----------------------------------------------------------------------------#

def monitor_loop():
    """Main monitoring loop"""
    print("[INFO] === Transfer Monitor Started ===", flush=True)
    print(f"[INFO] Check interval: {CHECK_INTERVAL} seconds", flush=True)
    print(f"[INFO] Max retries: {MAX_RETRIES}", flush=True)
    
    settings_db = SettingsDB()
    try:
        ensure_pending_schema()
    except Exception as e:
        print(f"[WARN] Could not check the transfer queue's schema: {e}", flush=True)
    client = None
    client_settings = None
    pusher = Pusher()
    
    # Main loop
    while not shutdown_requested:
        try:
            # Reload settings each loop so changes apply without a restart
            app_settings = settings_db.get_settings("app")
            set_log_level(app_settings.get("log_level"))
            new_client_settings = settings_db.get_settings("download_client")
            
            # Verify Library Import is enabled
            if not app_settings.get("import_enabled", False):
                print("[INFO] Library Import disabled, exiting", flush=True)
                return
            
            pusher.update_settings(app_settings)
            keep_alive = app_settings.get("import_monitor_keep_alive", True)
            ingest_path = app_settings.get("import_path", "/data/import")
            manifest_suffix = app_settings.get("import_manifest_suffix") or DEFAULT_MANIFEST_SUFFIX
            client_type = new_client_settings.get("client_type", "qBittorrent")
            
            # (Re)create client wrapper on first run or when the download client settings change
            if client is None or new_client_settings != client_settings:
                try:
                    client = get_client(client_type, new_client_settings)
                    client_settings = new_client_settings
                    print(f"[INFO] Connected to {client_type} (keep-alive mode: {'enabled' if keep_alive else 'disabled'})", flush=True)
                except Exception as e:
                    print(f"[ERROR] Failed to create {client_type} client: {e}", flush=True)
                    if not keep_alive:
                        return
                    client = None
                    time.sleep(IDLE_SLEEP_INTERVAL)
                    continue
            
            # Get pending transfers
            pending = get_pending_transfers()
            
            if not pending:
                if keep_alive:
                    print(f"[INFO] No pending transfers, sleeping {IDLE_SLEEP_INTERVAL}s (keep-alive mode)", flush=True)
                    time.sleep(IDLE_SLEEP_INTERVAL)
                    continue
                else:
                    print("[INFO] No pending transfers, exiting", flush=True)
                    break
            
            print(f"[INFO] Checking {len(pending)} pending transfer(s)", flush=True)
            
            # Batch check completion status
            hashes = [t['torrent_hash'] for t in pending]
            completion_status = client['check_completion_batch'](hashes)
            
            # Process each transfer
            for transfer in pending:
                if shutdown_requested:
                    break
                
                torrent_hash = transfer['torrent_hash']
                title = transfer['title'] or torrent_hash[:8]
                
                # Update last checked time
                update_last_checked(torrent_hash)
                
                # Check if complete
                is_complete = completion_status.get(torrent_hash, False)
                
                if is_complete:
                    print(f"[INFO] ✓ Torrent complete: {title}", flush=True)
                    pusher.report(transfer, force_state='transferring')
                    
                    # Prefer the path reported by the client, fall back to searching /torrents by name
                    client_path = client['get_file_path'](torrent_hash)
                    file_path = map_client_path_to_local(client_path)
                    if not file_path:
                        torrent_name = os.path.basename(client_path.rstrip("/")) if client_path else None
                        file_path = (find_torrent_in_directory(torrent_name) if torrent_name else None) \
                                    or find_torrent_in_directory(transfer['title'])
                    
                    if not file_path:
                        print(f"[ERROR] Failed to locate files for {title} in /torrents (client path: {client_path})", flush=True)
                        increment_retry_count(torrent_hash, "Failed to locate files in /torrents")
                        pusher.report(transfer)
                        continue
                    
                    try:
                        book_file = pick_book_file(file_path)
                    except UnsupportedTorrentError as e:
                        mark_failed(torrent_hash, str(e))
                        pusher.report(transfer)
                        continue

                    if pusher.wants_http(transfer):
                        if shutdown_requested:
                            break
                        pusher.deliver(book_file, transfer)
                        continue

                    # Copy to ingest folder
                    try:
                        final_path = copy_to_ingest(book_file, ingest_path, transfer, manifest_suffix)
                    except InterruptedError as e:
                        print(f"[INFO] {e}", flush=True)
                        break
                    except Exception as e:
                        print(f"[ERROR] Copy failed: {e}", flush=True)
                        increment_retry_count(torrent_hash, f"Copy failed: {e}")
                        pusher.report(transfer)
                        continue
                    print(f"[INFO] 📚 Complete: {title}", flush=True)
                    mark_transferred(torrent_hash, [os.path.basename(final_path)])
                    pusher.report(transfer)
                else:
                    print(f"[DEBUG] Still downloading: {title}", flush=True)
                    pusher.report(transfer)
            
            # Sleep before next check
            if not shutdown_requested and get_pending_transfers():
                time.sleep(CHECK_INTERVAL)
        
        except Exception as e:
            print(f"[ERROR] Error in monitor loop: {e}", flush=True)
            import traceback
            traceback.print_exc()
            time.sleep(CHECK_INTERVAL)
    
    print("[INFO] === Transfer Monitor Stopped ===", flush=True)

#----------------------------------------------------------------------------#
# Entry Point
#----------------------------------------------------------------------------#

def main():
    """Main entry point"""
    # Check if already running
    if is_already_running():
        print("[INFO] Monitor already running, exiting", flush=True)
        sys.exit(0)
    
    # Create PID file
    create_pid_file()
    
    try:
        monitor_loop()
    finally:
        remove_pid_file()
        print("[INFO] Cleanup complete", flush=True)


if __name__ == "__main__":
    main()
