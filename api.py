from flask import Blueprint, Response, send_file, request, jsonify, g
from flask_login import current_user
from functools import wraps
from datetime import datetime
import csv
from io import StringIO
import hashlib
import time

from logger import setup_logger
logger = setup_logger(__name__)

# Create Blueprint for API
api = Blueprint('api', __name__)

#----------------------------------------------------------------------------#
# API Logging
#----------------------------------------------------------------------------#

def log_api_request(user, endpoint, method, status_code, response_time=None):
    """Log API request to database"""
    try:
        from models import APIUsageLog, users as db
        
        log = APIUsageLog(
            user_id=user.id,
            username=user.username,
            endpoint=endpoint,
            method=method,
            status_code=status_code,
            ip_address=request.remote_addr,
            user_agent=request.headers.get('User-Agent', '')[:200],
            response_time_ms=response_time
        )
        
        db.session.add(log)
        db.session.commit()
    except Exception as e:
        logger.error(f"Failed to log API request: {e}")

#----------------------------------------------------------------------------#
# Authentication & Authorization
#----------------------------------------------------------------------------#

def get_request_api_key():
    return request.headers.get('X-API-Key') or request.args.get('api_key')

def quiet_api_log(f):
    """Logs this route's API access lines at debug level, for routes other apps poll every few seconds"""
    f._quiet_api_log = True
    return f

def _access_log(f):
    return logger.debug if getattr(f, '_quiet_api_log', False) else logger.info

def require_api_key_or_login(f):
    """Decorator that accepts EITHER valid API key OR Flask-Login session"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if get_request_api_key():
            return require_api_key(f)(*args, **kwargs)

        # Check if user is logged in via Flask-Login
        if current_user.is_authenticated:
            g.api_user = current_user
            _access_log(f)(f"Authenticated via session: {current_user.username} → {request.method} {request.path}")
            return f(*args, **kwargs)
        
        # Fall back to API key authentication
        return require_api_key(f)(*args, **kwargs)
    
    return decorated_function

def require_api_key(f):
    """Decorator to require valid user API key with dynamic role checking"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        start_time = time.time()
        from models import User, APIEndpointPermission
        
        # Get the endpoint path from the actual request path
        endpoint_path = request.path.replace('/api', '')
        
        # Check if endpoint is active
        if not APIEndpointPermission.is_endpoint_active(endpoint_path):
            response = jsonify({
                'success': False,
                'error': 'This endpoint is currently disabled',
                'code': 'ENDPOINT_DISABLED',
                'timestamp': datetime.now().isoformat()
            })
            return response, 503
        
        # Get required role for this endpoint
        required_role = APIEndpointPermission.get_permission(endpoint_path)
        
        # If endpoint is public (required_role is None), no authentication needed
        if required_role is None:
            return f(*args, **kwargs)
        
        # Get API key from header or query param
        api_key = get_request_api_key()
        
        if not api_key:
            response = jsonify({
                'success': False,
                'error': 'API key required',
                'code': 'NO_API_KEY',
                'timestamp': datetime.now().isoformat()
            })
            return response, 401
        
        # Hash the provided API key
        hashed_key = hashlib.sha256(api_key.encode()).hexdigest()
        
        # Look up user by hashed API key
        user = User.query.filter_by(api_key=hashed_key).first()
        
        if not user:
            logger.warning(f"Invalid API key attempted: {api_key[:8]}... from IP: {request.remote_addr}")
            response = jsonify({
                'success': False,
                'error': 'Invalid API key',
                'code': 'INVALID_API_KEY',
                'timestamp': datetime.now().isoformat()
            })
            return response, 403
        
        # Check role permissions
        if required_role == 'admin' and user.role != 'admin':
            logger.warning(f"User {user.username} ({user.role}) attempted to access admin endpoint: {endpoint_path}")
            
            response_time = (time.time() - start_time) * 1000
            log_api_request(user, endpoint_path, request.method, 403, response_time)
            
            response = jsonify({
                'success': False,
                'error': f'Admin privileges required for this endpoint',
                'code': 'INSUFFICIENT_PERMISSIONS',
                'required_role': 'admin',
                'your_role': user.role,
                'timestamp': datetime.now().isoformat()
            })
            return response, 403
        
        # Store user and timing in request context
        g.api_user = user
        g.api_start_time = start_time
        _access_log(f)(f"API access: {user.username} ({user.role}) → {request.method} {endpoint_path}")
        
        # Execute the route
        try:
            result = f(*args, **kwargs)
            
            # Log successful request
            response_time = (time.time() - start_time) * 1000
            status_code = result[1] if isinstance(result, tuple) else 200
            log_api_request(user, endpoint_path, request.method, status_code, response_time)
            
            return result
        except Exception as e:
            # Log failed request
            response_time = (time.time() - start_time) * 1000
            log_api_request(user, endpoint_path, request.method, 500, response_time)
            raise
    
    return decorated_function

