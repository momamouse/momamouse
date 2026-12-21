#----------------------------------------------------------------------------#
# Imports
#----------------------------------------------------------------------------#
import cherrypy
from flask import Flask, render_template, redirect, url_for, request, flash, jsonify, session, send_file
from flask_wtf import FlaskForm
from flask_wtf.csrf import CSRFProtect, CSRFError
from wtforms import StringField, PasswordField, SubmitField, BooleanField, TextAreaField
from wtforms.validators import DataRequired, EqualTo, Length, ValidationError
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from datetime import datetime, timedelta
from flask_caching import Cache
from werkzeug.exceptions import HTTPException
import os
import re
import secrets
import traceback
#----------------------------------------------------------------------------#
# Internal Imports
#----------------------------------------------------------------------------#
import mam_session
from ping_mam import pinger, PingScheduler
from index import index
from api import api
from mam_api import mam_api
from settings import settings, SettingsDB
from download_clients import download_clients
from library_api import library_api
from torrent_stats import get_blueprint
from models import users, User, APIUsageLog, APIEndpointPermission
from auth import admin_required
from constants import (
    CONFIG_DIR,
    DEFAULT_PASSWORD,
    get_bool_env,
    get_mam_id,
    get_random_welcome_message,
    get_top_banner_info,
    PLACEHOLDER_STATS
)

#----------------------------------------------------------------------------#
# Logging
#----------------------------------------------------------------------------#
from logger import setup_logger
logger = setup_logger(__name__)

#----------------------------------------------------------------------------#
# Settings
#----------------------------------------------------------------------------#
settings_db = SettingsDB().get_settings("app")
import logger as momalogger
momalogger.set_log_level(settings_db.get("log_level"))

#----------------------------------------------------------------------------#
# App Config.
#----------------------------------------------------------------------------#
def load_secret_key() -> str:
    """Gets SECRET_KEY from env or from the secret_key file in CONFIG_DIR"""
    env_key = os.getenv('SECRET_KEY')
    if env_key:
        return env_key
    key_path = os.path.join(CONFIG_DIR, 'secret_key')
    try:
        with open(key_path, 'r') as f:
            key = f.read().strip()
        if key:
            return key
    except FileNotFoundError:
        pass
    key = secrets.token_hex(32)
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write(key)
    logger.info(f"Generated new secret key at {key_path}")
    return key

app = Flask(__name__)
app.config['DEBUG'] = get_bool_env('DEBUG')  # Set DEBUG=true to show tracebacks on error pages
# Reload templates when they change
app.config['TEMPLATES_AUTO_RELOAD'] = True
app.config['SECRET_KEY'] = load_secret_key()  # Required to use session
app.config['SQLALCHEMY_DATABASE_URI'] = f'sqlite:///{CONFIG_DIR}/users.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False  # Suppress warning
app.config['CACHE_TYPE'] = 'SimpleCache'  # Simple in-memory cache
app.config['CACHE_DEFAULT_TIMEOUT'] = 60  # Default cache timeout (60 seconds)
app.config['WTF_CSRF_CHECK_DEFAULT'] = False  # Checked in csrf_protect() instead so API key requests can skip it
app.config['WTF_CSRF_TIME_LIMIT'] = None  # Token lasts as long as the session
users.init_app(app)
csrf = CSRFProtect(app)
cache = Cache(app)  # Initialize Flask-Caching
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=settings_db["remember_me_session_length"])  # Set the session lifetime

#----------------------------------------------------------------------------#
# Login Functionality
#----------------------------------------------------------------------------#
# Initialize Flask-Login
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'  # Redirect to the login page if a user is not logged in

# Flask-Login User Loader
@login_manager.user_loader
def load_user(user_id):
    """
    This function is called by Flask-Login to get the user object from the user ID stored in the session.
    It should return the user object, or None if the user is not found.
    """
    try:
        user = users.session.get(User, int(user_id)) # use db.session.get,  instead of session.get
        if user:
            if user.remember_me_token and not user.is_remember_me_token_valid:
                user.clear_remember_me_token()
                return None
            return user
        else:
            return None
    except Exception as e:
        print(f"Error in load_user: {e}")  # Log the error
        return None

