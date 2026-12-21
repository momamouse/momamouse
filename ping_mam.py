from flask import Blueprint, redirect, url_for, request, flash
from flask_login import login_required, current_user
from datetime import datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler

from constants import TZ, MANUAL_PING_COOLDOWN, PING_INTERVAL_MINUTES, PURCHASE_CHECK_INTERVAL_MINUTES
import mam_session

from connection_db import ConnectionDB
cache_db = ConnectionDB()

from settings import SettingsDB
settings = SettingsDB()

from logger import setup_logger
logger = setup_logger(__name__)

# Create Blueprint for Pinger
pinger = Blueprint('pinger', __name__)

#----------------------------------------------------------------------------#
# Ping Scheduler
#----------------------------------------------------------------------------#

class PingScheduler:
    _instance = None
    _mam_pinger = None
    _cache_cleaner = None
    _purchaser = None
    
    @classmethod
    def get_instance(cls):
        if cls._instance is None:
            cls._instance = BackgroundScheduler(timezone=TZ)
            
            cls._mam_pinger = cls._instance.add_job(
                ping_mam, 
                'interval', 
                minutes=PING_INTERVAL_MINUTES,
                next_run_time=first_ping_time(cache_db.get_last_ping_time()),
                misfire_grace_time=300,  # 5 minutes grace time
                coalesce=True
            )
            
            # Schedule cache cleanup every 6 hours
            cls._cache_cleaner = cls._instance.add_job(
                cleanup_caches,
                'interval',
                hours=6,
                misfire_grace_time=600,
                coalesce=True
            )

            # Bonus store automation (does nothing unless enabled in Settings → Automation)
            cls._purchaser = cls._instance.add_job(
                run_purchase_automation,
                'interval',
                minutes=PURCHASE_CHECK_INTERVAL_MINUTES,
                next_run_time=datetime.now() + timedelta(minutes=5),
                misfire_grace_time=600,
                coalesce=True
            )
            
            cls._instance.start()
            logger.info(f"MAM Ping Scheduler started! Interval: {PING_INTERVAL_MINUTES} minutes. Next run at {cls._mam_pinger.next_run_time}")
            logger.info(f"Cache Cleanup Scheduler started! Interval: 6 hours. Next run at {cls._cache_cleaner.next_run_time}")
        return cls._instance, cls._mam_pinger

    @classmethod
    def get_next_run_time(cls):
        if not cls._mam_pinger:
            # Initialize the scheduler if it hasn't been started yet
            cls.get_instance()
        return cls._mam_pinger.next_run_time if cls._mam_pinger else datetime.now() + timedelta(hours=1)

#----------------------------------------------------------------------------#
# Functions
#----------------------------------------------------------------------------#

def first_ping_time(last_ping: datetime | None, now: datetime | None = None) -> datetime:
    """Schedules the first ping from the last one so restarts don't reset the interval"""
    first_run = (now or datetime.now()) + timedelta(minutes=1)
    if last_ping:
        first_run = max(first_run, last_ping + timedelta(minutes=PING_INTERVAL_MINUTES))
    return first_run

def ping_mam(trigger_type="auto"):
    app_settings = settings.get_settings("app")
    if not app_settings["ping_mam_enabled"]:
        logger.info("MAM Pinger Service is currently disabled the the user in the Settings Panel, skipping scheduled ping...")
        return
    if trigger_type == "auto" and mam_session.is_paused():
        logger.info("Skipping automatic MAM ping: MAM said the session is no longer valid. Enter a new MAM ID or use Ping Now to retry.")
        mam_session.check_expiry()
        return

    timestamp = datetime.now()
    logger.info(f"\n[{timestamp}] Pinging MAM...")
    result = mam_session.ping_seedbox()

    logger.debug("MAM ping results:\n"
        f"   Timestamp - {timestamp}\n"
        f"   IP / ASN seen by MAM - {result['ip']} / AS{result['asn']} ({result['as_org']})\n"
        f"   Connection - {result['connection']}\n"
        f"   Success - {result['success']}\n"
        f"   msg - {result['msg']}\n"
        f"   Trigger Type - {trigger_type}\n")
    
    cache_db.add_connection_to_db({
        "timestamp": timestamp,
        "external_ip": result["ip"] or "Unknown",
        "connection": result["connection"],
        "success": result["success"],
        "msg": result["msg"],
        "trigger_type": trigger_type,
        "asn": result["asn"],
        "as_org": result["as_org"],
    })
    _log_network_change(result)
    mam_session.record_ping_result(result)
    mam_session.check_expiry()

    next_run = PingScheduler.get_next_run_time()
    logger.info(f"[{datetime.now()}] Next automatic run at {next_run}...")

_last_network = None

def _log_network_change(result):
    global _last_network
    if not result["ip"]:
        return
    network = (result["ip"], result["asn"])
    if _last_network and network != _last_network:
        logger.info(f"Network change: IP {_last_network[0]} -> {network[0]}, ASN {_last_network[1]} -> {network[1]} ({result['as_org']})")
    _last_network = network

def seconds_until_manual_ping_allowed() -> int:
    """Manual pings have to wait MANUAL_PING_COOLDOWN after the last ping"""
    last_ping = cache_db.get_last_ping_time()
    if not last_ping:
        return 0
    elapsed = (datetime.now() - last_ping).total_seconds()
    return max(0, int(MANUAL_PING_COOLDOWN - elapsed))

def format_wait(seconds: int) -> str:
    minutes, secs = divmod(int(seconds), 60)
    return f"{minutes}m {secs}s" if minutes else f"{secs}s"

def run_purchase_automation():
    try:
        from bonus_store import run_automation
        run_automation()
    except Exception as e:
        logger.exception(f"Error during purchase automation: {e}")

#----------------------------------------------------------------------------#
# Cache Cleanup Function
#----------------------------------------------------------------------------#

def cleanup_caches():
    """Periodic cleanup of expired cache entries"""
    try:
        from cache import CacheDB
        cache = CacheDB()
        
        logger.info("Running scheduled cache cleanup...")
        
        # Get stats before cleanup
        before_stats = cache.get_cache_stats()
        logger.info(f"Cache stats before cleanup: {before_stats}")
        
        # Run cleanup operations
        cache.cleanup_old_sessions()
        cache.cleanup_expired_query_cache()
        
        # Get stats after cleanup
        after_stats = cache.get_cache_stats()
        logger.info(f"Cache stats after cleanup: {after_stats}")
        
        # Log what was cleaned
        for table, before_count in before_stats.items():
            after_count = after_stats.get(table, 0)
            if before_count != after_count:
                logger.info(f"Cleaned {before_count - after_count} entries from {table}")
        
    except Exception as e:
        logger.error(f"Error during cache cleanup: {e}")

#----------------------------------------------------------------------------#
# Routes
#----------------------------------------------------------------------------#
@pinger.route('/ping-mam', methods=['POST'])
@login_required
def ping_mam_manual():
    wait = seconds_until_manual_ping_allowed()
    force = request.form.get('force') == '1' and current_user.role == 'admin'
    if wait and not force:
        flash(f"MAM was pinged recently. To protect your account, try again in {format_wait(wait)}.", 'warning')
        return redirect(url_for('index.render_index'))
    if wait and force:
        logger.warning(f"Admin {current_user.username} overrode the manual ping cooldown ({wait}s remaining)")
    ping_mam(trigger_type="manual")
    return redirect(url_for('index.render_index'))