#----------------------------------------------------------------------------#
# Helper Functions
#----------------------------------------------------------------------------#

def api_response(data=None, error=None, code=None, status=200):
    """Standard API response format"""
    response = {
        'success': error is None,
        'timestamp': datetime.now().isoformat()
    }
    
    if data is not None:
        response['data'] = data
    
    if error:
        response['error'] = error
        if code:
            response['code'] = code
        
    return jsonify(response), status

#----------------------------------------------------------------------------#
# Routes
#----------------------------------------------------------------------------#

#----------------------------------------------------------------------------#
# Public Routes (No Auth Required)
#----------------------------------------------------------------------------#

@api.route('/health')
def health_check():
    """Docker health check endpoint - checks MAM connection status"""
    try:
        from connection_db import ConnectionDB
        
        # Get the last connection attempt
        db = ConnectionDB()
        recent = db.get_100_recent_connections()
        
        if not recent:
            # No connection history yet - consider healthy during startup
            return api_response({'status': 'healthy', 'mam_status': 'no_history'})
        
        # Check the last 5 connection attempts
        last_5 = recent[:5]
        failed_count = sum(1 for r in last_5 if not r[3])  # r[3] is success field
        
        # If all of the last 5 attempts failed, report unhealthy
        if failed_count == len(last_5):
            return api_response({
                'status': 'unhealthy',
                'mam_status': 'connection_failed',
                'details': 'Last 5 MAM connection attempts failed'
            }, status=503)
        
        # Otherwise, healthy
        return api_response({
            'status': 'healthy',
            'mam_status': 'connected',
            'success_rate': f"{((len(last_5) - failed_count) / len(last_5)) * 100:.0f}%"
        })
        
    except Exception as e:
        logger.error(f"Health check error: {e}")
        # If we can't check status, report unhealthy
        return api_response({
            'status': 'unhealthy',
            'error': 'Unable to check MAM connection status'
        }, status=503)

@api.route('/next-scheduled-run')
@require_api_key
def next_scheduled_run():
    """Get next scheduled ping time"""
    try:
        from ping_mam import PingScheduler
        
        next_run = PingScheduler.get_next_run_time()
        
        if next_run:
            data = {
                "time": next_run.strftime("%X"),
                "date": next_run.strftime("%d.%m.%Y"),
                "iso": next_run.isoformat()
            }
            return api_response(data)
        else:
            return api_response(error="Scheduler not initialized", status=503)
            
    except Exception as e:
        logger.error(f"Error getting next run: {e}")
        return api_response(error=str(e), status=500)

