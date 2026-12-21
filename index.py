from flask import render_template, Blueprint, redirect, url_for, flash, abort
from flask_login import login_required, current_user
from datetime import datetime

from constants import *

from connection_db import ConnectionDB
from ping_mam import seconds_until_manual_ping_allowed
db = ConnectionDB()

from logger import setup_logger
logger = setup_logger(__name__)

# Create Blueprint for Index
index = Blueprint('index', __name__)

#----------------------------------------------------------------------------#
# Functions
#----------------------------------------------------------------------------#

def get_current_status_newest_ip(past_runs):
    now = datetime.now()
    newest_run = {}
    for index, run in enumerate(past_runs):
        timestamp = datetime.strptime(run[0], '%Y-%m-%d %H:%M:%S.%f')
        current_delta = now - timestamp
        if index == 0:
            newest_run = {"index":index,
                        "delta":current_delta}
        else:
            if current_delta < newest_run["delta"]:
                newest_run = {"index":index,
                            "delta":current_delta}

    newest_success = past_runs[newest_run['index']][3]
    newest_ip = past_runs[newest_run['index']][1]
    if bool(newest_success):
        current_status = "Connected!"
    else:
        if past_runs[newest_run['index']][4] == "Last change too recent":
            current_status = "Possible Problem - Last change too recent"
        else:
            current_status = "There's a problem"

    return newest_ip, current_status

def get_date_range(past_runs) -> tuple[str,str]:
    start_timestamp = past_runs[-1]['timestamp']
    end_timestamp = past_runs[0]['timestamp']

    start_date = start_timestamp.split(' ')[0]
    end_date = end_timestamp.split(' ')[0]

    return start_date, end_date

#----------------------------------------------------------------------------#
# Routes
#----------------------------------------------------------------------------#
@index.route('/')
@index.route('/<start_date>/<end_date>')
@login_required
def render_index(start_date=False, end_date=False):
    MAM_ID = get_mam_id()
    if not MAM_ID and current_user.role == 'admin':
        flash('Please set your MAM ID to get started.', 'info')
        return redirect(url_for('setup_mam_id'))
        
    if MAM_ID:
        # Get top banner info
        next_run, mam_stats = get_top_banner_info()

        if not mam_stats:
            logger.info("ALERT TO ADMIN - THE MAM_ID PROVIDED IS NOT WORKING. CHECK IT FOR TYPOS & IF NONE ARE PRESENT, CONSIDER GENERATING A NEW ONE")
            from constants import error_html_no_response_stats
            return render_template('error.html', error_code=None, error=error_html_no_response_stats(MAM_ID))

        if start_date and end_date:
            # Use start date and end date if provided
            try:
                past_runs = db.get_range_past_connections(start_date, end_date)
            except ValueError:
                abort(400, description="Dates must be YYYY-MM-DD or DD.MM.YYYY")
        else:
            # if not, get data on the 100 most recent 100 MAM connections
            past_runs = db.get_100_recent_connections()
            today = datetime.now().strftime('%Y-%m-%d')
            if past_runs:
                start_date, end_date = get_date_range(past_runs)
            else:
                start_date, end_date = today, today

        # Get current status and newest IP address
        if past_runs:
            newest_ip, current_status = get_current_status_newest_ip(past_runs)
        else:
            newest_ip = "0.0.0.0"
            current_status = "Not Yet Connected to MAM"

        start_date = date_universal_to_standard(start_date)
        end_date = date_universal_to_standard(end_date)

        return render_template('index.html', page_title="Status", welcome_message=get_random_welcome_message(),
                                mam_id=MAM_ID.replace('"', ''), next_run_time=next_run.strftime("%X"), next_run_date=next_run.strftime("%d.%m.%Y"),
                                past_runs=past_runs, current_status=current_status, newest_ip=newest_ip, mam_stats=mam_stats, start_date=start_date, end_date=end_date,
                                ping_cooldown_remaining=seconds_until_manual_ping_allowed())
    else:
        logger.info("ALERT TO ADMIN - NO MAM_ID WAS PROVIDED TO MOMAMOUSE PRIOR TO STARTING. TO RECTIFY THIS ISSUE, FOLLOW THE INSTRUCTIONS IN THE WEB UI")
        return render_template('error.html', error_code=None, error=ERROR_NO_ID)