# Forms
def normalize_mam_id(raw: str | None) -> str:
    if raw is None:
        return ""
    return raw.strip()

def validate_mam_id_value(mam_id: str) -> tuple[bool, str]:
    if not mam_id:
        return False, "MAM ID is required."
    if any(ch.isspace() for ch in mam_id):
        return False, "MAM ID cannot contain whitespace."
    if '"' in mam_id or "'" in mam_id:
        return False, "MAM ID cannot contain quotes."
    if len(mam_id) < 292:
        return False, "MAM ID must be at least 292 characters long."
    if len(mam_id) > 292:
        return False, "MAM ID is too long."
    if not re.fullmatch(r"[A-Za-z0-9_-]+", mam_id):
        return False, "MAM ID contains invalid characters."
    return True, ""

class MamIdSetupForm(FlaskForm):
    mam_id = TextAreaField('MAM ID', validators=[
        DataRequired(message='MAM ID is required'),
        Length(min=32, message='MAM ID must be at least 32 characters long')
    ], render_kw={'rows': 4, 'placeholder': 'Paste your MAM ID here...'})
    submit = SubmitField('Save MAM ID')

    def validate_mam_id(self, mam_id):
        normalized = normalize_mam_id(mam_id.data)
        ok, message = validate_mam_id_value(normalized)
        if not ok:
            raise ValidationError(message)
        mam_id.data = normalized

class LoginForm(FlaskForm):
    username = StringField('Username', validators=[DataRequired()])
    password = PasswordField('Password', validators=[DataRequired()])
    remember_me = BooleanField('Remember Me')
    submit = SubmitField('Login')

class ChangePasswordForm(FlaskForm):
    old_password = PasswordField('Old Password', validators=[DataRequired()])
    new_password = PasswordField('New Password', validators=[DataRequired(), Length(min=8)])
    confirm_new_password = PasswordField('Confirm New Password', validators=[DataRequired(), EqualTo('new_password')])
    submit = SubmitField('Change Password')

#----------------------------------------------------------------------------#
# Start Ping Scheduler
#----------------------------------------------------------------------------#
PingScheduler.get_instance()

#----------------------------------------------------------------------------#
# Context Processor
#----------------------------------------------------------------------------#
@app.context_processor
def inject_global_vars():
    # Fetch fresh settings on each request for instant updates
    current_app_settings = SettingsDB().get_settings("app")
    
    MAM_ID = get_mam_id()
    disable_animations = current_app_settings.get("disable_animations", False)
    disable_momamouse_says = current_app_settings.get("disable_momamouse_says", False)
    disable_tutorial_messages = current_app_settings.get("disable_tutorial_messages", False)
    
    if MAM_ID:
        return {
            'disable_animations': disable_animations,
            'disable_momamouse_says': disable_momamouse_says,
            'disable_tutorial_messages': disable_tutorial_messages,
            'mam_id': MAM_ID.replace('"', ''),
            'welcome_message': get_random_welcome_message(),
        }
    return {
            'disable_animations': disable_animations,
            'disable_momamouse_says': disable_momamouse_says,
            'disable_tutorial_messages': disable_tutorial_messages,
            'mam_id': "Not Set",
            'welcome_message': get_random_welcome_message(),
        }

@app.context_processor
def inject_mam_session_alert():
    if not current_user.is_authenticated:
        return {}
    try:
        return {'mam_session_alert': mam_session.session_alert()}
    except Exception as e:
        logger.error(f"Could not read the MAM session state: {e}")
        return {}

#----------------------------------------------------------------------------#
# CSRF Protection
#----------------------------------------------------------------------------#
@app.before_request
def csrf_protect():
    """CSRF check for everything except API key requests"""
    if not app.config.get('WTF_CSRF_ENABLED', True) or request.method in ('GET', 'HEAD', 'OPTIONS', 'TRACE'):
        return None
    from api import get_request_api_key
    if request.path.startswith('/api/') and get_request_api_key():
        return None
    csrf.protect()