@api.route('/export-as-csv')
@api.route('/export-as-csv/<start_date>/<end_date>')
@require_api_key_or_login
def export_as_csv(start_date=None, end_date=None):
    """Export connection data as CSV"""
    try:
        from connection_db import ConnectionDB
        db = ConnectionDB()
        
        # Get data
        if start_date and end_date:
            try:
                past_run_data = db.get_range_past_connections(start_date, end_date)
            except ValueError:
                return api_response(error="Dates must be YYYY-MM-DD or DD.MM.YYYY", code="INVALID_DATE", status=400)
            filename = f"mam_ping_history_{start_date}_to_{end_date}.csv"
        else:
            past_run_data = db.get_100_recent_connections()
            filename = f"mam_ping_history_{datetime.now().strftime('%Y%m%d')}.csv"
        
        # Use CSV writer for proper escaping
        output = StringIO()
        writer = csv.writer(output)
        
        # Write header
        writer.writerow(['timestamp', 'external_ip', 'connection', 'success', 'msg', 'trigger_type', 'asn', 'as_org'])
        
        # Write data
        for row in past_run_data:
            writer.writerow([
                row[0],
                row[1],
                'true' if row[2] else 'false',
                'true' if row[3] else 'false',
                row[4],
                row[5],
                row[6],
                row[7]
            ])
        
        # Create response
        output.seek(0)
        response = Response(output.getvalue(), mimetype="text/csv")
        response.headers["Content-Disposition"] = f"attachment; filename={filename}"
        
        return response
        
    except Exception as e:
        logger.error(f"Error exporting CSV: {e}")
        return api_response(error=str(e), status=500)

# Note: Download functionality now handled by /api/torrents/add endpoint in download_clients.py
# This route is deprecated and kept for reference only
# @api.route('/download/<torrent_url>')
# def download_torrent(torrent_url):
#     # Use /api/torrents/add POST endpoint instead
#     pass

@api.route('/search', methods=['POST'])
@require_api_key_or_login
def search_mam():
    """Search MAM torrents via API.
    
    Supports both Flask-Login session auth and API key auth (via header or query param).
    
    Request body (JSON):
        query (str): Search query text
        formats (list): List of format names ("ebooks", "audiobooks", "musicology", "radio")
        page (int): Page number to fetch (1-based, default: 1)
        fetch_all (bool): If True, fetch ALL pages at once (default: False)
        sort_type (str): Sort order (default, seedersDesc, dateDesc, etc.)
        search_scope (str): Where to search (both/title/author)
        search_filter (str): Filter type (all/fl/VIP/active)
    
    Returns:
        JSON with search results and pagination metadata
    """
    try:
        from mam_api import mam_torrent_search
        
        # Parse request body
        data = request.get_json()
        if not data:
            return api_response(error="Request body must be JSON", status=400)
        
        # Required parameters
        query = data.get('query', '').strip()
        if not query:
            return api_response(error="Missing required parameter: query", status=400)
        
        formats = data.get('formats', ['ebooks'])
        if not isinstance(formats, list) or not formats:
            return api_response(error="formats must be a non-empty list", status=400)
        
        # Validate formats
        valid_formats = ['ebooks', 'audiobooks', 'musicology', 'radio']
        formats_lower = [f.lower() for f in formats]
        for fmt in formats_lower:
            if fmt not in valid_formats:
                return api_response(error=f"Invalid format: {fmt}. Valid formats: {', '.join(valid_formats)}", status=400)
        
        # Optional parameters with defaults
        page = data.get('page', 1)
        fetch_all = data.get('fetch_all', False)
        sort_type = data.get('sort_type', 'default')
        search_scope = data.get('search_scope', 'both')
        search_filter = data.get('search_filter', 'all')
        
        # Execute search
        logger.info(f"API search request: query='{query}', formats={formats_lower}, page={page}, fetch_all={fetch_all}")
        results = mam_torrent_search(
            query=query,
            formats=formats_lower,
            page=page,
            fetch_all=fetch_all,
            sort_type=sort_type,
            search_scope=search_scope,
            search_filter=search_filter,
            force_ignore_cache=False
        )
        
        # Handle error responses
        if results == "ERROR":
            return api_response(error="Search failed. Check logs for details.", status=500)
        elif results == "NO RESULTS FOUND":
            return api_response({
                'data': [],
                'total': 0,
                'found': 0,
                'pagination': {
                    'current_page': page,
                    'per_page': 100,
                    'total_results': 0,
                    'total_pages': 0,
                    'has_more': False,
                    'showing': 0
                },
                'search_params': {
                    'query': query,
                    'formats': formats_lower
                },
                'from_cache': False
            })
        
        # Extract pagination metadata
        search_data = results.get('data', [])
        main_cats = results.get('mainCats', {})
        from_cache = results.get('fromCache', False)
        
        # total is just the rows MAM sent back, found is the actual count
        loaded = results.get('total', len(search_data))
        total_results = results.get('found', results.get('total_found', loaded))
        try:
            total_results = int(total_results)
        except (TypeError, ValueError):
            total_results = len(search_data)
        per_page = 100
        total_pages = (total_results + per_page - 1) // per_page
        has_more = not fetch_all and page < total_pages
        
        return api_response({
            'data': search_data,
            'total': loaded,
            'found': total_results,
            'pagination': {
                'current_page': page,
                'per_page': per_page,
                'total_results': total_results,
                'total_pages': total_pages,
                'has_more': has_more,
                'showing': len(search_data)
            },
            'categories': main_cats,
            'search_params': {
                'query': query,
                'formats': formats_lower,
                'sort_type': sort_type,
                'search_scope': search_scope,
                'search_filter': search_filter
            },
            'from_cache': from_cache
        })
        
    except Exception as e:
        logger.error(f"Error in API search: {e}", exc_info=True)
        return api_response(error=f"Internal server error: {str(e)}", status=500)

