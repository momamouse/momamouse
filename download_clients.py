from flask import Blueprint, request, jsonify, g
from typing import Dict, Any, Tuple
from datetime import datetime
from urllib.parse import urlsplit, parse_qs
import requests
import base64
import json
import re
import time

from torrent_file import infohash, torrent_name, BencodeError

from api import require_api_key_or_login

#----------------------------------------------------------------------------#
# Logging
#----------------------------------------------------------------------------#
from logger import setup_logger
logger = setup_logger(__name__)

#----------------------------------------------------------------------------#
# Settings DB Connection
#----------------------------------------------------------------------------#
from settings import SettingsDB
settings = SettingsDB()

#----------------------------------------------------------------------------#
# Blueprint
#----------------------------------------------------------------------------#
download_clients = Blueprint('download_clients', __name__)

#----------------------------------------------------------------------------#
# Error Handling
#----------------------------------------------------------------------------#
class TorrentClientError(Exception):
    """Custom exception for torrent client errors"""
    pass

#----------------------------------------------------------------------------#
# Helper Functions
#----------------------------------------------------------------------------#
def split_protocol(host: str, default: str = "http") -> Tuple[str, str]:
    """Splits a url into (scheme, host)"""
    host = (host or "").strip().rstrip("/")
    for scheme in ("http", "https"):
        prefix = f"{scheme}://"
        if host.lower().startswith(prefix):
            return scheme, host[len(prefix):]
    return default, host

#----------------------------------------------------------------------------#
# MAM torrent URLs
#----------------------------------------------------------------------------#
MAM_TORRENT_BASE = "https://www.myanonamouse.net/tor/download.php"
ALLOWED_TORRENT_HOSTS = {"www.myanonamouse.net", "myanonamouse.net"}
# MAM's dl hashes are base64 with "," in place of "/"
_DL_PATTERN = re.compile(r"[A-Za-z0-9,=_.+-]{8,1024}")
# Search results give dl as "<hash>?tid=<torrent id>"
_DL_WITH_TID = re.compile(r"(?P<dl>[A-Za-z0-9,=_.+-]{8,1024})(?:\?tid=(?P<tid>[0-9]{1,12}))?")
INFOHASH_PATTERN = re.compile(r"[0-9a-fA-F]{40}")


