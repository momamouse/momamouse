from flask import Blueprint, request, render_template, redirect, url_for, jsonify, flash, session
from flask_login import login_required
import ast
import os
import json
from json import JSONDecodeError

from auth import admin_required

from base_db import BaseDB
from constants import CONFIG_DIR
from logger import setup_logger

logger = setup_logger(__name__)

# Create Blueprint for Settings
settings = Blueprint('settings', __name__)

SCHEMA_DIR = os.getcwd() + "/db_schemas/"
SETTINGS_DB = f"{CONFIG_DIR}/settings.db"
SETTINGS_DB_SCHEMA = SCHEMA_DIR + "settings_schema.sql"


class SettingsDB(BaseDB):
    DB = SETTINGS_DB
    SCHEMA = SETTINGS_DB_SCHEMA

    def __init__(self):
        super().__init__()
        self.settings_info = self.get_settings_info()
        self.default_settings = self.get_default_settings()

#------------------------------------------------------------------------
# Read Methods
#------------------------------------------------------------------------
    def get_settings(self, table_name):
        con, cur = self.get_db_connection()
        cur.execute(f'''
        SELECT * FROM {table_name};
        ''')
        settings = cur.fetchone()
        con.close()

        if not settings:
            self.populate_empty_db(table_name)
            return self.get_settings(table_name)
        else:
            settings = dict(settings)
            table_info = self.db_info[table_name]
            columns = self.get_columns(table_name)
            for column in columns:
                if settings[column] == "None":
                    settings[column] = None
                elif table_info[column]["type"] == "SMALLINT":
                    settings[column] = bool(settings[column])
                elif table_info[column]["type"] == "TEXT":
                    settings[column] = self._decode_text_setting(settings[column])

            return settings
        
    @staticmethod
    def _decode_text_setting(value):
        """Decodes a stored setting, lists/dicts are stored as JSON"""
        if not isinstance(value, str) or not value.strip().startswith(("[", "{")):
            return value
        try:
            return json.loads(value)
        except JSONDecodeError:
            # Older versions stored Python reprs like "['Ebooks']"
            try:
                return ast.literal_eval(value)
            except (ValueError, SyntaxError):
                return value

    @staticmethod
    def _encode_setting(value):
        """Converts a setting value so sqlite3 can store it"""
        if isinstance(value, (list, dict)):
            return json.dumps(value)
        if isinstance(value, bool):
            return int(value)
        return value

    def get_settings_info(self):
        with open(os.getcwd() + "/settings_info.json", 'r') as f:
            settings_info = json.load(f)
            return settings_info

    def get_default_settings(self):
        default_settings = {}
        for table in self.table_names:
            table_info = self.db_info[table]
            for setting in table_info.keys():
                if table_info[setting]["type"] == "SMALLINT":
                    default_settings[setting] = bool(int(table_info[setting]["default"]))
                elif table_info[setting]["type"] == "INT":
                    default_settings[setting] = int(table_info[setting]["default"])
                elif table_info[setting]["type"] == "TEXT":
                    if table_info[setting]["default"] == "NULL":
                        default_settings[setting] = None
                    else:
                        try:
                            default_settings[setting] = json.loads(table_info[setting]["default"].replace("'", ""))
                        except JSONDecodeError:
                            default_settings[setting] = table_info[setting]["default"]

        return default_settings

#------------------------------------------------------------------------
# Write Methods
#------------------------------------------------------------------------
    def populate_empty_db(self, table_name):
        logger.info(f"Applying default settings for {table_name} as none were detected")
        con, cur = self.get_db_connection()
        cur.execute(f'''
        INSERT INTO {table_name} DEFAULT VALUES;
        ''')
        con.commit()
        con.close()

    def update_settings(self, new_settings: dict):
        if "log_level" in new_settings:
            import logger as momalogger
            momalogger.set_log_level(new_settings["log_level"])
        con, cur = self.get_db_connection()
        try:
            for table in self.db_info:
                # Table & column names come from the schema, values are always parameters
                columns = list(self.db_info[table])
                assignments = ", ".join(f"{column}=?" for column in columns)
                values = [self._encode_setting(new_settings[column]) for column in columns]
                cur.execute(f"UPDATE {table} SET {assignments};", values)
            con.commit()
        finally:
            con.close()

    def update_single_setting(self, setting_name: str, value):
        """Update a single setting by name across the appropriate table.

        Mirrors the quoting/serialization logic used in update_settings.
        """
        # Find which table contains this setting
        table_name = None
        for table, columns in self.db_info.items():
            if setting_name in columns:
                table_name = table
                break

        if not table_name:
            logger.error(f"Attempted to update unknown setting: {setting_name}")
            raise KeyError(f"Unknown setting: {setting_name}")

        con, cur = self.get_db_connection()
        try:
            cur.execute(f"UPDATE {table_name} SET {setting_name}=?;", (self._encode_setting(value),))
            con.commit()
            logger.info(f"Updated setting '{setting_name}' in table '{table_name}'")
        finally:
            con.close()

    # Backward-compatible alias (deprecated)
    def update_setting(self, setting_name: str, value):
        logger.warning("update_setting() is deprecated; use update_single_setting() instead.")
        return self.update_single_setting(setting_name, value)