#----------------------------------------------------------------------------#
# Protected Routes (Require API Key)
#----------------------------------------------------------------------------#

@api.route('/me')
@require_api_key
def get_current_user():
    """Get information about the currently authenticated user"""
    return api_response({
        'username': g.api_user.username,
        'email': g.api_user.email,
        'role': g.api_user.role,
        'api_key_preview': f"{g.api_user.get_api_key_display()}...",
        'join_date': g.api_user.join_date.isoformat() if g.api_user.join_date else None,
        'last_password_change': g.api_user.last_password_change.isoformat() if g.api_user.last_password_change else None
    })

@api.route('/status')
@require_api_key
def get_status():
    """Get current system status and recent connection info"""
    try:
        from connection_db import ConnectionDB
        from ping_mam import PingScheduler
        
        db = ConnectionDB()
        recent = db.get_100_recent_connections()
        
        # Calculate uptime percentage (last 100 pings)
        if recent:
            successful = sum(1 for r in recent if r[3])  # r[3] is success field
            uptime = (successful / len(recent)) * 100
        else:
            uptime = 0.0
        
        # Get next scheduled run
        try:
            next_run = PingScheduler.get_next_run_time()
            next_run_str = next_run.isoformat() if next_run else None
        except:
            next_run_str = None
        
        # Get last ping details
        last_ping = None
        if recent:
            last_ping = {
                'timestamp': recent[0][0],
                'external_ip': recent[0][1],
                'connection': bool(recent[0][2]),
                'success': bool(recent[0][3]),
                'message': recent[0][4],
                'trigger_type': recent[0][5]
            }
        
        status_data = {
            'uptime_percentage': round(uptime, 2),
            'total_recent_pings': len(recent),
            'next_scheduled_run': next_run_str,
            'last_ping': last_ping
        }
        
        return api_response(status_data)
        
    except Exception as e:
        logger.error(f"Error getting status: {e}")
        return api_response(error=str(e), status=500)

@api.route('/history')
@api.route('/history/<int:limit>')
@require_api_key
def get_history(limit=50):
    """Get connection history with optional limit"""
    try:
        from connection_db import ConnectionDB
        
        # Enforce max limit
        limit = min(limit, 1000)
        
        db = ConnectionDB()
        history = db.get_100_recent_connections()[:limit]
        
        formatted_history = [
            {
                'timestamp': row[0],
                'external_ip': row[1],
                'connection': bool(row[2]),
                'success': bool(row[3]),
                'message': row[4],
                'trigger_type': row[5],
                'asn': row[6],
                'as_org': row[7]
            }
            for row in history
        ]
        
        return api_response({
            'count': len(formatted_history),
            'limit': limit,
            'history': formatted_history
        })
        
    except Exception as e:
        logger.error(f"Error getting history: {e}")
        return api_response(error=str(e), status=500)

