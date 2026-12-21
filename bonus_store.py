import json
import math
import os
import threading
import time
from datetime import datetime, timedelta, timezone

import requests
from urllib3.exceptions import NewConnectionError
from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user

import mam_session
from auth import admin_required
from constants import (CONFIG_DIR, BP_PER_UPLOAD_GB, BP_PER_VIP_WEEK, MIN_UPLOAD_GB, VIP_CAP_DAYS,
                       VIP_MIN_PURCHASE_DAYS, VIP_ELIGIBLE_CLASSES, PURCHASE_FAILURE_BACKOFF_HOURS)
from purchases_db import PurchasesDB
from settings import SettingsDB

from logger import setup_logger
logger = setup_logger(__name__)

bonus = Blueprint('bonus', __name__)

BONUS_BUY_URL = "https://www.myanonamouse.net/json/bonusBuy.php/"
STATE_FILE = os.path.join(CONFIG_DIR, "bonus_store.json")
VIP_UNTIL_FORMAT = "%Y-%m-%d %H:%M:%S"  # UTC
RECHECK_HOURS = 6  # hours before checking again when something can't be bought yet
STATS_MAX_AGE = 120  # seconds, refetch stats older than this before buying

# So the hourly job and the buy buttons can't run at the same time
_lock = threading.Lock()

#----------------------------------------------------------------------------#
# Store Requests
#----------------------------------------------------------------------------#

def _definitely_not_sent(error: requests.exceptions.RequestException) -> bool:
    """True if the request never got to MAM"""
    if isinstance(error, requests.exceptions.ConnectTimeout):
        return True
    reason = error.args[0] if error.args else None
    reason = getattr(reason, "reason", reason)
    return isinstance(reason, NewConnectionError)  # DNS failures too


def _buy(params: dict) -> dict:
    """Makes one bonusBuy.php request"""
    try:
        response = mam_session.mam_request("GET", BONUS_BUY_URL, params={**params, "_": int(time.time() * 1000)})
    except requests.exceptions.RequestException as e:
        if _definitely_not_sent(e):
            return {"status": "failed", "message": "Could not reach MAM, nothing was bought.", "data": {}}
        return {"status": "unknown", "data": {},
                "message": "MAM didn't answer, so the purchase may or may not have gone through. Check MAM before buying again."}

    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return {"status": "failed", "data": {},
                "message": f"MAM didn't return JSON (HTTP {response.status_code}). The session may need a new MAM ID."}
    if response.status_code != 200 or not data.get("success"):
        return {"status": "failed", "data": data, "message": str(data.get("error") or f"HTTP {response.status_code}")}
    return {"status": "success", "data": data, "message": ""}


def _float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _purchase(item: str, amount: str, params: dict, trigger: str, points_before: float | None,
              estimated_cost: float, notify: bool = True) -> dict:
    """Logs the attempt, buys, saves the result & sends a notification"""
    db = PurchasesDB()
    purchase_id = db.start(item, amount, trigger, points_before, estimated_cost)
    logger.info(f"Buying {item} ({amount}, {trigger}), estimated cost {estimated_cost:,.0f} BP")
    result = _buy(params)

    points_after = _float(result["data"].get("seedbonus")) if result["status"] == "success" else None
    if result["status"] == "success":
        if item != "vip" or points_before is None or points_after is None:
            spent = estimated_cost  # upload credit has a fixed price
        else:
            spent = round(points_before - points_after)  # don't know how much VIP max buys until after
        credited = result["data"].get("amount")
        message = f"MAM credited {credited}" if credited not in (None, "") else "Bought"
    elif result["status"] == "unknown":
        spent, message = estimated_cost, result["message"]
    else:
        spent, message = 0, result["message"]
    db.finish(purchase_id, result["status"], message, points_after, spent)

    try:
        from cache import CacheDB
        CacheDB().invalidate_account_stats()
    except Exception as e:
        logger.error(f"Could not invalidate cached account stats: {e}")

    label = "VIP" if item == "vip" else f"{amount} of upload credit" if item == "upload" else amount
    if result["status"] == "success":
        balance = f" Balance: {points_after:,.0f} BP." if points_after is not None else ""
        text = f"🛒 Momamouse bought {label} for {spent:,.0f} BP ({trigger}).{balance}"
        logger.info(text)
    elif result["status"] == "unknown":
        text = f"⚠️ Momamouse tried to buy {label} but {result['message']}"
        logger.warning(text)
    else:
        text = f"⚠️ Momamouse couldn't buy {label}: {result['message']}"
        logger.warning(text)
    if notify:
        from notifications import send_telegram
        try:
            send_telegram(text)
        except Exception as e:
            logger.error(f"Failed to send purchase notification: {type(e).__name__}")

    return result | {"spent": spent, "points_after": points_after}