#------------------------------------------------------------------------
# Misc Methods
#------------------------------------------------------------------------
    def clean_update_settings_request(self, request):
        available_settings = self.settings_info.keys()

        new_settings = {}
        for setting in available_settings:
            if self.settings_info[setting]["type"] == "multiselect":
                options = []
                for option in self.settings_info[setting]["options"]:
                    selected = request.form.get(f"{setting}_{option}", False, type=bool)
                    if selected:
                        options.append(option)
                new_settings |= {setting:options}
            else:
                new_settings |= {setting:request.form.get(setting)}

        data_types = {}
        for table in self.db_info.keys():
            data_types |= {column: info["type"] for column, info in self.db_info[table].items()}

        for setting in new_settings.keys():
            data_type = data_types[setting]
            value = new_settings[setting]
            if data_type == "SMALLINT":
                # A ticked checkbox submits "True"; an unticked one submits nothing
                new_settings[setting] = value is True or str(value).strip().lower() in ("true", "on", "1")
            elif value is None:
                new_settings[setting] = self.default_settings[setting]
            elif data_type == "INT":
                try:
                    new_settings[setting] = int(str(value).strip())
                except ValueError:
                    new_settings[setting] = self.default_settings[setting]
            elif data_type == "TEXT" and isinstance(value, str) and ("{" in value or "[" in value):
                new_settings[setting] = json.loads(value)

        return new_settings

#------------------------------------------------------------------------
# ROUTES
#------------------------------------------------------------------------
@settings.route('/settings', methods=["GET"])
@login_required
@admin_required
def render_settings():
    from constants import get_top_banner_info, get_random_welcome_message, get_mam_id
    sdb = SettingsDB()
    current_settings = {}
    for table_name in sdb.table_names:
        current_settings |= sdb.get_settings(table_name)

    next_run, mam_stats = get_top_banner_info()
    MAM_ID = get_mam_id()

    return render_template('settings.html', page_title="Settings", welcome_message=get_random_welcome_message(),
                        mam_id=MAM_ID.replace('"', '') if MAM_ID else "", next_run_time=next_run.strftime("%X"), next_run_date=next_run.strftime("%d.%m.%Y"),
                        mam_stats=mam_stats, settings_info=sdb.settings_info, current_settings=current_settings)
    