@api.route('/account')
@require_api_key
def get_account():
    """Get cached MAM account statistics"""
    try:
        from cache import CacheDB
        
        cache_db = CacheDB()
        stats = cache_db.get_account_stats()
        
        if stats:
            return api_response(stats)
        else:
            return api_response(error="No cached stats available", status=404)
            
    except Exception as e:
        logger.error(f"Error getting account stats: {e}")
        return api_response(error=str(e), status=500)

@api.route('/stats/charts')
@require_api_key_or_login
def get_charts_data():
    """
    Get pre-aggregated chart data for connection history dashboard.
    Returns success/fail counts, trigger types distribution, and message types distribution.
    TODO: Add caching once Flask-Caching is installed in container.
    """
    try:
        from connection_db import ConnectionDB
        
        # Fetch and process from database
        conn_db = ConnectionDB()
        history = conn_db.get_100_recent_connections()
        
        # Pre-aggregate data on server (Python is 10x faster than JavaScript)
        success_count = 0
        fail_count = 0
        trigger_types = {}
        messages = {}
        
        for row in history:
            # row format: (timestamp, ip, connection, successful, message, trigger_type)
            successful = row[3]
            trigger_type = row[5] or 'Unknown'
            message = row[4] or 'No Message'
            
            if successful == 1:
                success_count += 1
            else:
                fail_count += 1
            
            trigger_types[trigger_type] = trigger_types.get(trigger_type, 0) + 1
            messages[message] = messages.get(message, 0) + 1
        
        # Prepare response data
        charts_data = {
            'successCount': success_count,
            'failCount': fail_count,
            'triggerTypes': trigger_types,
            'messages': messages
        }
        
        return api_response(charts_data)
        
    except Exception as e:
        logger.error(f"Error getting charts data: {e}")
        return api_response(error=str(e), status=500)

def cooldown_response(seconds_remaining: int, action: str):
    """Returns a 429 for MAM actions still on cooldown"""
    return jsonify({
        'success': False,
        'error': f'{action} was done recently. To protect your MAM account, try again in {seconds_remaining}s.',
        'code': 'COOLDOWN',
        'retry_after': seconds_remaining,
        'can_override': g.api_user.role == 'admin',
        'timestamp': datetime.now().isoformat()
    }), 429

def force_requested() -> bool:
    """Admins can skip the cooldowns with force"""
    data = request.get_json(silent=True) or {}
    force = data.get('force') is True or request.args.get('force') == '1'
    return force and g.api_user.role == 'admin'

@api.route('/refresh-stats', methods=['POST'])
@require_api_key_or_login
def refresh_stats():
    """Force refresh MAM account statistics"""
    try:
        from cache import CacheDB
        from mam_api import get_user_data
        from constants import STATS_REFRESH_COOLDOWN
        
        cache_db = CacheDB()
        
        # Rate limit manual refreshes to protect the MAM account
        age = cache_db.get_account_stats_age()
        remaining = int(STATS_REFRESH_COOLDOWN - age) if age is not None else 0
        force = force_requested()
        if remaining > 0 and not force:
            return cooldown_response(remaining, "A stats refresh")
        if remaining > 0:
            logger.warning(f"Admin {g.api_user.username} overrode the stats refresh cooldown ({remaining}s remaining)")
        
        # Clear cache
        cache_db.clear_account_stats()
        
        # Fetch fresh data
        fresh_stats = get_user_data(force=True)
        
        if fresh_stats:
            logger.info("Successfully refreshed MAM account stats")
            return api_response(fresh_stats)
        else:
            logger.error("Failed to fetch fresh stats from MAM")
            return api_response(error="Failed to fetch stats from MAM", status=503)
            
    except Exception as e:
        logger.error(f"Error refreshing stats: {e}")
        return api_response(error=str(e), status=500)