@app.errorhandler(CSRFError)
def handle_csrf_error(e):
    logger.warning(f"CSRF check failed for {request.method} {request.path}: {e.description}")
    if request.path.startswith('/api/') or request.accept_mimetypes.best == 'application/json':
        return jsonify({'success': False, 'error': f'CSRF check failed: {e.description} Reload the page and try again.',
                        'code': 'CSRF_FAILED', 'timestamp': datetime.now().isoformat()}), 400
    return render_template("error.html", error_code=400, error_message=f"{e.description} Reload the page and try again."), 400

#----------------------------------------------------------------------------#
# Force a password change while the default password is in use
#----------------------------------------------------------------------------#
PASSWORD_CHANGE_ALLOWED_ENDPOINTS = {'change_password', 'logout', 'static', 'service_worker'}

@app.before_request
def enforce_default_password_change():
    if not current_user.is_authenticated:
        return None
    # Only check once per session as the hash check is slow
    if 'must_change_password' not in session:
        session['must_change_password'] = current_user.check_password(DEFAULT_PASSWORD)
    if session['must_change_password'] and request.endpoint not in PASSWORD_CHANGE_ALLOWED_ENDPOINTS:
        if request.path.startswith('/api/'):
            return jsonify({'success': False, 'error': 'Change the default password before using Momamouse.',
                            'code': 'PASSWORD_CHANGE_REQUIRED', 'timestamp': datetime.now().isoformat()}), 403
        flash('Please change your password before continuing.', 'warning')
        return redirect(url_for('change_password'))
    return None

#----------------------------------------------------------------------------#
# jinja2 filters
#----------------------------------------------------------------------------#
# Custom Jinja2 filter to check for IPv4 address pattern
@app.template_filter('is_ipv4')
def is_ipv4(value) -> bool:
    ipv4_pattern = r'^(\d{1,3}\.){3}\d{1,3}$'
    return bool(re.match(ipv4_pattern, str(value)))

# Custom Jinja2 filter to check for ISO Datetime Strings
@app.template_filter('is_datetime')
def is_datetime(value) -> bool:
    datetime_pattern = r'^\d{4}-\d{2}-\d{2}\s\d{2}:\d{2}:\d{2}.\d{6}$'
    return bool(re.match(datetime_pattern, str(value)))

# Custom Jinja2 filter to check for ISO Datetime Strings
@app.template_filter('pretty_datetime')
def pretty_datetime(value) -> str:
    datetime_obj = datetime.strptime(value, '%Y-%m-%d %H:%M:%S.%f')
    return datetime_obj.strftime('%Y-%m-%d %H:%M:%S')

#----------------------------------------------------------------------------#
# Error Handling
#----------------------------------------------------------------------------#
@app.errorhandler(Exception)
def handle_exception(e):
    # Log the full error with traceback
    app.logger.exception(e)
    # If the exception is an HTTPException, use its code and description.
    if isinstance(e, HTTPException):
        error_code = e.code
        error_message = e.description
    else:
        # Otherwise, default to 500 for non-HTTP exceptions. exceptions.
        error_code = 500
        error_message = "An unexpected error occurred"
    # Optionally capture the traceback to display on the error page if in debug mode
    error_details = traceback.format_exc() if app.debug else None
    logger.error(e)
    return render_template("error.html", error_code=error_code, error_details=error_details,
                            error_message=error_message), error_code