#----------------------------------------------------------------------------#
# Planning
#----------------------------------------------------------------------------#

def vip_days_remaining(stats: dict | None, now: datetime | None = None) -> float | None:
    """Days of VIP left, None if unknown"""
    vip_until = (stats or {}).get("vip_until")
    if not isinstance(vip_until, str) or not vip_until.strip():
        return None
    try:
        expires = datetime.strptime(vip_until.strip(), VIP_UNTIL_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return (expires - (now or datetime.now(timezone.utc))).total_seconds() / 86400


def plan_vip(stats: dict, now: datetime | None = None) -> dict:
    """Works out if a max VIP purchase is possible & roughly what it'll cost"""
    now = now or datetime.now(timezone.utc)
    classname = stats.get("classname")
    plan = {"ok": False, "reason": "", "weeks": 0, "cost": 0, "eligible_at": None}
    if classname not in VIP_ELIGIBLE_CLASSES:
        return plan | {"reason": f"Only Power Users and VIPs can buy VIP (your class is {classname or 'unknown'})."}

    remaining = vip_days_remaining(stats, now)
    if remaining is None:
        if classname == "VIP":
            return plan | {"reason": "MAM didn't say when your VIP ends, so Momamouse can't tell how much it can buy."}
        remaining = 0.0
    remaining = max(remaining, 0.0)
    room = VIP_CAP_DAYS - remaining
    if room < VIP_MIN_PURCHASE_DAYS:
        eligible_at = (now + timedelta(days=VIP_MIN_PURCHASE_DAYS - room)).astimezone().replace(tzinfo=None)
        return plan | {"eligible_at": eligible_at,
                       "reason": f"VIP has {remaining:.1f} days left. MAM caps VIP at {VIP_CAP_DAYS} days and sells at least a week, "
                                 f"so the next purchase is possible from {eligible_at:%d %b %H:%M}."}
    weeks = math.ceil(room / 7)  # round up to be safe
    return plan | {"ok": True, "weeks": weeks, "cost": weeks * BP_PER_VIP_WEEK}


def plan_upload(points: float, reserve: float, allowance: float) -> dict:
    """Works out how much upload credit to buy with the points over the minimum"""
    budget = min(points - reserve, allowance)
    gb = max(int(budget // BP_PER_UPLOAD_GB), 0)
    if gb < MIN_UPLOAD_GB:
        return {"ok": False, "gb": gb, "cost": 0,
                "reason": f"{points:,.0f} BP leaves room for {gb} GB above the {reserve:,.0f} BP minimum and within the daily cap; "
                          f"MAM sells at least {MIN_UPLOAD_GB} GB at a time."}
    return {"ok": True, "gb": gb, "cost": gb * BP_PER_UPLOAD_GB, "reason": ""}

#----------------------------------------------------------------------------#
# State
#----------------------------------------------------------------------------#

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


def _set_next_check(state: dict, item: str, when: datetime, reason: str) -> None:
    state.setdefault("next_check", {})[item] = when.isoformat()
    state.setdefault("reason", {})[item] = reason


def _blocked_until(item: str, now: datetime, state: dict, db: PurchasesDB, interval: timedelta | None) -> datetime | None:
    """Returns when this item can next be bought, None if it can be bought now"""
    candidates = []
    next_check = state.get("next_check", {}).get(item)
    if next_check:
        candidates.append(datetime.fromisoformat(next_check))
    last = db.last_attempt(item)
    if last:
        when, status = last
        if status in ("failed", "unknown", "pending"):
            candidates.append(when + timedelta(hours=PURCHASE_FAILURE_BACKOFF_HOURS))
        elif interval:
            candidates.append(when + interval)
    later = [c for c in candidates if c > now]
    return max(later) if later else None


def _session_problem() -> str | None:
    state = mam_session.load_state()
    if state.get("paused") or state.get("status") in ("dead", "rejected"):
        return f"the MAM session isn't working ({state.get('msg')})"
    if state.get("unreachable_alerted"):
        return "MAM can't be reached"
    return None


def _account_stats(max_age: float = STATS_MAX_AGE) -> dict | None:
    """Gets account stats, from the cache if recent enough"""
    from cache import CacheDB
    from mam_api import request_user_data
    cache = CacheDB()
    age = cache.get_account_stats_age()
    if age is not None and age <= max_age:
        stats = cache.get_account_stats()
        if stats:
            return stats
    try:
        stats = request_user_data()
    except requests.exceptions.RequestException as e:
        logger.error(f"Could not fetch account stats from MAM: {e}")
        return None
    if stats:
        cache.cache_account_stats(stats)
    return stats

#----------------------------------------------------------------------------#
# Automation
#----------------------------------------------------------------------------#

def run_automation() -> None:
    with _lock:
        _run_automation()


def _run_automation() -> None:
    app_settings = SettingsDB().get_settings("app")
    vip_on = bool(app_settings.get("auto_purchase_vip"))
    upload_on = bool(app_settings.get("auto_purchase_upload"))
    if not (vip_on or upload_on):
        return

    problem = _session_problem()
    if problem:
        logger.info(f"Skipping automatic purchases: {problem}")
        return

    now = datetime.now()
    state = load_state()
    db = PurchasesDB()
    interval = timedelta(hours=max(int(app_settings.get("upload_purchase_interval_hours") or 6), 1))
    vip_due = vip_on and _blocked_until("vip", now, state, db, None) is None
    upload_due = upload_on and _blocked_until("upload", now, state, db, interval) is None
    if not (vip_due or upload_due):
        return

    stats = _account_stats()
    if not stats or _float(stats.get("seedbonus")) is None:
        logger.warning("Skipping automatic purchases: couldn't get your Bonus Points from MAM")
        return

    points = _float(stats["seedbonus"])
    reserve = float(app_settings.get("minimum_bonus") or 0)
    cap = float(app_settings.get("daily_spend_cap") or 0)
    allowance = cap - db.spent_last_24h()
    logger.info(f"Purchase check: {points:,.0f} BP, minimum {reserve:,.0f} BP, {max(allowance, 0):,.0f} BP left in today's cap")

    if vip_due:
        plan = plan_vip(stats)
        if not plan["ok"]:
            _set_next_check(state, "vip", plan["eligible_at"] or now + timedelta(hours=RECHECK_HOURS), plan["reason"])
            logger.info(f"No VIP purchase: {plan['reason']}")
        elif points - plan["cost"] < reserve:
            reason = f"Buying up to {plan['weeks']} weeks of VIP (~{plan['cost']:,} BP) would go below the {reserve:,.0f} BP minimum."
            _set_next_check(state, "vip", now + timedelta(hours=RECHECK_HOURS), reason)
            logger.info(f"No VIP purchase: {reason}")
        elif plan["cost"] > allowance:
            reason = f"Buying up to {plan['weeks']} weeks of VIP (~{plan['cost']:,} BP) would exceed the daily spending cap."
            _set_next_check(state, "vip", now + timedelta(hours=RECHECK_HOURS), reason)
            logger.info(f"No VIP purchase: {reason}")
        else:
            result = _purchase("vip", f"max (up to {plan['weeks']} weeks)", {"spendtype": "VIP", "duration": "max"},
                               "auto", points, plan["cost"])
            state.get("next_check", {}).pop("vip", None)
            points = result["points_after"] if result["points_after"] is not None else points - result["spent"]
            allowance -= result["spent"]
            if result["status"] != "success":
                upload_due = False  # stop if that purchase didn't go through

    if upload_due:
        plan = plan_upload(points, reserve, allowance)
        if not plan["ok"]:
            _set_next_check(state, "upload", now + interval, plan["reason"])
            logger.info(f"No upload credit purchase: {plan['reason']}")
        else:
            _purchase("upload", f"{plan['gb']} GB", {"spendtype": "upload", "amount": plan["gb"]}, "auto", points, plan["cost"])
            state.get("next_check", {}).pop("upload", None)

    save_state(state)

#----------------------------------------------------------------------------#
# Routes
#----------------------------------------------------------------------------#

@bonus.app_template_filter('vip_until_text')
def vip_until_text(stats) -> str:
    """VIP expiry text for the dashboard"""
    remaining = vip_days_remaining(stats if isinstance(stats, dict) else None)
    if remaining is None or remaining <= 0:
        return ""
    expires = datetime.strptime(stats["vip_until"].strip(), VIP_UNTIL_FORMAT).replace(tzinfo=timezone.utc).astimezone()
    return f"VIP until {expires:%d %b %Y} ({remaining:.0f} days)"


@bonus.route('/bonus')
@login_required
@admin_required
def render_bonus_store():
    from constants import get_random_welcome_message
    from mam_api import get_user_data
    stats = get_user_data() or {}
    app_settings = SettingsDB().get_settings("app")
    db = PurchasesDB()
    points = _float(stats.get("seedbonus"))
    vip_plan = plan_vip(stats) if stats else None
    state = load_state()
    interval = timedelta(hours=max(int(app_settings.get("upload_purchase_interval_hours") or 6), 1))
    now = datetime.now()
    automation = {
        "vip": {"on": bool(app_settings.get("auto_purchase_vip")),
                "next": _blocked_until("vip", now, state, db, None), "reason": state.get("reason", {}).get("vip")},
        "upload": {"on": bool(app_settings.get("auto_purchase_upload")),
                   "next": _blocked_until("upload", now, state, db, interval), "reason": state.get("reason", {}).get("upload")},
    }
    max_gb = int(points // BP_PER_UPLOAD_GB) if points is not None else 0
    return render_template(
        'bonus_store.html', page_title="Bonus Store", welcome_message=get_random_welcome_message(),
        stats=stats, points=points, vip_plan=vip_plan, vip_text=vip_until_text(stats),
        automation=automation, history=db.recent(50), spent_24h=db.spent_last_24h(),
        reserve=app_settings.get("minimum_bonus"), cap=app_settings.get("daily_spend_cap"),
        max_gb=max_gb, min_gb=MIN_UPLOAD_GB, bp_per_gb=BP_PER_UPLOAD_GB, session_problem=_session_problem())


@bonus.route('/bonus/buy-vip', methods=['POST'])
@login_required
@admin_required
def buy_vip_now():
    with _lock:
        stats = _account_stats()
        if not stats:
            flash("Couldn't get your account details from MAM, nothing was bought.", "danger")
            return redirect(url_for('bonus.render_bonus_store'))
        points = _float(stats.get("seedbonus"))
        plan = plan_vip(stats)
        if not plan["ok"]:
            flash(plan["reason"], "warning")
        elif points is not None and points < plan["cost"]:
            flash(f"Up to {plan['weeks']} weeks of VIP can cost ~{plan['cost']:,} BP, more than your {points:,.0f} BP.", "warning")
        else:
            logger.info(f"Admin {current_user.username} is buying VIP manually")
            result = _purchase("vip", f"max (up to {plan['weeks']} weeks)", {"spendtype": "VIP", "duration": "max"},
                               "manual", points, plan["cost"])
            _flash_result(result, "VIP")
    return redirect(url_for('bonus.render_bonus_store'))


@bonus.route('/bonus/buy-upload', methods=['POST'])
@login_required
@admin_required
def buy_upload_now():
    try:
        gb = int(request.form.get('gb', ''))
    except ValueError:
        gb = 0
    if gb < MIN_UPLOAD_GB:
        flash(f"MAM sells at least {MIN_UPLOAD_GB} GB of upload credit at a time to automated buyers.", "warning")
        return redirect(url_for('bonus.render_bonus_store'))
    with _lock:
        stats = _account_stats()
        points = _float((stats or {}).get("seedbonus"))
        cost = gb * BP_PER_UPLOAD_GB
        if points is None:
            flash("Couldn't get your Bonus Points from MAM, nothing was bought.", "danger")
        elif points < cost:
            flash(f"{gb} GB costs {cost:,} BP, more than your {points:,.0f} BP.", "warning")
        else:
            logger.info(f"Admin {current_user.username} is buying {gb} GB of upload credit manually")
            result = _purchase("upload", f"{gb} GB", {"spendtype": "upload", "amount": gb}, "manual", points, cost)
            _flash_result(result, f"{gb} GB of upload credit")
    return redirect(url_for('bonus.render_bonus_store'))


@bonus.route('/bonus/check-access', methods=['POST'])
@login_required
@admin_required
def check_store_access():
    """Asks for 1 GB which MAM always refuses (50 GB min), so it's a free way of testing the store works"""
    with _lock:
        stats = _account_stats()
        result = _purchase("access-check", "1 GB (access check)", {"spendtype": "upload", "amount": 1}, "manual",
                           _float((stats or {}).get("seedbonus")), BP_PER_UPLOAD_GB, notify=False)
    message = result["message"]
    if result["status"] == "failed" and str(MIN_UPLOAD_GB) in message:
        flash(f"The bonus store accepts this session. MAM answered: \"{message}\" (nothing was bought).", "success")
    elif result["status"] == "success":
        flash(f"MAM accepted a 1 GB purchase ({result['spent']:,.0f} BP), so its 50 GB minimum may have changed.", "warning")
    else:
        flash(f"The bonus store didn't accept the request: {message}", "danger")
    return redirect(url_for('bonus.render_bonus_store'))


def _flash_result(result: dict, label: str) -> None:
    if result["status"] == "success":
        balance = f" Balance: {result['points_after']:,.0f} BP." if result["points_after"] is not None else ""
        flash(f"Bought {label} for {result['spent']:,.0f} BP.{balance}", "success")
    elif result["status"] == "unknown":
        flash(f"Buying {label}: {result['message']}", "warning")
    else:
        flash(f"MAM refused to sell {label}: {result['message']}", "danger")