@api.route('/ping-now', methods=['POST'])
@require_api_key_or_login
def trigger_ping():
    """Trigger an immediate MAM ping"""
    try:
        from ping_mam import ping_mam, seconds_until_manual_ping_allowed
        
        # Rate limit manual pings to protect the MAM account
        remaining = seconds_until_manual_ping_allowed()
        force = force_requested()
        if remaining > 0 and not force:
            return cooldown_response(remaining, "A MAM ping")
        if remaining > 0:
            logger.warning(f"Admin {g.api_user.username} overrode the manual ping cooldown ({remaining}s remaining)")
        
        # Trigger ping with manual trigger type
        result = ping_mam(trigger_type='manual_api')
        
        return api_response({
            'ping_triggered': True,
            'result': result
        })
        
    except Exception as e:
        logger.error(f"Error triggering ping: {e}")
        return api_response(error=str(e), status=500)

@api.route('/scheduler/status')
@require_api_key
def scheduler_status():
    """Get scheduler status"""
    try:
        from ping_mam import PingScheduler
        
        next_run = PingScheduler.get_next_run_time()
        
        return api_response({
            'next_run': next_run.isoformat() if next_run else None,
            'scheduler_active': next_run is not None
        })
        
    except Exception as e:
        logger.error(f"Error getting scheduler status: {e}")
        return api_response(error=str(e), status=500)

@api.route('/import/monitor/status')
@require_api_key_or_login
def get_import_monitor_status():
    """Get transfer monitor status"""
    import os
    
    try:
        from torrent_stats import get_pending_db
        
        pid_file = "/tmp/transfer_monitor.pid"
        status = {
            'running': False,
            'pid': None,
            'uptime_seconds': None,
            'pending_count': 0,
            'failed_count': 0,
            'last_activity': None
        }
        
        # Check if PID file exists
        if os.path.exists(pid_file):
            try:
                with open(pid_file, 'r') as f:
                    pid = int(f.read().strip())
                
                # Check if process is actually running
                try:
                    os.kill(pid, 0)  # Doesn't kill, just checks if process exists
                    status['running'] = True
                    status['pid'] = pid
                    
                    # Calculate uptime from PID file modification time
                    pid_mtime = os.path.getmtime(pid_file)
                    status['uptime_seconds'] = int(time.time() - pid_mtime)
                    status['last_activity'] = datetime.fromtimestamp(pid_mtime).isoformat()
                except (OSError, ProcessLookupError):
                    # Process doesn't exist - stale PID file
                    status['running'] = False
                    status['pid'] = None
            except (ValueError, OSError):
                pass
        
        # Get queue stats from database
        pending_db = get_pending_db()
        status['pending_count'] = pending_db.get_pending_count()
        status['failed_count'] = pending_db.get_failed_count()
        
        # Get recent failed transfers
        failed_transfers = pending_db.get_failed_transfers()
        status['recent_failures'] = [
            {
                'title': f['title'] or f['torrent_hash'][:8],
                'error': f['error_message'],
                'retry_count': f['retry_count']
            }
            for f in failed_transfers[:5]
        ]
        
        return api_response(status)
        
    except Exception as e:
        logger.error(f"Error getting transfer monitor status: {e}")
        return api_response(error=str(e), status=500)

@api.route('/api-usage')
@require_api_key
def get_api_usage():
    """Get API usage statistics (admin only or own usage for users)"""
    try:
        from models import APIUsageLog
        from sqlalchemy import func, desc
        
        # Get query parameters
        limit = min(int(request.args.get('limit', 100)), 1000)
        user_filter = request.args.get('user')
        
        query = APIUsageLog.query
        
        # If not admin, only show own logs
        if g.api_user.role != 'admin':
            query = query.filter_by(username=g.api_user.username)
        elif user_filter:
            # Admin can filter by specific user
            query = query.filter_by(username=user_filter)
        
        logs = query.order_by(desc(APIUsageLog.timestamp)).limit(limit).all()
        
        return api_response({
            'count': len(logs),
            'showing_user': user_filter or g.api_user.username if g.api_user.role != 'admin' else 'all',
            'logs': [
                {
                    'timestamp': log.timestamp.isoformat(),
                    'username': log.username,
                    'endpoint': log.endpoint,
                    'method': log.method,
                    'status_code': log.status_code,
                    'response_time_ms': round(log.response_time_ms, 2) if log.response_time_ms else None,
                    'ip_address': log.ip_address if g.api_user.role == 'admin' else 'hidden'
                }
                for log in logs
            ]
        })
    except Exception as e:
        logger.error(f"Error getting API usage: {e}")
        return api_response(error=str(e), status=500)