#----------------------------------------------------------------------------#
# Initialize API Models & Admin Panel
#----------------------------------------------------------------------------#
# Migrate database schema - add missing columns
def migrate_database():
    """Add any missing columns to existing tables"""
    try:
        import sqlite3
        
        # Migrate users.db
        db_path = f'{CONFIG_DIR}/users.db'
        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        
        # Check if email column exists
        cursor.execute("PRAGMA table_info(user)")
        columns = [column[1] for column in cursor.fetchall()]
        
        if 'email' not in columns:
            logger.info("Adding 'email' column to user table...")
            cursor.execute("ALTER TABLE user ADD COLUMN email VARCHAR(120)")
            conn.commit()
            logger.info("Email column added successfully")
        
        conn.close()
        
        # Migrate settings.db
        settings_db_path = f'{CONFIG_DIR}/settings.db'
        conn = sqlite3.connect(settings_db_path)
        cursor = conn.cursor()
        
        # Check app table for missing columns
        cursor.execute("PRAGMA table_info(app)")
        app_columns = [column[1] for column in cursor.fetchall()]
        
        migrations = [
            ('disable_momamouse_says', 'SMALLINT DEFAULT 0'),
            ('disable_tutorial_messages', 'SMALLINT DEFAULT 0'),
            ('import_monitor_keep_alive', 'SMALLINT DEFAULT 1'),
        ]
        
        for column_name, column_def in migrations:
            if column_name not in app_columns:
                logger.info(f"Adding '{column_name}' column to app table...")
                cursor.execute(f"ALTER TABLE app ADD COLUMN {column_name} {column_def}")
                conn.commit()
                logger.info(f"{column_name} column added successfully")
        
        conn.close()
    except Exception as e:
        logger.error(f"Database migration error: {e}")

# Create API tables using existing database instance
with app.app_context():
    try:
        # Run migrations first
        migrate_database()
        
        # Create all tables
        users.create_all()
    except Exception as e:
        logger.error(f"Error initializing API tables: {e}")

# Initialize Flask-Admin with models
from admin_panel import init_admin
admin = init_admin(app, users, User, APIUsageLog, APIEndpointPermission)

#----------------------------------------------------------------------------#
# Register Blueprints
#----------------------------------------------------------------------------#
app.register_blueprint(index)
app.register_blueprint(pinger)
app.register_blueprint(api, url_prefix='/api')
app.register_blueprint(mam_api)
app.register_blueprint(settings)
from bonus_store import bonus
app.register_blueprint(bonus)
app.register_blueprint(download_clients)
app.register_blueprint(library_api)
app.register_blueprint(get_blueprint())

#----------------------------------------------------------------------------#
# Auto-discover API endpoints (must happen AFTER blueprint registration)
#----------------------------------------------------------------------------#
with app.app_context():
    try:
        result = APIEndpointPermission.discover_and_sync_endpoints(app)
        logger.info(f"API endpoint auto-discovery: {result['added']} new, {result['updated']} updated, {result['total']} total")
    except Exception as discovery_error:
        logger.error(f"Error during API endpoint discovery: {discovery_error}")
        # Fall back to manual initialization if auto-discovery fails
        if APIEndpointPermission.query.count() == 0:
            APIEndpointPermission.initialize_defaults()
            logger.info("Fell back to manual endpoint initialization")