@settings.route('/update-settings', methods=["GET", "POST"])
@login_required
@admin_required
def update_settings():
    if request.method == 'POST':
        sdb = SettingsDB()
        new_settings = sdb.clean_update_settings_request(request)
        # Only save mam_id if it was actually changed, MAM may have rotated it since the page loaded
        if (request.form.get('mam_id') or '') == (request.form.get('mam_id_rendered') or ''):
            new_settings['mam_id'] = sdb.get_settings('app').get('mam_id')
        logger.debug({k: v for k, v in new_settings.items() if k not in ('client_password', 'mam_id', 'telegram_bot_token', 'push_secret')})
        
        # Check if Library Import is being enabled
        if new_settings.get('import_enabled'):
            if not os.path.isdir('/torrents'):
                flash('Library Import requires /torrents directory. Please add the volume bind in docker-compose.yml: '
                      '"/path/to/your/downloads:/torrents:ro" and restart the container.', 'danger')
                return redirect(url_for('settings.render_settings'))
        
        # Check if download client settings have changed and validation is needed
        override_validation = request.form.get('override_validation') == 'true'
        
        if not override_validation and new_settings.get('downloads_enabled'):
            # Get current download_client settings to compare
            current_dc_settings = sdb.get_settings('download_client')
            dc_fields = ['client_type', 'client_host', 'client_port', 'client_username', 
                        'client_password', 'client_path', 'client_connection_timeout']
            
            # Check if any download client settings changed
            settings_changed = any(
                new_settings.get(field) != current_dc_settings.get(field) 
                for field in dc_fields
            )
            
            if settings_changed or new_settings.get('downloads_enabled') != current_dc_settings.get('downloads_enabled'):
                # Validate the new configuration in-process
                try:
                    from download_clients import DownloadClient
                    test_settings = current_dc_settings | {k: v for k, v in new_settings.items() if k in current_dc_settings}
                    result = DownloadClient(test_settings).test_connection()
                    
                    if result.get('success'):
                        flash(f"Download client connection validated successfully! ({result.get('client', 'Client')})", 'success')
                    else:
                        error_msg = result.get('message', 'Unknown error')
                        flash(f"Download client validation failed: {error_msg}. Settings not saved. Click 'Save Anyway' to override.", 'danger')
                        # Store the attempted settings in session for "Save Anyway" functionality
                        session['pending_settings'] = new_settings
                        return redirect(url_for('settings.render_settings'))
                        
                except Exception as e:
                    flash(f"Could not validate download client settings: {str(e)}. Click 'Save Anyway' to override.", 'warning')
                    session['pending_settings'] = new_settings
                    return redirect(url_for('settings.render_settings'))
        
        # Check if we're using pending settings from a failed validation
        if override_validation:
            if 'pending_settings' in session:
                new_settings = session.pop('pending_settings')
                flash('Settings saved without validation (override applied).', 'warning')
        
        sdb.update_settings(new_settings)
        
        if not override_validation:
            flash('Settings updated successfully!', 'success')
        
        return redirect(url_for('settings.render_settings'))
    else:
        return redirect(url_for('settings.render_settings'))
    
def _test_reply(ok: bool, message: str):
    """Returns JSON for the test buttons or flashes a message"""
    if 'application/json' in (request.headers.get('Accept') or ''):
        return jsonify(ok=ok, message=message)
    flash(message, 'success' if ok else 'danger')
    return redirect(url_for('settings.render_settings'))

@settings.route('/settings/test-telegram', methods=["POST"])
@login_required
@admin_required
def test_telegram():
    """Sends a test Telegram message with the values in the form"""
    from notifications import send_telegram
    sent, error = send_telegram("🐭 Momamouse test notification: alerts are working.",
                                bot_token=request.form.get('telegram_bot_token') or '',
                                chat_id=request.form.get('telegram_chat_id') or '')
    if sent:
        return _test_reply(True, 'Test message sent to Telegram. Remember to save your settings.')
    return _test_reply(False, f'Telegram test failed: {error}')

@settings.route('/settings/test-push', methods=["POST"])
@login_required
@admin_required
def test_http_push():
    """Sends a test ping to the push URL with the values in the form"""
    import http_push
    saved = SettingsDB().get_settings('app')
    push_settings = {
        'push_url': request.form.get('push_url') or saved.get('push_url') or '',
        'push_secret': request.form.get('push_secret') or saved.get('push_secret') or '',
    }
    ok, message = http_push.send_ping(push_settings)
    if ok:
        return _test_reply(True, 'The library app received the test event. Remember to save your settings.')
    return _test_reply(False, f'Test event failed: {message}')

# Kept when applying default settings
SETTINGS_KEPT_ON_RESET = ('mam_id', 'client_type', 'client_host', 'client_port', 'client_username', 'client_password', 'client_path',
                          'telegram_bot_token', 'telegram_chat_id', 'push_url', 'push_secret')

@settings.route('/apply-default-settings', methods=["POST"])
@login_required
@admin_required
def apply_default_settings():
    sdb = SettingsDB()
    current_settings = {}
    for table_name in sdb.table_names:
        current_settings |= sdb.get_settings(table_name)
    new_settings = dict(sdb.default_settings)
    for setting in SETTINGS_KEPT_ON_RESET:
        new_settings[setting] = current_settings[setting]
    sdb.update_settings(new_settings)
    flash('Default settings applied. Your MAM ID and download client connection details were kept.', 'success')
    return redirect(url_for('settings.render_settings'))

@settings.route('/settings/dateformat', methods=["GET", "POST"])
@login_required
def get_date_format():
    sdb = SettingsDB()
    date_format = sdb.get_settings("app")["date_format"]
    return jsonify(date_format=date_format)

#------------------------------------------------------------------------
# TESTING
#------------------------------------------------------------------------

def main():
    from pprint import pprint
    settings = SettingsDB()
    pprint(settings.default_settings)

if __name__ == "__main__":
    main()