class TorrentRequestError(ValueError):
    """Bad torrent request"""
    def __init__(self, message: str, code: str = "INVALID_REQUEST", status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


def parse_torrent_id(value) -> int | None:
    if value in (None, ""):
        return None
    try:
        tid = int(str(value).strip())
    except (TypeError, ValueError):
        raise TorrentRequestError("mam_torrent_id must be an integer", "INVALID_TORRENT_ID")
    if tid <= 0:
        raise TorrentRequestError("mam_torrent_id must be positive", "INVALID_TORRENT_ID")
    return tid


def split_dl(value) -> Tuple[str | None, int | None]:
    """(hash, torrent id) from a dl value, with or without MAM's ?tid= ending"""
    if value in (None, ""):
        return None, None
    match = _DL_WITH_TID.fullmatch(value.strip()) if isinstance(value, str) else None
    if not match:
        raise TorrentRequestError("dl is not a valid MAM download hash", "INVALID_DL")
    return match["dl"], parse_torrent_id(match["tid"]) if match["tid"] else None


def parse_dl_hash(value) -> str | None:
    return split_dl(value)[0]


def redact_dl(dl: str | None) -> str | None:
    """Enough of a dl hash to tell them apart in logs, a dl downloads as the user without logging in"""
    return f"{dl[:6]}…" if dl else dl


def redact_torrent_url(url: str) -> str:
    if url.startswith(MAM_TORRENT_BASE + "/"):
        rest = url[len(MAM_TORRENT_BASE) + 1:]
        dl, _, query = rest.partition("?")
        return f"{MAM_TORRENT_BASE}/{redact_dl(dl)}" + (f"?{query}" if query else "")
    return url


def validate_legacy_torrent_url(torrent_url) -> str:
    """Checks an old style full URL is a MAM torrent download URL"""
    if not isinstance(torrent_url, str):
        raise TorrentRequestError("torrent_url must be a string", "INVALID_TORRENT_URL")
    try:
        parts = urlsplit(torrent_url.strip())
        port = parts.port
    except ValueError:
        raise TorrentRequestError("torrent_url is not a valid URL", "INVALID_TORRENT_URL")
    if (parts.scheme != "https" or (parts.hostname or "").lower() not in ALLOWED_TORRENT_HOSTS
            or parts.username or parts.password or port not in (None, 443)
            or not parts.path.startswith("/tor/download.php")):
        raise TorrentRequestError("torrent_url must be a MAM torrent download link "
                                  "(https://www.myanonamouse.net/tor/download.php...)", "INVALID_TORRENT_URL")
    return torrent_url.strip()


def ids_from_legacy_url(torrent_url: str) -> Tuple[int | None, str | None]:
    """Gets (tid, dl) from a MAM download URL"""
    parts = urlsplit(torrent_url)
    tid = parse_qs(parts.query).get("tid", [None])[0]
    rest = parts.path[len("/tor/download.php"):].lstrip("/")
    try:
        tid = parse_torrent_id(tid)
    except TorrentRequestError:
        tid = None
    dl = rest if rest and _DL_PATTERN.fullmatch(rest) else None
    return tid, dl


def build_torrent_url(tid: int | None = None, dl: str | None = None, use_fl_wedge: bool = False) -> str:
    """Builds the MAM torrent file URL from the id or dl hash"""
    if use_fl_wedge:
        if not tid:
            raise TorrentRequestError("use_fl_wedge needs mam_torrent_id", "TORRENT_ID_REQUIRED")
        return f"{MAM_TORRENT_BASE}?tid={tid}&fl"
    if dl:
        return f"{MAM_TORRENT_BASE}/{dl}" + (f"?tid={tid}" if tid else "")
    if tid:
        return f"{MAM_TORRENT_BASE}?tid={tid}"
    raise TorrentRequestError("Send mam_torrent_id or dl", "MISSING_TORRENT")


def download_torrent_file(torrent_url: str) -> bytes:
    """Downloads the .torrent file from MAM using the session cookie"""
    from mam_session import mam_request, is_mam_url, get_stored_cookie
    if not is_mam_url(torrent_url):
        raise TorrentClientError("Refusing to fetch a torrent from outside MAM")
    if not get_stored_cookie():
        raise TorrentClientError("MAM authentication cookie not configured")

    try:
        logger.info(f"Downloading .torrent file server-side from: {redact_torrent_url(torrent_url)}")
        # mam_request handles the rotated cookie
        response = mam_request("GET", torrent_url)
    except requests.exceptions.RequestException as e:
        raise TorrentClientError(f"Failed to download torrent file: {str(e)}")

    if response.status_code == 401:
        raise TorrentClientError("MAM authentication failed - cookie may be expired")
    if response.is_redirect:
        raise TorrentClientError(f"MAM redirected the torrent download (HTTP {response.status_code}) - "
                                 "the session may have expired")
    try:
        response.raise_for_status()
    except requests.exceptions.HTTPError as e:
        raise TorrentClientError(f"Failed to download torrent file: {str(e)}")

    # Validate it's a torrent file (bencode format starts with 'd')
    if not response.content.startswith(b'd'):
        raise TorrentClientError(f"Invalid torrent file format (first bytes: {response.content[:20]})")

    logger.info(f"✓ Downloaded .torrent file ({len(response.content)} bytes)")
    return response.content

#----------------------------------------------------------------------------#
# Download Client Class
#----------------------------------------------------------------------------#
class DownloadClient:
    def __init__(self, client_settings: Dict[str, Any] | None = None) -> None:
        # client_settings can be passed in to test unsaved settings
        self.client_settings = client_settings if client_settings is not None else settings.get_settings("download_client")

        self.client_config = {
            "type": self.client_settings["client_type"],
            "host": self.client_settings["client_host"],
            "port": self.client_settings["client_port"],
            "username": self.client_settings["client_username"],
            "password": self.client_settings["client_password"],
            "path": self.client_settings["client_path"]
        }

        self.client_category = self.client_settings.get("client_category", None)

        self.client_tags = self.client_settings.get("client_tags") or []
        if isinstance(self.client_tags, str): # Normalize tags to a list if it's a string
            self.client_tags = [tag.strip() for tag in self.client_tags.split(',') if tag.strip()]

        self.save_path = self.client_settings.get("save_path", None)
        self.connection_timeout = self.client_settings.get("client_connection_timeout", 10)

    def test_connection(self) -> Dict[str, Any]:
        """
        Test connection to the configured torrent client without adding any torrents.
        Performs a lightweight operation like getting client version or listing torrents.
        
        Returns:
            Dictionary with test results:
            {
                "success": bool,
                "message": str,
                "client": str,
                "details": str (optional - additional info)
            }
        """
        client_type = self.client_config.get('type', '').lower()
        try:
            match client_type:
                case 'qbittorrent':
                    return self._test_qbittorrent()
                case 'transmission':
                    return self._test_transmission()
                case 'deluge':
                    return self._test_deluge()
                case 'rtorrent':
                    return self._test_rtorrent()
                case _:
                    return {
                        "success": False,
                        "message": f"Unsupported torrent client type: {client_type}",
                        "client": client_type
                    }
        except Exception as e:
            return {
                "success": False,
                "message": f"Connection test failed: {str(e)}",
                "client": client_type,
                "details": "Check that the client is running, credentials are correct, and the host/port are accessible."
            }

    def _test_qbittorrent(self) -> Dict[str, Any]:
        """Test qBittorrent connection"""
        try:
            from qbittorrentapi import Client
            
            host = self.client_config.get('host', 'localhost')
            port = self.client_config.get('port', 8080)
            
            base_url = f"{host}:{port}"
            if not base_url.startswith(('http://', 'https://')):
                base_url = f"http://{base_url}"
            
            qbt_client = Client(
                host=base_url,
                username=self.client_config.get('username', ''),
                password=self.client_config.get('password', ''),
                REQUESTS_ARGS={'timeout': self.connection_timeout}
            )
            
            qbt_client.auth_log_in()
            version = qbt_client.app_version()
            
            return {
                "success": True,
                "message": "Successfully connected to qBittorrent",
                "client": "qBittorrent",
                "details": f"Client version: {version}"
            }
                
        except Exception as e:
            error_msg = str(e).lower()
            if 'timeout' in error_msg or 'timed out' in error_msg:
                return {
                    "success": False,
                    "message": "Connection timeout - client did not respond in time",
                    "client": "qBittorrent",
                    "details": f"Timeout set to {self.connection_timeout} seconds. Try increasing the timeout or check if the client is accessible."
                }
            else:
                return {
                    "success": False,
                    "message": f"qBittorrent connection failed: {str(e)}",
                    "client": "qBittorrent",
                    "details": "Verify host, port, username, and password are correct."
                }

    def _test_transmission(self) -> Dict[str, Any]:
        """Test Transmission connection"""
        try:
            from transmission_rpc import Client
            
            protocol, host = split_protocol(self.client_config.get('host', 'localhost'))
            port = self.client_config.get('port', 9091)
            path = self.client_config.get('path', '/transmission/rpc')
            
            client = Client(
                protocol=protocol,
                host=host,
                port=port,
                username=self.client_config.get('username'),
                password=self.client_config.get('password'),
                path=path,
                timeout=self.connection_timeout
            )
            
            session = client.get_session()
            
            return {
                "success": True,
                "message": "Successfully connected to Transmission",
                "client": "Transmission",
                "details": f"RPC version: {session.rpc_version}"
            }
                
        except Exception as e:
            error_msg = str(e).lower()
            if 'timeout' in error_msg or 'timed out' in error_msg:
                return {
                    "success": False,
                    "message": "Connection timeout - client did not respond in time",
                    "client": "Transmission",
                    "details": f"Timeout set to {self.connection_timeout} seconds. Check RPC path and accessibility."
                }
            else:
                return {
                    "success": False,
                    "message": f"Transmission connection failed: {str(e)}",
                    "client": "Transmission",
                    "details": "Verify host, port, RPC path, and credentials. Default path is /transmission/rpc"
                }

    def _test_deluge(self) -> Dict[str, Any]:
        """Test Deluge connection"""
        try:
            from deluge_client import DelugeRPCClient
            import socket
            
            host = self.client_config.get('host', 'localhost')
            port = self.client_config.get('port', 58846)
            
            # Store original timeout
            original_timeout = socket.getdefaulttimeout()
            
            try:
                # Set socket timeout
                socket.setdefaulttimeout(self.connection_timeout)
                
                client = DelugeRPCClient(
                    host,
                    port,
                    self.client_config.get('username', ''),
                    self.client_config.get('password', ''),
                    decode_utf8=True
                )
                
                client.connect()
                
                if client.connected:
                    version = client.call('daemon.info')
                    
                    return {
                        "success": True,
                        "message": "Successfully connected to Deluge",
                        "client": "Deluge",
                        "details": f"Daemon version: {version}"
                    }
                else:
                    return {
                        "success": False,
                        "message": "Failed to connect to Deluge daemon",
                        "client": "Deluge",
                        "details": "Connection was established but authentication may have failed."
                    }
            finally:
                # Restore original timeout
                socket.setdefaulttimeout(original_timeout)
                
        except Exception as e:
            error_msg = str(e).lower()
            if 'timeout' in error_msg or 'timed out' in error_msg:
                return {
                    "success": False,
                    "message": "Connection timeout - client did not respond in time",
                    "client": "Deluge",
                    "details": f"Timeout set to {self.connection_timeout} seconds. Default Deluge daemon port is 58846."
                }
            else:
                return {
                    "success": False,
                    "message": f"Deluge connection failed: {str(e)}",
                    "client": "Deluge",
                    "details": "Verify host, port (default 58846), and password. Deluge uses password-only authentication."
                }

    def _test_rtorrent(self) -> Dict[str, Any]:
        """Test rTorrent connection"""
        try:
            import xmlrpc.client
            import socket
            
            host = self.client_config.get('host', 'localhost')
            port = self.client_config.get('port', 8080)
            path = self.client_config.get('path', '/RPC2')
            username = self.client_config.get('username')
            password = self.client_config.get('password')
            
            url = f"http://{host}:{port}{path}"
            if username and password:
                url = f"http://{username}:{password}@{host}:{port}{path}"
            
            # Store original timeout
            original_timeout = socket.getdefaulttimeout()
            
            try:
                # Set socket timeout
                socket.setdefaulttimeout(self.connection_timeout)
                
                server = xmlrpc.client.ServerProxy(url)
                
                # Try to get rTorrent version
                try:
                    version = server.system.client_version()
                except AttributeError:
                    version = server.system_client_version()
                
                return {
                    "success": True,
                    "message": "Successfully connected to rTorrent",
                    "client": "rTorrent",
                    "details": f"Client version: {version}"
                }
            finally:
                # Restore original timeout
                socket.setdefaulttimeout(original_timeout)
                
        except Exception as e:
            error_msg = str(e).lower()
            if 'timeout' in error_msg or 'timed out' in error_msg:
                return {
                    "success": False,
                    "message": "Connection timeout - client did not respond in time",
                    "client": "rTorrent",
                    "details": f"Timeout set to {self.connection_timeout} seconds. Default XML-RPC path is /RPC2."
                }
            else:
                return {
                    "success": False,
                    "message": f"rTorrent connection failed: {str(e)}",
                    "client": "rTorrent",
                    "details": "Verify host, port, XML-RPC path, and credentials. Default path is /RPC2 for SCGI."
                }

    def add_torrent(self, torrent_url: str) -> Dict[str, Any]:
        """Downloads the .torrent from MAM & adds it to the client"""
        client_type = self.client_config.get('type', '').lower()
        torrent_data = download_torrent_file(torrent_url)
        try:
            torrent_hash = infohash(torrent_data)
        except BencodeError as e:
            raise TorrentClientError(f"MAM returned an unreadable .torrent file: {e}")
        name = torrent_name(torrent_data)
        try:
            match client_type:
                case 'qbittorrent':
                    return self._add_to_qbittorrent(torrent_data, torrent_hash, name)
                case 'transmission':
                    return self._add_to_transmission(torrent_data, torrent_hash, name)
                case 'deluge':
                    return self._add_to_deluge(torrent_data, torrent_hash, name)
                case 'rtorrent':
                    return self._add_to_rtorrent(torrent_data, torrent_hash, name)
                case _:
                    raise TorrentClientError(f"Unsupported torrent client type: {client_type}")
        except TorrentClientError:
            raise
        except Exception as e:
            raise TorrentClientError(f"Error adding torrent to {client_type}: {str(e)}")

    def _result(self, client: str, torrent_hash: str, name: str | None, duplicate: bool = False, **extra) -> Dict[str, Any]:
        result = {
            "status": "success",
            "client": client,
            "message": "Torrent is already in the download client" if duplicate else "Torrent added successfully",
            "category": self.client_category,
            "tags": self.client_tags,
            "torrent_hash": torrent_hash,
            "torrent_name": name,
            "duplicate": duplicate,
        }
        result.update(extra)
        return result

    #------------------------------------------------------------------------#
    # Client connections
    #------------------------------------------------------------------------#
    def _qbittorrent(self):
        from qbittorrentapi import Client
        base_url = f"{self.client_config.get('host', 'localhost')}:{self.client_config.get('port', 8080)}"
        if not base_url.startswith(('http://', 'https://')):
            base_url = f"http://{base_url}"
        client = Client(
            host=base_url,
            username=self.client_config.get('username', ''),
            password=self.client_config.get('password', ''),
            REQUESTS_ARGS={'timeout': self.connection_timeout}
        )
        client.auth_log_in()
        return client

    def _transmission(self):
        from transmission_rpc import Client
        protocol, host = split_protocol(self.client_config.get('host', 'localhost'))
        return Client(
            protocol=protocol,
            host=host,
            port=self.client_config.get('port', 9091),
            username=self.client_config.get('username'),
            password=self.client_config.get('password'),
            path=self.client_config.get('path', '/transmission/rpc'),
            timeout=self.connection_timeout
        )

    def _deluge(self):
        from deluge_client import DelugeRPCClient
        client = DelugeRPCClient(
            self.client_config.get('host', 'localhost'),
            self.client_config.get('port', 58846),
            self.client_config.get('username', ''),
            self.client_config.get('password', ''),
            decode_utf8=True
        )
        client.connect()
        return client

    def _rtorrent(self):
        import xmlrpc.client
        host = self.client_config.get('host', 'localhost')
        port = self.client_config.get('port', 8080)
        path = self.client_config.get('path', '/RPC2')
        username = self.client_config.get('username')
        password = self.client_config.get('password')
        url = f"http://{host}:{port}{path}"
        if username and password:
            url = f"http://{username}:{password}@{host}:{port}{path}"
        return xmlrpc.client.ServerProxy(url)

    #------------------------------------------------------------------------#
    # Adding torrents
    #------------------------------------------------------------------------#
    def _add_to_qbittorrent(self, torrent_data: bytes, torrent_hash: str, name: str | None) -> Dict[str, Any]:
        """Add torrent to qBittorrent with category and tags support"""
        try:
            qbt_client = self._qbittorrent()

            if qbt_client.torrents_info(torrent_hashes=torrent_hash):
                logger.info(f"qBittorrent already has {torrent_hash}")
                return self._result("qBittorrent", torrent_hash, name, duplicate=True)

            params = {'torrent_files': torrent_data}  # File contents, as qBittorrent can't authenticate with MAM
            if self.save_path:
                params['savepath'] = self.save_path
            if self.client_category:
                if self.client_category not in qbt_client.torrents_categories():
                    qbt_client.torrents_create_category(self.client_category)
                params['category'] = self.client_category

            add_result = qbt_client.torrents_add(**params)
            logger.info(f"qBittorrent torrents_add() returned: {add_result}")

            # The add is asynchronous in qBittorrent; wait briefly for the torrent to appear
            added = False
            for _ in range(10):
                if qbt_client.torrents_info(torrent_hashes=torrent_hash):
                    added = True
                    break
                time.sleep(0.5)
            if not added:
                raise TorrentClientError(f"qBittorrent did not add the torrent (it returned {add_result!r})")

            if self.client_tags:
                qbt_client.torrents_add_tags(','.join(self.client_tags), torrent_hash)

            logger.info(f"SUCCESS: New torrent '{name}' (hash: {torrent_hash})")
            return self._result("qBittorrent", torrent_hash, name)

        except TorrentClientError:
            raise
        except Exception as e:
            raise TorrentClientError(f"qBittorrent error: {str(e)}")

    def _add_to_transmission(self, torrent_data: bytes, torrent_hash: str, name: str | None) -> Dict[str, Any]:
        """Add torrent to Transmission with labels (tags) support"""
        try:
            client = self._transmission()

            labels = []
            if self.client_category:
                labels.append(self.client_category)
            if self.client_tags:
                labels.extend(self.client_tags)

            try:
                client.get_torrent(torrent_hash)
                logger.info(f"Transmission already has {torrent_hash}")
                return self._result("Transmission", torrent_hash, name, duplicate=True, labels=labels or None)
            except KeyError:
                pass

            params = {}
            if self.save_path:
                params['download_dir'] = self.save_path
            if labels:
                params['labels'] = labels

            client.add_torrent(torrent_data, **params)
            return self._result("Transmission", torrent_hash, name, labels=labels or None)

        except Exception as e:
            raise TorrentClientError(f"Transmission error: {str(e)}")

    def _add_to_deluge(self, torrent_data: bytes, torrent_hash: str, name: str | None) -> Dict[str, Any]:
        """Add torrent to Deluge with label support"""
        try:
            client = self._deluge()

            if client.call('core.get_torrent_status', torrent_hash, ['name']):
                logger.info(f"Deluge already has {torrent_hash}")
                return self._result("Deluge", torrent_hash, name, duplicate=True,
                                    torrent_id=torrent_hash, label=self.client_category or None)

            options = {}
            if self.save_path:
                options['download_location'] = self.save_path

            torrent_data_b64 = base64.b64encode(torrent_data).decode()
            client.call('core.add_torrent_file', 'from_mam.torrent', torrent_data_b64, options)

            # Deluge only supports one label per torrent (Label plugin), so only the category is used
            if self.client_category and 'Label' in client.call('core.get_enabled_plugins'):
                if self.client_category not in client.call('label.get_labels'):
                    client.call('label.add', self.client_category)
                client.call('label.set_torrent', torrent_hash, self.client_category)

            return self._result("Deluge", torrent_hash, name, torrent_id=torrent_hash,
                                label=self.client_category or None)

        except Exception as e:
            raise TorrentClientError(f"Deluge error: {str(e)}")

    def _add_to_rtorrent(self, torrent_data: bytes, torrent_hash: str, name: str | None) -> Dict[str, Any]:
        """Add torrent to rTorrent via XMLRPC with custom attributes for categories/tags"""
        import xmlrpc.client
        try:
            server = self._rtorrent()

            # rTorrent addresses torrents by their uppercase hash
            try:
                server.d.name(torrent_hash.upper())
                logger.info(f"rTorrent already has {torrent_hash}")
                return self._result("rTorrent", torrent_hash, name, duplicate=True)
            except xmlrpc.client.Fault:
                pass

            load_commands = []
            if self.save_path:
                load_commands.append(f"d.directory.set={self.save_path}")
            if self.client_category:
                load_commands.append(f"d.custom1.set={self.client_category}")
            if self.client_tags:
                load_commands.append(f"d.custom2.set={','.join(self.client_tags)}")

            try:
                server.load.raw_start('', xmlrpc.client.Binary(torrent_data), *load_commands)
            except AttributeError:
                # Fallback for older rTorrent versions
                server.load_raw_start('', xmlrpc.client.Binary(torrent_data), *load_commands)

            return self._result("rTorrent", torrent_hash, name)

        except Exception as e:
            raise TorrentClientError(f"rTorrent error: {str(e)}")

    #------------------------------------------------------------------------#
    # Torrent status
    #------------------------------------------------------------------------#
    def get_torrent_info(self, torrent_hash: str) -> Dict[str, Any] | None:
        """Gets the torrent's status from the client, None if it doesn't have it"""
        client_type = self.client_config.get('type', '').lower()
        match client_type:
            case 'qbittorrent':
                return self._qbittorrent_info(torrent_hash)
            case 'transmission':
                return self._transmission_info(torrent_hash)
            case 'deluge':
                return self._deluge_info(torrent_hash)
            case 'rtorrent':
                return self._rtorrent_info(torrent_hash)
            case _:
                raise TorrentClientError(f"Unsupported torrent client type: {client_type}")

    def _qbittorrent_info(self, torrent_hash: str):
        torrents = self._qbittorrent().torrents_info(torrent_hashes=torrent_hash)
        if not torrents:
            return None
        t = torrents[0]
        progress = float(t.get('progress', 0) or 0)
        state = qbittorrent_state(t.get('state', ''), progress)
        eta = t.get('eta')
        return torrent_info(state, progress, eta if eta is not None and 0 <= eta < 8640000 else None,
                            t.get('total_size') or t.get('size'), t.get('name'),
                            f"qBittorrent reports {t.get('state')}" if state == 'failed' else None)

    def _transmission_info(self, torrent_hash: str):
        try:
            t = self._transmission().get_torrent(torrent_hash)
        except KeyError:
            return None
        progress = float(getattr(t, 'percent_done', 0) or 0)
        error = getattr(t, 'error', 0)
        state = transmission_state(getattr(t, 'status', ''), progress, bool(error))
        eta = None
        try:
            eta_value = t.eta
            if eta_value is not None:
                eta = int(eta_value.total_seconds()) if hasattr(eta_value, 'total_seconds') else int(eta_value)
                eta = eta if eta >= 0 else None
        except Exception:
            pass
        return torrent_info(state, progress, eta, getattr(t, 'total_size', None), getattr(t, 'name', None),
                            getattr(t, 'error_string', None) or None if error else None)

    def _deluge_info(self, torrent_hash: str):
        status = self._deluge().call('core.get_torrent_status', torrent_hash,
                                     ['state', 'progress', 'eta', 'total_size', 'name', 'message'])
        if not status:
            return None
        progress = float(status.get('progress', 0) or 0) / 100
        state = deluge_state(status.get('state', ''), progress)
        eta = status.get('eta')
        return torrent_info(state, progress, int(eta) if eta and eta > 0 else None, status.get('total_size'),
                            status.get('name'), status.get('message') if state == 'failed' else None)

    def _rtorrent_info(self, torrent_hash: str):
        import xmlrpc.client
        server = self._rtorrent()
        h = torrent_hash.upper()
        try:
            name = server.d.name(h)
        except xmlrpc.client.Fault:
            return None
        size = server.d.size_bytes(h)
        done = server.d.completed_bytes(h)
        complete = server.d.complete(h) == 1
        started = server.d.state(h) == 1
        message = server.d.message(h) or None
        rate = server.d.down.rate(h) or 0
        progress = 1.0 if complete else (done / size if size else 0.0)
        state = ('seeding' if complete else 'downloading') if started else 'paused'
        eta = int((size - done) / rate) if rate and not complete else None
        return torrent_info(state, progress, eta, size, name, message)

#----------------------------------------------------------------------------#
# Torrent state normalisation
#----------------------------------------------------------------------------#
def torrent_info(state, progress, eta_seconds, size_bytes, name, error=None) -> Dict[str, Any]:
    progress = max(0.0, min(1.0, float(progress or 0)))
    return {
        "state": state,
        "complete": progress >= 1.0,
        "progress": round(progress, 4),
        "eta_seconds": eta_seconds,
        "size_bytes": int(size_bytes) if size_bytes is not None else None,
        "name": name,
        "error": error,
    }


def qbittorrent_state(state: str, progress: float) -> str:
    state = (state or '')
    if state in ('error', 'missingFiles'):
        return 'failed'
    if state in ('pausedDL', 'pausedUP', 'stoppedDL', 'stoppedUP'):
        return 'paused'
    if state in ('uploading', 'stalledUP', 'forcedUP', 'queuedUP') or (state == 'checkingUP'):
        return 'seeding'
    if state in ('downloading', 'stalledDL', 'metaDL', 'forcedMetaDL', 'forcedDL', 'queuedDL',
                 'checkingDL', 'allocating', 'checkingResumeData', 'moving'):
        return 'seeding' if progress >= 1.0 and state in ('checkingResumeData', 'moving') else 'downloading'
    return 'unknown'


def transmission_state(status, progress: float, has_error: bool) -> str:
    if has_error:
        return 'failed'
    # transmission-rpc 4+ returns a string, older versions an int
    value = getattr(status, 'value', status)
    by_number = {0: 'stopped', 1: 'check pending', 2: 'checking', 3: 'download pending',
                 4: 'downloading', 5: 'seed pending', 6: 'seeding'}
    value = by_number.get(value, value) if isinstance(value, int) else str(value or '').lower()
    if value == 'stopped':
        return 'paused'
    if value in ('seeding', 'seed pending'):
        return 'seeding'
    if value in ('downloading', 'download pending'):
        return 'downloading'
    if value in ('checking', 'check pending'):
        return 'seeding' if progress >= 1.0 else 'downloading'
    return 'unknown'


def deluge_state(state: str, progress: float) -> str:
    state = (state or '').lower()
    if state == 'error':
        return 'failed'
    if state == 'paused':
        return 'paused'
    if state == 'seeding':
        return 'seeding'
    if state in ('downloading', 'queued', 'checking', 'allocating', 'moving'):
        return 'seeding' if progress >= 1.0 else 'downloading'
    return 'unknown'

#----------------------------------------------------------------------------#
# Routes
#----------------------------------------------------------------------------#
@download_clients.route('/api/download-client/test', methods=['POST'])
@require_api_key_or_login
def test_connection_route():
    """
    Test download client connection with provided configuration.
    Accepts either form data (from settings page) or JSON (from API).
    """
    if g.api_user.role != 'admin':
        return jsonify({
            "success": False,
            "message": "Admin privileges required to test download client connections",
            "client": "unknown"
        }), 403
    try:
        # Get configuration from request (supports both form data and JSON)
        if request.is_json:
            config = request.json
        else:
            config = request.form.to_dict()
        
        # Build a settings dict from the provided (unsaved) configuration
        temp_settings = {
            "client_type": config.get('client_type', 'qBittorrent'),
            "client_host": config.get('client_host', '127.0.0.1'),
            "client_port": int(config.get('client_port', 8080)),
            "client_username": config.get('client_username', ''),
            "client_password": config.get('client_password', ''),
            "client_path": config.get('client_path', '/transmission/rpc'),
            "client_category": config.get('client_category', ''),
            "client_tags": config.get('client_tags', ''),
            "save_path": config.get('save_path', None),
            "client_connection_timeout": int(config.get('client_connection_timeout', 10))
        }
        
        # Test the connection
        result = DownloadClient(temp_settings).test_connection()
        
        return jsonify(result), 200 if result['success'] else 400
        
    except Exception as e:
        logger.exception("Error testing download client connection")
        return jsonify({
            "success": False,
            "message": f"Test failed: {str(e)}",
            "client": "unknown",
            "details": "An unexpected error occurred during the connection test."
        }), 500

MAX_CLIENT_REF_LENGTH = 128
MONITOR_PID_FILE = "/tmp/transfer_monitor.pid"
MONITOR_SCRIPT = '/app/scripts/transfer_monitor.py'


def error_response(message: str, code: str, status: int, **extra):
    """Error response"""
    body = {
        "success": False,
        "timestamp": datetime.now().isoformat(),
        "error": message,
        "code": code,
        "status": "error",
        "message": message,
    }
    body.update(extra)
    return jsonify(body), status


def _optional_text(data: dict, key: str) -> str | None:
    value = data.get(key)
    if value in (None, ""):
        return None
    if not isinstance(value, str) or len(value) > MAX_CLIENT_REF_LENGTH:
        raise TorrentRequestError(f"{key} must be a string of at most {MAX_CLIENT_REF_LENGTH} characters",
                                  f"INVALID_{key.upper()}")
    return value


def _flag(data: dict, key: str) -> bool:
    value = data.get(key, False)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def cached_account_is_vip() -> bool | None:
    """Whether the account is VIP from the cached stats, None if unknown"""
    try:
        from cache import CacheDB, normalize_account_stats
        con, cur = CacheDB().get_db_connection()
        try:
            cur.execute("SELECT stats FROM accountStats ORDER BY retrievedAt DESC LIMIT 1")
            row = cur.fetchone()
        finally:
            con.close()
        if not row:
            return None
        stats = normalize_account_stats(json.loads(row['stats']))
        classname = stats.get('classname') if isinstance(stats, dict) else None
        return None if not classname else str(classname).strip().lower() == 'vip'
    except Exception as e:
        logger.warning(f"Could not read cached account stats: {e}")
        return None


def plan_download(tid, dl, use_fl_wedge: bool, freeleech_only: bool, row: dict | None, account_vip: bool | None) -> Dict[str, Any]:
    """Applies the VIP & freeleech rules to a torrent"""
    from search_rows import flag

    vip = flag(row, 'vip')
    if row is None:
        logger.warning(f"No cached search result for torrent {tid or redact_dl(dl)}; skipping the VIP/freeleech checks")
    if vip and account_vip is False:
        raise TorrentRequestError("This torrent is VIP-only and the MAM account is not VIP", "VIP_ONLY", 403)
    if vip and account_vip is None:
        logger.warning(f"Torrent {tid or redact_dl(dl)} is VIP-only and the account's VIP status isn't cached; skipping the VIP check")

    free = None
    if row is not None:
        free = bool(flag(row, 'free') or flag(row, 'personal_freeleech')
                    or ((vip or flag(row, 'fl_vip')) and account_vip is True))

    # Don't waste a wedge on something already free
    use_wedge = use_fl_wedge and free is not True
    if use_fl_wedge and not use_wedge:
        logger.info(f"Torrent {tid or redact_dl(dl)} is already freeleech; not spending a wedge")

    if freeleech_only and not use_wedge:
        if free is False:
            raise TorrentRequestError("This torrent is not freeleech (freeleech_only was requested)", "NOT_FREELEECH", 409)
        if free is None:
            raise TorrentRequestError("Can't tell whether this torrent is freeleech because no recent search returned it "
                                      "(freeleech_only was requested). Search for it first, or send use_fl_wedge.",
                                      "FREELEECH_UNKNOWN", 409)

    return {"free": True if use_wedge else free, "vip": vip, "use_wedge": use_wedge}


def wake_transfer_monitor(pid: int) -> None:
    """Asks an idle monitor to check the queue now, only if the PID really is the monitor"""
    import os
    import signal
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            cmdline = f.read()
    except OSError:
        return
    if b"transfer_monitor" not in cmdline:
        return
    try:
        os.kill(pid, signal.SIGUSR1)
    except OSError as e:
        logger.debug(f"Could not wake the transfer monitor: {e}")


def ensure_transfer_monitor_running() -> None:
    """Starts the transfer monitor if it isn't running"""
    import subprocess
    import os

    crashed = False
    if os.path.exists(MONITOR_PID_FILE):
        try:
            with open(MONITOR_PID_FILE, 'r') as f:
                pid = int(f.read().strip())
            os.kill(pid, 0)  # Check if process exists
            logger.debug(f"Transfer monitor already running (PID: {pid})")
            wake_transfer_monitor(pid)
            return
        except (OSError, ValueError):
            crashed = True
            logger.error("Monitor crash detected (stale PID file), restarting...")
            try:
                os.remove(MONITOR_PID_FILE)
            except OSError:
                pass

    try:
        proc = subprocess.Popen(['python3', MONITOR_SCRIPT], start_new_session=True)
        logger.info(f"{'Restarted' if crashed else 'Started'} transfer monitor (PID: {proc.pid})")
    except Exception as spawn_error:
        logger.error(f"Failed to spawn monitor: {spawn_error}")


def request_torrent(tid: int | None, dl: str | None, *, client_ref: str | None = None, requested_by: str | None = None,
                    use_fl_wedge: bool = False, freeleech_only: bool = False, meta: dict | None = None) -> Dict[str, Any]:
    """Sends a MAM torrent to the download client & queues it for import, raises TorrentRequestError or TorrentClientError"""
    client = DownloadClient()
    if not client.client_settings.get("downloads_enabled"):
        raise TorrentRequestError("Downloads via a torrent client are disabled in Settings", "DOWNLOADS_DISABLED", 403)
    if not tid and not dl:
        raise TorrentRequestError("Missing required parameter: mam_torrent_id or dl", "MISSING_TORRENT")

    import search_rows
    row = search_rows.lookup(tid, dl)
    if not tid and row and row.get('id'):
        tid = parse_torrent_id(row['id'])
    plan = plan_download(tid, dl, use_fl_wedge, freeleech_only, row, cached_account_is_vip())

    result = client.add_torrent(build_torrent_url(tid, dl, use_fl_wedge=plan['use_wedge']))
    logger.info(f"Add torrent result: {result}")

    torrent_hash = result.get('torrent_hash')
    duplicate = bool(result.get('duplicate'))
    try:
        _track_download(meta or {}, result, torrent_hash, duplicate, tid, client_ref, requested_by)
    except Exception as e:
        logger.warning(f"Failed to track download locally: {e}")
        # Don't fail the request if tracking fails
    return {"result": result, "plan": plan, "torrent_hash": torrent_hash, "duplicate": duplicate}


@download_clients.route('/api/torrents/add', methods=['POST'])
@require_api_key_or_login
def add_torrent_route():
    """Adds a MAM torrent to the download client"""
    data = request.get_json(silent=True) or {}
    logger.info(f"Torrent add requested: {({k: redact_dl(str(v)) if k == 'dl' else v for k, v in data.items() if k != 'torrent_url'})}")
    try:
        if not DownloadClient().client_settings.get("downloads_enabled"):
            return error_response("Downloads via a torrent client are disabled in Settings", "DOWNLOADS_DISABLED", 403)

        tid = parse_torrent_id(data.get('mam_torrent_id'))
        dl, dl_tid = split_dl(data.get('dl'))
        if tid and dl_tid and tid != dl_tid:
            raise TorrentRequestError("dl and mam_torrent_id point at different torrents", "TORRENT_MISMATCH")
        tid = tid or dl_tid
        if not tid and not dl and data.get('torrent_url'):
            legacy_tid, legacy_dl = ids_from_legacy_url(validate_legacy_torrent_url(data['torrent_url']))
            tid, dl = tid or legacy_tid, legacy_dl
            if not tid and not dl:
                raise TorrentRequestError("torrent_url doesn't contain a MAM torrent id or download hash", "INVALID_TORRENT_URL")

        added = request_torrent(tid, dl, client_ref=_optional_text(data, 'client_ref'),
                                requested_by=_optional_text(data, 'requested_by'),
                                use_fl_wedge=_flag(data, 'use_fl_wedge'), freeleech_only=_flag(data, 'freeleech_only'),
                                meta=data)
    except TorrentRequestError as e:
        return error_response(str(e), e.code, e.status)
    except TorrentClientError as e:
        return error_response(str(e), "DOWNLOAD_CLIENT_ERROR", 502)
    except Exception as e:
        logger.exception("Unexpected error adding torrent")
        return error_response(f"Unexpected error: {str(e)}", "INTERNAL_ERROR", 500)

    result, plan = added['result'], added['plan']
    envelope = {
        "success": True,
        "timestamp": datetime.now().isoformat(),
        "data": {
            "torrent_hash": added['torrent_hash'],
            "duplicate": added['duplicate'],
            "client": result.get('client'),
            "category": result.get('category'),
            "free": plan['free'],
            "vip": plan['vip'],
        },
    }
    # Keep status & message at the top level for the web UI
    return jsonify({**result, **envelope}), 200


def _track_download(data, result, torrent_hash, duplicate, tid, client_ref, requested_by) -> None:
    from torrent_stats import get_local_db, get_pending_db

    title = data.get('title') or result.get('torrent_name')
    author = data.get('author')
    format_type = data.get('format')
    mam_torrent_id = str(tid) if tid else None

    if not duplicate:
        tags = result.get('tags')
        get_local_db().add_download(
            torrent_hash=torrent_hash or 'unknown',
            title=title,
            author=author,
            format=format_type,
            size_bytes=data.get('size_bytes'),
            sent_to_client=result.get('client'),
            category=result.get('category'),
            tags=','.join(tags) if isinstance(tags, list) else tags,
            mam_torrent_id=mam_torrent_id,
            client_ref=client_ref,
            requested_by=requested_by,
            import_requested=1 if client_ref else 0,
        )

    app_settings = settings.get_settings("app")
    if not app_settings.get("import_enabled", False) or not torrent_hash:
        return

    pending_db = get_pending_db()
    # Only queue it again if it was never queued, so a book doesn't get imported twice
    if duplicate and pending_db.get_transfer(torrent_hash):
        return
    pending_db.add_pending(
        torrent_hash=torrent_hash,
        title=title,
        author=author,
        format=format_type,
        client_ref=client_ref,
        requested_by=requested_by,
        mam_torrent_id=mam_torrent_id,
    )
    logger.info(f"Added to import queue: {title or torrent_hash[:8]}")
    ensure_transfer_monitor_running()


@download_clients.route('/api/torrents/<torrent_hash>', methods=['GET'])
@require_api_key_or_login
def torrent_status_route(torrent_hash):
    """Status of a torrent by hash, from the client & the import queue"""
    if not INFOHASH_PATTERN.fullmatch(torrent_hash or ''):
        return error_response("torrent hash must be 40 hex characters", "INVALID_HASH", 400)
    torrent_hash = torrent_hash.lower()

    from torrent_stats import get_local_db, get_pending_db

    info, client_error = None, None
    try:
        info = DownloadClient().get_torrent_info(torrent_hash)
    except Exception as e:
        client_error = f"Could not reach the download client: {e}"
        logger.warning(client_error)

    transfer_row = get_pending_db().get_transfer(torrent_hash)
    local_row = get_local_db().get_by_hash(torrent_hash)
    if info is None and transfer_row is None and local_row is None and client_error is None:
        return error_response("Unknown torrent", "NOT_FOUND", 404)

    return jsonify({
        "success": True,
        "timestamp": datetime.now().isoformat(),
        "data": combine_torrent_status(info, transfer_row, client_error),
    }), 200


def combine_torrent_status(info: Dict[str, Any] | None, transfer_row: Dict[str, Any] | None,
                           client_error: str | None = None) -> Dict[str, Any]:
    """Combines client status & import status"""
    transfer = transfer_row.get('transfer_status') if transfer_row else None

    if transfer == 'transferred':
        state = 'transferred'
    elif transfer == 'failed':
        state = 'failed'
    elif info:
        state = info['state']
        if transfer == 'pending' and info['complete'] and state in ('seeding', 'paused'):
            state = 'transferring'
    else:
        state = 'unknown'

    error = None
    if transfer == 'failed':
        error = transfer_row.get('error_message')
    elif info and info.get('error'):
        error = info['error']
    elif client_error:
        error = client_error

    return {
        "state": state,
        "progress": info['progress'] if info else (1.0 if transfer == 'transferred' else None),
        "eta_seconds": info['eta_seconds'] if info else None,
        "size_bytes": info['size_bytes'] if info else None,
        "name": info['name'] if info else None,
        "transfer": transfer,
        "transferred_files": (transfer_row or {}).get('transferred_files') or [],
        "client_ref": (transfer_row or {}).get('client_ref'),
        "error": error,
    }

# combined state -> Library API state
LIBRARY_STATES = {
    'transferred': 'delivered',
    'transferring': 'transferring',
    'failed': 'failed',
    'downloading': 'downloading',
    'paused': 'paused',
    'seeding': 'done',  # finished & nothing left to hand over
    'unknown': 'queued',  # just added, the client doesn't list it yet
}


def library_status(status: Dict[str, Any]) -> Dict[str, Any]:
    """A combined status in the Library API's shape"""
    state = LIBRARY_STATES.get(status.get('state'), status.get('state') or 'queued')
    progress = status.get('progress')
    if state in ('delivered', 'done'):
        progress = 1.0
    return {
        "state": state,
        "progress": progress,
        "eta_seconds": status.get('eta_seconds'),
        "error": status.get('error'),
        # names in the import folder, which can differ from the torrent's
        "files": list(status.get('transferred_files') or []) if state in ('delivered', 'done') else [],
    }

#----------------------------------------------------------------------------#
# TESTING
#----------------------------------------------------------------------------#
def main():
    from pprint import pprint

    client = DownloadClient()
    tid = parse_torrent_id(input("MAM torrent id: "))
    result = client.add_torrent(build_torrent_url(tid))
    pprint(result)


if __name__ == "__main__":
    main()