#----------------------------------------------------------------------------#
# Login Routes
#----------------------------------------------------------------------------#
@app.route('/login', methods=['GET', 'POST'])
def login():
    form = LoginForm()
    if form.validate_on_submit():
        user = User.query.filter_by(username=form.username.data).first()
        if user and user.check_password(form.password.data): # Check the hashed password
            if form.remember_me.data:
                user.generate_remember_me_token()
                login_user(user, remember=True, duration=app.config['PERMANENT_SESSION_LIFETIME'])
                session.permanent = True
                flash('Logged in successfully and will be remembered!', 'success')
                session['user_id'] = user.id
                if user.username == 'admin' and user.check_password(DEFAULT_PASSWORD):
                    flash('Please change your password before continuing.', 'warning')
                    # Return JSON for AJAX request
                    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.accept_mimetypes.accept_json:
                        return jsonify({'success': True, 'redirect': url_for('change_password')})
                    return redirect(url_for('change_password'))
                # Check if MAM_ID is set for admin users
                if user.role == 'admin' and not get_mam_id():
                    next_page = request.args.get('next')
                    redirect_url = url_for('setup_mam_id', next=next_page) if next_page else url_for('setup_mam_id')
                    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.accept_mimetypes.accept_json:
                        return jsonify({'success': True, 'redirect': redirect_url})
                    return redirect(redirect_url)
                next_page = request.args.get('next')
                redirect_url = next_page or url_for('index.render_index')
                # Return JSON for AJAX request
                if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.accept_mimetypes.accept_json:
                    return jsonify({'success': True, 'redirect': redirect_url})
                return redirect(redirect_url)
            else:
                login_user(user)
                flash('Logged in successfully!', 'success')
                session['user_id'] = user.id
                if user.username == 'admin' and user.check_password(DEFAULT_PASSWORD):
                    flash('Please change your password before continuing.', 'warning')
                    # Return JSON for AJAX request
                    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.accept_mimetypes.accept_json:
                        return jsonify({'success': True, 'redirect': url_for('change_password')})
                    return redirect(url_for('change_password'))
                # Check if MAM_ID is set for admin users
                if user.role == 'admin' and not get_mam_id():
                    next_page = request.args.get('next')
                    redirect_url = url_for('setup_mam_id', next=next_page) if next_page else url_for('setup_mam_id')
                    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.accept_mimetypes.accept_json:
                        return jsonify({'success': True, 'redirect': redirect_url})
                    return redirect(redirect_url)
                next_page = request.args.get('next')
                redirect_url = next_page or url_for('index.render_index')
                # Return JSON for AJAX request
                if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.accept_mimetypes.accept_json:
                    return jsonify({'success': True, 'redirect': redirect_url})
                return redirect(redirect_url)
        else:
            # Return a JSON response for the JavaScript to handle.
            return jsonify({'success': False, 'message': 'Invalid username or password.'}), 401
    return render_template('login.html', form=form)

@app.route('/setup/mam-id', methods=['GET', 'POST'])
@login_required
def setup_mam_id():
    # If MAM_ID already exists, redirect to index
    if get_mam_id():
        return redirect(url_for('index.render_index'))
    
    form = MamIdSetupForm()
    if form.validate_on_submit():
        try:
            # Save MAM_ID to database
            settings_db = SettingsDB()
            settings_db.update_single_setting('mam_id', form.mam_id.data.strip())
            flash('MAM ID saved successfully! You can now use Momamouse.', 'success')
            
            # Redirect to next page or index
            next_page = request.args.get('next')
            return redirect(next_page or url_for('index.render_index'))
        except Exception as e:
            logger.error(f"Error saving MAM_ID: {e}")
            flash('An error occurred while saving your MAM ID. Please try again.', 'danger')
    
    return render_template('setup_mam_id.html', form=form)

@app.route('/logout')
@login_required
def logout():
    current_user.clear_remember_me_token()  # Clear token on logout
    logout_user()
    return redirect(url_for('login'))

@app.route('/profile')
@login_required
def profile():
    # Key is only stored hashed so this is the only time it can be shown
    new_api_key = session.pop('new_api_key', None)
    return render_template('profile.html', user=current_user, new_api_key=new_api_key)

@app.route('/change_password', methods=['GET', 'POST'])
@login_required
def change_password():
    form = ChangePasswordForm()
    if form.validate_on_submit():
        if form.new_password.data == DEFAULT_PASSWORD:
            flash('Please choose a password other than the default one.', 'danger')
        elif current_user.check_password(form.old_password.data):
            current_user.set_password(form.new_password.data)
            users.session.commit()
            session['must_change_password'] = False
            flash('Password changed successfully!', 'success')
            return redirect(url_for('profile'))
        else:
            flash('Incorrect old password.', 'danger')
    return render_template('change_password.html', form=form)

@app.route('/revoke_remember_me')
@login_required
def revoke_remember_me():
    current_user.clear_remember_me_token()
    flash('Remember Me token revoked. You will be logged out after the current session.', 'success')
    return redirect(url_for('profile'))

@app.route('/regenerate_api_key', methods=['POST'])
@login_required
def regenerate_api_key():
    session['new_api_key'] = current_user.regenerate_api_key()
    users.session.commit()
    flash('API Key regenerated successfully! Copy it now, it will only be shown once.', 'success')
    return redirect(url_for('profile'))