#----------------------------------------------------------------------------#
# API Documentation
#----------------------------------------------------------------------------#

@api.route('/docs')
def api_docs():
    """API documentation endpoint"""
    docs = {
        'version': '1.0',
        'authentication': {
            'description': 'Per-user API key (generated on the profile page) via X-API-Key header or api_key query param. '
                           'Endpoints marked for sessions also accept a logged-in browser session.',
            'header_example': 'X-API-Key: your-api-key',
            'query_example': '?api_key=your-api-key'
        },
        'endpoints': {
            'public': [
                {
                    'path': '/api/health',
                    'method': 'GET',
                    'description': 'Health check endpoint',
                    'auth_required': False
                },
                {
                    'path': '/api/docs',
                    'method': 'GET',
                    'description': 'API documentation',
                    'auth_required': False
                },
                {
                    'path': '/api/manifest.json',
                    'method': 'GET',
                    'description': 'PWA manifest',
                    'auth_required': False
                },
                {
                    'path': '/api/sw.js',
                    'method': 'GET',
                    'description': 'Service worker',
                    'auth_required': False
                }
            ],
            'protected': [
                {
                    'path': '/api/status',
                    'method': 'GET',
                    'description': 'System status and uptime percentage',
                    'auth_required': True
                },
                {
                    'path': '/api/next-scheduled-run',
                    'method': 'GET',
                    'description': 'Next scheduled ping time',
                    'auth_required': True
                },
                {
                    'path': '/api/history',
                    'method': 'GET',
                    'description': 'Connection history (default 50 records)',
                    'auth_required': True
                },
                {
                    'path': '/api/history/<limit>',
                    'method': 'GET',
                    'description': 'Connection history with custom limit (max 1000)',
                    'auth_required': True
                },
                {
                    'path': '/api/export-as-csv',
                    'method': 'GET',
                    'description': 'Export recent 100 connections as CSV',
                    'auth_required': True
                },
                {
                    'path': '/api/export-as-csv/<start>/<end>',
                    'method': 'GET',
                    'description': 'Export date range as CSV (dates in YYYY-MM-DD format)',
                    'auth_required': True
                },
                {
                    'path': '/api/account',
                    'method': 'GET',
                    'description': 'Cached MAM account statistics',
                    'auth_required': True
                },
                {
                    'path': '/api/refresh-stats',
                    'method': 'POST',
                    'description': 'Force refresh MAM account statistics',
                    'auth_required': True
                },
                {
                    'path': '/api/ping-now',
                    'method': 'POST',
                    'description': 'Trigger immediate MAM ping',
                    'auth_required': True
                },
                {
                    'path': '/api/scheduler/status',
                    'method': 'GET',
                    'description': 'Scheduler status and next run time',
                    'auth_required': True
                }
            ],
            'torrents': [
                {
                    'path': '/api/search',
                    'method': 'POST',
                    'description': 'Search MAM. Results include each torrent\'s id, dl, free, vip and fl_vip flags. '
                                   'data.found and pagination.total_results are MAM\'s full result count; '
                                   'data.total is the number of rows returned.',
                    'auth_required': True,
                    'body': {
                        'query': 'str (required)',
                        'formats': 'list of ebooks|audiobooks|musicology|radio (default ["ebooks"])',
                        'page': 'int, 1-based (default 1)',
                        'fetch_all': 'bool (default false)',
                        'sort_type': 'str (default "default")',
                        'search_scope': 'both|title|author (default "both")',
                        'search_filter': 'all|fl|VIP|active (default "all")'
                    }
                },
                {
                    'path': '/api/torrents/add',
                    'method': 'POST',
                    'description': 'Download a MAM torrent server-side and add it to the configured download client. '
                                   'The torrent URL is always built by Momamouse; torrent_url is only accepted for '
                                   'MAM download links (legacy).',
                    'auth_required': True,
                    'body': {
                        'mam_torrent_id': 'int (this or dl is required)',
                        'dl': 'str, the dl hash from a search result',
                        'title': 'str (optional)',
                        'author': 'str (optional)',
                        'format': 'str (optional)',
                        'size_bytes': 'int (optional)',
                        'client_ref': 'str <= 128 chars (optional) - caller\'s reference. Library apps should use /api/library/v1 instead',
                        'requested_by': 'str <= 128 chars (optional)',
                        'use_fl_wedge': 'bool (optional) - spend a freeleech wedge unless already free; needs mam_torrent_id',
                        'freeleech_only': 'bool (optional) - refuse torrents that are not (known to be) freeleech'
                    },
                    'response': {
                        'torrent_hash': 'infohash (40 hex chars)',
                        'duplicate': 'true if the client already had the torrent',
                        'client': 'download client name',
                        'category': 'download client category',
                        'free': 'bool or null when unknown',
                        'vip': 'bool or null when unknown'
                    },
                    'errors': ['MISSING_TORRENT', 'INVALID_TORRENT_ID', 'INVALID_DL', 'INVALID_TORRENT_URL',
                               'VIP_ONLY (403)', 'NOT_FREELEECH (409)', 'FREELEECH_UNKNOWN (409)',
                               'DOWNLOADS_DISABLED (403)', 'DOWNLOAD_CLIENT_ERROR (502)']
                },
                {
                    'path': '/api/torrents/<hash>',
                    'method': 'GET',
                    'description': 'Status of a torrent by infohash, combining the download client and the import queue',
                    'auth_required': True,
                    'response': {
                        'state': 'downloading|seeding|paused|transferring|transferred|failed|unknown',
                        'progress': 'float 0-1',
                        'eta_seconds': 'int or null',
                        'size_bytes': 'int or null',
                        'transfer': 'pending|transferred|failed|null',
                        'transferred_files': 'list of file names written to the import folder',
                        'error': 'str or null'
                    }
                },
                {
                    'path': '/api/library/v1/info',
                    'method': 'GET',
                    'description': 'Library API: what this source offers (kinds, search scopes, request options). '
                                   'See https://momamouse.mom/reference/library-api/',
                    'auth_required': True
                },
                {
                    'path': '/api/library/v1/search',
                    'method': 'POST',
                    'description': 'Library API: search MAM, items in a neutral shape with badges, stats & requestable',
                    'auth_required': True,
                    'body': {'query': 'str (required)', 'kind': 'ebooks|audiobooks', 'page': 'int, 1-based',
                             'scope': 'both|title|author', 'options': '{freeleech_only: bool, use_fl_wedge: bool}'}
                },
                {
                    'path': '/api/library/v1/requests',
                    'method': 'POST',
                    'description': 'Library API: request a search item, answers 202 with remote_id (the torrent hash)',
                    'auth_required': True,
                    'body': {'id': 'str (required)', 'client_ref': 'str <= 128 chars (required)',
                             'requested_by': 'str (optional)', 'title': 'str', 'authors': 'list', 'options': 'object'}
                },
                {
                    'path': '/api/library/v1/requests/<client_ref>',
                    'method': 'GET',
                    'description': 'Library API: queued|downloading|paused|transferring|delivered|done|failed, '
                                   'with progress, eta_seconds, error & files (names in the import folder). 404 when unknown',
                    'auth_required': True
                }
            ]
        },
        'response_format': {
            'success': {
                'success': True,
                'timestamp': '2025-11-20T12:00:00.000000',
                'data': '...response data...'
            },
            'error': {
                'success': False,
                'timestamp': '2025-11-20T12:00:00.000000',
                'error': 'Error message',
                'code': 'ERROR_CODE'
            }
        }
    }
    return jsonify(docs)

# Enable as progressive web-app / PWA
@api.route('/manifest.json')
def serve_manifest():
    """PWA manifest"""
    return send_file('manifest.json', mimetype='application/manifest+json')

@api.route('/sw.js')
def serve_sw():
    """PWA service worker"""
    return send_file('sw.js', mimetype='application/javascript')