from flask import Blueprint, render_template, jsonify, request, Response, redirect, url_for, flash
from flask_login import login_required, current_user
import re
from typing import Dict, Any, List
import csv
import io
import json
from datetime import datetime
import time

#----------------------------------------------------------------------------#
# Logging
#----------------------------------------------------------------------------#
from logger import setup_logger
logger = setup_logger(__name__)

#----------------------------------------------------------------------------#
# Constants
#----------------------------------------------------------------------------#
from constants import get_random_welcome_message, CONFIG_DIR

#----------------------------------------------------------------------------#
# Database Connections
#----------------------------------------------------------------------------#
from base_db import BaseDB
from cache import CacheDB
from api import require_api_key_or_login
from auth import admin_required

class LocalDownloadsDB(BaseDB):
    """Database for tracking locally downloaded torrents"""
    SCHEMA = 'db_schemas/local_downloads_schema.sql'
    DB = f'{CONFIG_DIR}/local_downloads.db'
    
    def ensure_no_db_schema_mismatch(self):
        """Override to skip schema validation that has infinite recursion bug"""
        # Create tables if they don't exist
        self.create_tables()
        # Get DB info without validation
        self.db_info = self._get_db_info_from_db()
        logger.debug("Schema validation skipped for LocalDownloadsDB")
    
    def add_download(self, torrent_hash: str, title: str = None, author: str = None, 
                     format: str = None, size_bytes: int = None, sent_to_client: str = None,
                     category: str = None, tags: str = None, mam_torrent_id: str = None,
                     client_ref: str = None, requested_by: str = None, import_requested: int = 0):
        """Record a torrent download"""
        con, cur = self.get_db_connection()
        
        try:
            cur.execute("""
                INSERT OR IGNORE INTO local_downloads 
                (torrent_hash, title, author, format, size_bytes, downloaded_at, 
                 sent_to_client, category, tags, mam_torrent_id, client_ref, requested_by, import_requested)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (torrent_hash, title, author, format, size_bytes, time.time(),
                  sent_to_client, category, tags, mam_torrent_id, client_ref, requested_by,
                  1 if import_requested else 0))
            con.commit()
            logger.info(f"Recorded download: {title or torrent_hash}")
            return True
        except Exception as e:
            logger.error(f"Failed to record download: {e}")
            return False
        finally:
            con.close()
    
    def get_recent_downloads(self, limit: int = 50):
        """Get recent downloads"""
        con, cur = self.get_db_connection()
        
        try:
            cur.execute("""
                SELECT id, torrent_hash, title, author, format, size_bytes, 
                       downloaded_at, sent_to_client, category, tags, mam_torrent_id
                FROM local_downloads
                ORDER BY downloaded_at DESC
                LIMIT ?
            """, (limit,))
            
            rows = cur.fetchall()
            # Convert Row objects to dictionaries
            return [dict(row) for row in rows]
        except Exception as e:
            logger.error(f"Failed to fetch downloads: {e}")
            return []
        finally:
            con.close()
    
    def get_by_hash(self, torrent_hash: str):
        """Most recent download for a torrent hash"""
        con, cur = self.get_db_connection()
        try:
            cur.execute("""
                SELECT * FROM local_downloads WHERE lower(torrent_hash) = lower(?)
                ORDER BY downloaded_at DESC LIMIT 1
            """, (torrent_hash,))
            row = cur.fetchone()
            return dict(row) if row else None
        except Exception as e:
            logger.error(f"Failed to look up download {torrent_hash}: {e}")
            return None
        finally:
            con.close()

    def hash_for_client_ref(self, client_ref: str):
        """Torrent hash of the newest download with this client_ref"""
        con, cur = self.get_db_connection()
        try:
            cur.execute("""
                SELECT torrent_hash FROM local_downloads WHERE client_ref = ? AND torrent_hash != 'unknown'
                ORDER BY downloaded_at DESC LIMIT 1
            """, (client_ref,))
            row = cur.fetchone()
            return row[0] if row else None
        except Exception as e:
            logger.error(f"Failed to look up client_ref: {e}")
            return None
        finally:
            con.close()

    def get_download_count(self):
        """Get total number of downloads tracked"""
        con, cur = self.get_db_connection()
        
        try:
            cur.execute("SELECT COUNT(*) FROM local_downloads")
            result = cur.fetchone()
            return result[0] if result else 0
        except Exception as e:
            logger.error(f"Failed to get download count: {e}")
            return 0
        finally:
            con.close()
    
    def get_import_downloads(self, limit: int = 50):
        """Get downloads requested through the API for import"""
        con, cur = self.get_db_connection()
        
        try:
            cur.execute("""
                SELECT id, torrent_hash, title, author, format, size_bytes, 
                       downloaded_at, sent_to_client, category, tags, mam_torrent_id
                FROM local_downloads
                WHERE import_requested = 1
                ORDER BY downloaded_at DESC
                LIMIT ?
            """, (limit,))
            
            rows = cur.fetchall()
            return [dict(row) for row in rows]
        except Exception as e:
            logger.error(f"Failed to fetch import downloads: {e}")
            return []
        finally:
            con.close()


# Out of attempts, or failed outright, and not transferred since
FAILED_WHERE = ("(transfer_status = 'failed' OR (retry_count >= 3 "
                "AND COALESCE(transfer_status, 'pending') != 'transferred'))")


class PendingTransfersDB(BaseDB):
    """Database for tracking pending imports"""
    SCHEMA = 'db_schemas/pending_transfers_schema.sql'
    DB = f'{CONFIG_DIR}/pending_transfers.db'
    
    def ensure_no_db_schema_mismatch(self):
        """Override to skip schema validation that has infinite recursion bug"""
        self.create_tables()
        self.db_info = self._get_db_info_from_db()
        logger.debug("Schema validation skipped for PendingTransfersDB")
    
    def add_pending(self, torrent_hash: str, title: str = None, author: str = None, 
                    format: str = None, client_ref: str = None, requested_by: str = None,
                    mam_torrent_id: str = None):
        """Add a torrent to the pending transfers queue"""
        con, cur = self.get_db_connection()
        
        try:
            cur.execute("""
                INSERT OR REPLACE INTO pending_transfers 
                (torrent_hash, title, author, format, added_at, last_checked, retry_count, error_message,
                 client_ref, requested_by, mam_torrent_id, transfer_status, transferred_at, transferred_files)
                VALUES (?, ?, ?, ?, ?, NULL, 0, NULL, ?, ?, ?, 'pending', NULL, NULL)
            """, (torrent_hash, title, author, format, time.time(), client_ref, requested_by, mam_torrent_id))
            con.commit()
            logger.info(f"Added to pending imports: {title or torrent_hash[:8]}")
            return True
        except Exception as e:
            logger.error(f"Failed to add pending transfer: {e}")
            return False
        finally:
            con.close()
    
    def get_transfer(self, torrent_hash: str):
        """Transfer row for a torrent with the status normalised"""
        con, cur = self.get_db_connection()
        try:
            cur.execute("SELECT * FROM pending_transfers WHERE lower(torrent_hash) = lower(?)", (torrent_hash,))
            row = cur.fetchone()
        except Exception as e:
            logger.error(f"Failed to look up transfer {torrent_hash}: {e}")
            return None
        finally:
            con.close()
        if not row:
            return None
        row = dict(row)
        status = row.get('transfer_status') or 'pending'
        if status == 'pending' and (row.get('retry_count') or 0) >= 3:
            status = 'failed'
        row['transfer_status'] = status
        try:
            row['transferred_files'] = json.loads(row.get('transferred_files') or '[]')
        except (TypeError, ValueError):
            row['transferred_files'] = []
        return row

    def hash_for_client_ref(self, client_ref: str):
        """Torrent hash of the newest queued import with this client_ref"""
        con, cur = self.get_db_connection()
        try:
            cur.execute("SELECT torrent_hash FROM pending_transfers WHERE client_ref = ? ORDER BY added_at DESC LIMIT 1",
                        (client_ref,))
            row = cur.fetchone()
            return row[0] if row else None
        except Exception as e:
            logger.error(f"Failed to look up client_ref: {e}")
            return None
        finally:
            con.close()

    def get_all_pending(self, include_failed: bool = False):
        """Get all pending transfers (optionally include failed ones)"""
        con, cur = self.get_db_connection()
        
        try:
            if include_failed:
                cur.execute("""
                    SELECT torrent_hash, title, author, format, added_at, 
                           last_checked, retry_count, error_message
                    FROM pending_transfers
                    WHERE COALESCE(transfer_status, 'pending') != 'transferred'
                    ORDER BY added_at
                """)
            else:
                cur.execute("""
                    SELECT torrent_hash, title, author, format, added_at, 
                           last_checked, retry_count, error_message
                    FROM pending_transfers
                    WHERE retry_count < 3 AND COALESCE(transfer_status, 'pending') = 'pending'
                    ORDER BY added_at
                """)
            
            rows = cur.fetchall()
            return [dict(row) for row in rows]
        except Exception as e:
            logger.error(f"Failed to get pending transfers: {e}")
            return []
        finally:
            con.close()
    
    def get_failed_transfers(self):
        """Get transfers that have failed (retry_count >= 3)"""
        con, cur = self.get_db_connection()
        
        try:
            cur.execute(f"""
                SELECT torrent_hash, title, author, format, added_at, 
                       last_checked, retry_count, error_message
                FROM pending_transfers
                WHERE {FAILED_WHERE}
                ORDER BY COALESCE(last_checked, added_at) DESC
            """)
            
            rows = cur.fetchall()
            return [dict(row) for row in rows]
        except Exception as e:
            logger.error(f"Failed to get failed transfers: {e}")
            return []
        finally:
            con.close()
    
    def remove_pending(self, torrent_hash: str):
        """Remove a transfer from pending queue"""
        con, cur = self.get_db_connection()
        
        try:
            cur.execute("DELETE FROM pending_transfers WHERE torrent_hash = ?", (torrent_hash,))
            con.commit()
            logger.info(f"Removed from pending: {torrent_hash[:8]}")
            return True
        except Exception as e:
            logger.error(f"Failed to remove pending transfer: {e}")
            return False
        finally:
            con.close()
    
    def get_pending_count(self):
        """Get count of pending transfers (excluding failed)"""
        con, cur = self.get_db_connection()
        
        try:
            cur.execute("""SELECT COUNT(*) FROM pending_transfers
                           WHERE retry_count < 3 AND COALESCE(transfer_status, 'pending') = 'pending'""")
            result = cur.fetchone()
            return result[0] if result else 0
        except Exception as e:
            logger.error(f"Failed to get pending count: {e}")
            return 0
        finally:
            con.close()
    
    def get_failed_count(self):
        """Get count of failed transfers"""
        con, cur = self.get_db_connection()
        
        try:
            cur.execute(f"SELECT COUNT(*) FROM pending_transfers WHERE {FAILED_WHERE}")
            result = cur.fetchone()
            return result[0] if result else 0
        except Exception as e:
            logger.error(f"Failed to get failed count: {e}")
            return 0
        finally:
            con.close()


    def get_latest_failure_at(self):
        """When the newest failure happened, so a dismissed banner can come back for new ones"""
        con, cur = self.get_db_connection()
        try:
            cur.execute(f"SELECT MAX(COALESCE(last_checked, added_at)) FROM pending_transfers WHERE {FAILED_WHERE}")
            result = cur.fetchone()
            return result[0] if result and result[0] else None
        except Exception as e:
            logger.error(f"Failed to get latest failure time: {e}")
            return None
        finally:
            con.close()

    def retry_failed(self, torrent_hash: str) -> bool:
        """Puts a failed transfer back in the queue with its attempts reset"""
        con, cur = self.get_db_connection()
        try:
            cur.execute(f"""
                UPDATE pending_transfers
                SET retry_count = 0, transfer_status = 'pending', error_message = NULL, last_checked = NULL
                WHERE lower(torrent_hash) = lower(?) AND ({FAILED_WHERE})
            """, (torrent_hash,))
            con.commit()
            return cur.rowcount > 0
        except Exception as e:
            logger.error(f"Failed to retry transfer {torrent_hash[:8]}: {e}")
            return False
        finally:
            con.close()

    def dismiss_failed(self, torrent_hash: str | None = None) -> int:
        """Removes one failed transfer, or all of them, returns how many went"""
        con, cur = self.get_db_connection()
        try:
            if torrent_hash:
                cur.execute(f"DELETE FROM pending_transfers WHERE lower(torrent_hash) = lower(?) AND ({FAILED_WHERE})",
                            (torrent_hash,))
            else:
                cur.execute(f"DELETE FROM pending_transfers WHERE {FAILED_WHERE}")
            con.commit()
            return cur.rowcount
        except Exception as e:
            logger.error(f"Failed to dismiss failed transfers: {e}")
            return 0
        finally:
            con.close()

#----------------------------------------------------------------------------#
# Lazy-loaded instances
#----------------------------------------------------------------------------#
_local_db = None
_pending_db = None
_cache_db = None
_blueprint = None

def get_local_db():
    global _local_db
    if _local_db is None:
        _local_db = LocalDownloadsDB()
    return _local_db

def get_pending_db():
    global _pending_db
    if _pending_db is None:
        _pending_db = PendingTransfersDB()
    return _pending_db

def get_cache_db():
    global _cache_db
    if _cache_db is None:
        _cache_db = CacheDB()
    return _cache_db

def get_blueprint():
    """Get or create the torrent_stats blueprint"""
    global _blueprint
    if _blueprint is None:
        _blueprint = Blueprint('torrent_stats', __name__)
        _register_routes(_blueprint)
    return _blueprint

#----------------------------------------------------------------------------#
# Route Registration
#----------------------------------------------------------------------------#
INFOHASH = re.compile(r'[0-9a-fA-F]{40}')

def _register_routes(bp):
    """Register all routes on the blueprint"""
    
    @bp.route('/stats')
    @login_required
    def render_stats_page():
        """Render the statistics dashboard"""
        mam_stats = get_mam_stats()
        local_count = get_local_db().get_download_count()
        
        # Calculate alert level
        unsat_count = mam_stats.get('unsat', {}).get('count', 0)
        unsat_limit = mam_stats.get('unsat', {}).get('limit', 100)
        alert_level = calculate_alert_level(unsat_count, unsat_limit)
        
        failed_imports = get_pending_db().get_failed_transfers()
        for transfer in failed_imports:
            failed_at = transfer.get('last_checked') or transfer.get('added_at')
            transfer['failed_at_formatted'] = datetime.fromtimestamp(failed_at).strftime('%Y-%m-%d %H:%M') if failed_at else ''

        return render_template(
            'torrent_stats.html',
            mam_stats=mam_stats,
            local_download_count=local_count,
            alert_level=alert_level,
            failed_imports=failed_imports,
            can_manage_imports=current_user.role == 'admin',
            welcome_message=get_random_welcome_message()
        )

    @bp.route('/stats/failed-imports/<torrent_hash>/retry', methods=['POST'])
    @login_required
    @admin_required
    def retry_failed_import(torrent_hash):
        """Puts a failed import back in the queue"""
        if not INFOHASH.fullmatch(torrent_hash):
            flash('That isn\'t a valid torrent hash.', 'danger')
        elif get_pending_db().retry_failed(torrent_hash):
            from download_clients import ensure_transfer_monitor_running
            ensure_transfer_monitor_running()
            flash('Queued again. The transfer monitor will try it on its next check.', 'success')
        else:
            flash('That import isn\'t in the failed list any more.', 'warning')
        return redirect(url_for('torrent_stats.render_stats_page', _anchor='failed-imports'))

    @bp.route('/stats/failed-imports/<torrent_hash>/dismiss', methods=['POST'])
    @login_required
    @admin_required
    def dismiss_failed_import(torrent_hash):
        """Removes one failed import from the queue"""
        if not INFOHASH.fullmatch(torrent_hash):
            flash('That isn\'t a valid torrent hash.', 'danger')
        elif get_pending_db().dismiss_failed(torrent_hash):
            flash('Dismissed.', 'success')
        else:
            flash('That import isn\'t in the failed list any more.', 'warning')
        return redirect(url_for('torrent_stats.render_stats_page', _anchor='failed-imports'))

    @bp.route('/stats/failed-imports/dismiss-all', methods=['POST'])
    @login_required
    @admin_required
    def dismiss_all_failed_imports():
        """Clears every failed import"""
        removed = get_pending_db().dismiss_failed()
        flash(f'Dismissed {removed} failed import{"" if removed == 1 else "s"}.', 'success')
        return redirect(url_for('torrent_stats.render_stats_page'))
    
    @bp.route('/api/stats/mam')
    @require_api_key_or_login
    def get_mam_stats_api():
        """API endpoint for MAM statistics"""
        try:
            mam_stats = get_mam_stats()
            
            # Calculate alert level
            unsat_count = mam_stats.get('unsat', {}).get('count', 0)
            unsat_limit = mam_stats.get('unsat', {}).get('limit', 100)
            alert_level = calculate_alert_level(unsat_count, unsat_limit)
            
            return jsonify({
                'stats': mam_stats,
                'alert_level': alert_level
            })
        except Exception as e:
            logger.error(f"Error fetching MAM stats: {e}")
            return jsonify({'error': str(e)}), 500
    
    @bp.route('/api/stats/local')
    @require_api_key_or_login
    def get_local_downloads_api():
        """API endpoint for local downloads"""
        try:
            local_db = get_local_db()
            limit = request.args.get('limit', 50, type=int)
            downloads = local_db.get_recent_downloads(limit)
            
            # Format the data
            for download in downloads:
                download['downloaded_at_formatted'] = datetime.fromtimestamp(
                    download['downloaded_at']
                ).strftime('%Y-%m-%d %H:%M:%S')
                download['size_formatted'] = format_bytes(download['size_bytes'])
            
            return jsonify({
                'downloads': downloads,
                'total_count': local_db.get_download_count()
            })
        except Exception as e:
            logger.error(f"Error fetching local downloads: {e}")
            return jsonify({'error': str(e)}), 500
    
    @bp.route('/api/stats/import-failed')
    @require_api_key_or_login
    def get_import_failed_count():
        """API endpoint for failed imports count"""
        try:
            pending_db = get_pending_db()
            failed_count = pending_db.get_failed_count()
            
            return jsonify({'failed_count': failed_count, 'latest_failed_at': pending_db.get_latest_failure_at()})
        except Exception as e:
            logger.error(f"Error fetching failed imports count: {e}")
            return jsonify({'failed_count': 0})
    
    @bp.route('/api/stats/export')
    @require_api_key_or_login
    def export_downloads_csv():
        """Export downloads as CSV"""
        try:
            local_db = get_local_db()
            downloads = local_db.get_recent_downloads(limit=10000)  # Export all
            
            # Create CSV in memory
            output = io.StringIO()
            writer = csv.writer(output)
            
            # Write header
            writer.writerow([
                'Title', 'Author', 'Format', 'Size', 'Download Date',
                'Sent To Client', 'Category', 'Tags', 'Torrent Hash', 'MAM Torrent ID'
            ])
            
            # Write data
            for download in downloads:
                download_date = datetime.fromtimestamp(download['downloaded_at']).strftime('%Y-%m-%d %H:%M:%S')
                size_formatted = format_bytes(download['size_bytes'])
                
                writer.writerow([
                    download.get('title', ''),
                    download.get('author', ''),
                    download.get('format', ''),
                    size_formatted,
                    download_date,
                    download.get('sent_to_client', ''),
                    download.get('category', ''),
                    download.get('tags', ''),
                    download.get('torrent_hash', ''),
                    download.get('mam_torrent_id', '')
                ])
            
            # Create response
            output.seek(0)
            return Response(
                output.getvalue(),
                mimetype='text/csv',
                headers={
                    'Content-Disposition': f'attachment; filename=momamouse_downloads_{datetime.now().strftime("%Y%m%d_%H%M%S")}.csv'
                }
            )
        except Exception as e:
            logger.error(f"Error exporting downloads: {e}")
            return jsonify({'error': str(e)}), 500

#----------------------------------------------------------------------------#
# Helper Functions
#----------------------------------------------------------------------------#
def get_mam_stats() -> Dict[str, Any]:
    """Get MAM statistics from cache or fetch fresh"""
    stats = get_cache_db().get_account_stats()
    if stats:
        return stats
    
    # If no cached stats, return placeholder
    return {
        "classname": "Unknown",
        "ratio": 0,
        "uploaded": "0 B",
        "downloaded": "0 B",
        "seedbonus": 0,
        "unsat": {"count": 0, "limit": 100},
        "sSat": {"count": 0, "size": 0},
        "seedUnsat": {"count": 0, "size": 0},
        "inactSat": {"count": 0, "size": 0},
        "inactUnsat": {"count": 0, "size": 0},
        "leeching": {"count": 0, "size": 0},
        "seedHnr": {"count": 0, "size": 0},
        "inactHnr": {"count": 0, "size": 0}
    }

def calculate_alert_level(unsat_count: int, unsat_limit: int) -> str:
    """Calculate alert level based on unsatisfied ratio"""
    if unsat_limit == 0:
        return "success"
    
    percentage = (unsat_count / unsat_limit) * 100
    
    if percentage >= 90:
        return "danger"
    elif percentage >= 80:
        return "warning"
    else:
        return "success"

def format_bytes(bytes_val):
    """Format bytes to human readable string"""
    if bytes_val is None:
        return "0 B"
    
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if bytes_val < 1024.0:
            return f"{bytes_val:.2f} {unit}"
        bytes_val /= 1024.0
    return f"{bytes_val:.2f} PB"