@app.route('/update_mam_id', methods=['POST'])
@login_required
@admin_required
def update_mam_id():
    new_mam_id = normalize_mam_id(request.form.get('mam_id', ''))
    ok, message = validate_mam_id_value(new_mam_id)
    if not ok:
        flash(message, 'danger')
        return redirect(url_for('index.render_index'))

    settings_db = SettingsDB()
    # Only update the specific mam_id setting
    settings_db.update_single_setting('mam_id', new_mam_id)
    flash('MAM ID updated successfully! New requests will use the updated ID immediately.', 'success')
    return redirect(url_for('index.render_index'))

#----------------------------------------------------------------------------#
# PWA Service Worker
#----------------------------------------------------------------------------#
@app.route('/sw.js')
def service_worker():
    """Served from root so the service worker covers the whole app"""
    response = send_file('sw.js', mimetype='application/javascript')
    response.headers['Cache-Control'] = 'no-cache'  # Browsers should always check for an updated worker
    return response

#----------------------------------------------------------------------------#
# Tutorial Route
#----------------------------------------------------------------------------#
@app.route('/tutorial')
@login_required
def tutorial():
    """Render the Dynamic Seedbox IP tutorial/help page."""
    # Provide next run and stats for header context
    try:
        next_run, mam_stats = get_top_banner_info()
    except Exception:
        next_run, mam_stats = datetime.now() + timedelta(minutes=65), PLACEHOLDER_STATS
    return render_template('tutorial.html',
                            page_title="Tutorial",
                            next_run_time=next_run.strftime("%X"),
                            next_run_date=next_run.strftime("%d.%m.%Y")
                            )

#----------------------------------------------------------------------------#
# Launch
#----------------------------------------------------------------------------#
if __name__ == '__main__':
    # Configure CherryPy
    cherrypy.tree.graft(app.wsgi_app, "/")
    cherrypy.config.update({
        "server.socket_host": "0.0.0.0",
        "server.socket_port": int(os.getenv('WEB_UI_PORT', 5000)),
        "log.screen": True,
    })
    # Start Login DB
    with app.app_context(): # Added application context here
        users.create_all()
        #check if the admin user exists, if not create
        admin_user = User.query.filter_by(username='admin').first()
        if not admin_user:
            admin = User(username='admin', role='admin')
            admin.set_password(DEFAULT_PASSWORD) # set default password
            admin.generate_api_key() # generate api key for admin
            users.session.add(admin)
            users.session.commit()

    # Start transfer monitor if keep-alive is enabled
    try:
        settings_db = SettingsDB()
        app_settings = settings_db.get_settings("app")
        
        if app_settings.get('import_enabled') and app_settings.get('import_monitor_keep_alive', True):
            import subprocess
            import os
            
            pid_file = "/tmp/transfer_monitor.pid"
            
            # Check if monitor is already running
            if os.path.exists(pid_file):
                try:
                    with open(pid_file, 'r') as f:
                        pid = int(f.read().strip())
                    os.kill(pid, 0)  # Check if process exists
                    logger.info(f"Transfer monitor already running (PID: {pid})")
                except (OSError, ValueError):
                    # Stale PID file, remove it
                    try:
                        os.remove(pid_file)
                    except:
                        pass
            
            # Start monitor if not running
            if not os.path.exists(pid_file):
                script_path = '/app/scripts/transfer_monitor.py'
                try:
                    proc = subprocess.Popen(
                        ['python3', script_path],
                        start_new_session=True
                    )
                    logger.info(f"Started transfer monitor on startup (PID: {proc.pid}, keep-alive mode)")
                except Exception as e:
                    logger.error(f"Failed to start transfer monitor on startup: {e}")
    except Exception as e:
        logger.warning(f"Could not start transfer monitor on startup: {e}")

    # Start CherryPy
    cherrypy.engine.start()
    cherrypy.engine.block()