from flask_admin import Admin, AdminIndexView, expose
from flask_admin.contrib.sqla import ModelView
from flask_login import current_user
from flask import redirect, url_for, request, flash
from markupsafe import Markup
from datetime import datetime, timedelta
from sqlalchemy import func, desc
from flask_wtf import FlaskForm
from wtforms import SelectField, TextAreaField, BooleanField, PasswordField
from wtforms.validators import DataRequired, Optional, Length, ValidationError
import hashlib
import uuid

from logger import setup_logger
logger = setup_logger(__name__)

class SecureModelView(ModelView):
    """Base model view that requires admin access"""
    
    # CSRF token for the admin forms
    form_base_class = FlaskForm

    # Use custom base template with favicon
    list_template = 'admin/custom_list.html'
    edit_template = 'admin/custom_edit.html'
    create_template = 'admin/custom_create.html'
    details_template = 'admin/custom_details.html'
    
    def is_accessible(self):
        return current_user.is_authenticated and current_user.role == 'admin'
    
    def inaccessible_callback(self, name, **kwargs):
        flash('You must be an admin to access this page.', 'danger')
        return redirect(url_for('login', next=request.url))


class UserAdminView(SecureModelView):
    """Admin view for User management"""
    column_list = ['username', 'email', 'role', 'join_date', 'last_password_change', 'api_key_preview']
    column_searchable_list = ['username', 'email']
    column_filters = ['role', 'join_date']
    column_sortable_list = ['username', 'email', 'role', 'join_date']
    form_excluded_columns = ['password', 'api_key', 'remember_me_token', 'remember_me_token_expiration',
                             'join_date', 'last_password_change']
    form_overrides = {'role': SelectField}
    form_args = {'role': {'choices': [('user', 'User'), ('admin', 'Admin')], 'default': 'user'}}
    # Admins create users now so they need a password field
    form_extra_fields = {
        'new_password': PasswordField('Password', validators=[Optional(), Length(min=8)],
                                      description='Required for new users. Leave blank to keep the current password.')
    }

    def on_model_change(self, form, model, is_created):
        if form.new_password.data:
            model.set_password(form.new_password.data)
        elif is_created:
            raise ValidationError('A password is required for new users.')
        if is_created and not model.api_key:
            # Users can generate a key they can see & copy from their Profile page
            model.api_key = hashlib.sha256(str(uuid.uuid4()).encode()).hexdigest()
    
    column_labels = {
        'username': 'Username',
        'email': 'Email',
        'role': 'Role',
        'join_date': 'Join Date',
        'last_password_change': 'Last Password Change',
        'api_key_preview': 'API Key'
    }
    
    # Show API key preview in list
    def _api_key_formatter(view, context, model, name):
        if model.api_key:
            from hashlib import sha256
            # Get first 8 chars of the hash for display
            return f"{model.api_key[:8]}..."
        return "Not Generated"
    
    column_formatters = {
        'api_key_preview': _api_key_formatter
    }
    
    # Add custom column for API key preview
    column_extra_row_actions = None


class APIUsageView(SecureModelView):
    """Admin view for API usage logs"""
    can_create = False
    can_edit = False
    can_delete = True
    can_export = True
    
    column_list = ['timestamp', 'username', 'endpoint', 'method', 'status_code', 'response_time_ms', 'ip_address']
    column_searchable_list = ['username', 'endpoint', 'ip_address']
    column_filters = ['username', 'endpoint', 'method', 'status_code', 'timestamp']
    column_sortable_list = ['timestamp', 'username', 'endpoint', 'status_code', 'response_time_ms']
    column_default_sort = ('timestamp', True)
    
    column_labels = {
        'timestamp': 'Time',
        'username': 'User',
        'endpoint': 'Endpoint',
        'method': 'Method',
        'status_code': 'Status',
        'response_time_ms': 'Response Time (ms)',
        'ip_address': 'IP Address',
        'user_agent': 'User Agent'
    }
    
    # Format response time to 2 decimal places
    def _response_time_formatter(view, context, model, name):
        if model.response_time_ms:
            return f"{model.response_time_ms:.2f}ms"
        return "N/A"
    
    # Color code status codes
    def _status_code_formatter(view, context, model, name):
        status = model.status_code
        if status < 300:
            color = 'green'
        elif status < 400:
            color = 'blue'
        elif status < 500:
            color = 'orange'
        else:
            color = 'red'
        return f'<span style="color: {color}; font-weight: bold;">{status}</span>'
    
    column_formatters = {
        'response_time_ms': _response_time_formatter,
        'status_code': _status_code_formatter
    }
    
    # Allow HTML in status code column
    column_formatters_detail = column_formatters
    
    page_size = 50


class APIEndpointPermissionView(SecureModelView):
    """Admin view for API endpoint permissions"""
    can_delete = False  # Prevent accidental deletion of endpoints
    can_create = True
    can_edit = True
    can_export = True
    
    column_list = ['endpoint', 'method', 'required_role', 'is_active', 'description', 'updated_at']
    column_searchable_list = ['endpoint', 'description']
    column_filters = ['required_role', 'method', 'is_active']
    column_sortable_list = ['endpoint', 'required_role', 'method', 'is_active', 'updated_at']
    column_default_sort = 'endpoint'
    
    column_labels = {
        'endpoint': 'Endpoint',
        'required_role': 'Required Role',
        'description': 'Description',
        'method': 'HTTP Method',
        'is_active': 'Active',
        'created_at': 'Created',
        'updated_at': 'Last Updated'
    }
    
    # Form configuration
    form_columns = ['endpoint', 'method', 'required_role', 'description', 'is_active']
    
    # Custom form fields
    form_overrides = {
        'required_role': SelectField,
        'description': TextAreaField,
        'method': SelectField,
        'is_active': BooleanField
    }
    
    form_args = {
        'required_role': {
            'choices': [
                ('', 'Public (No Authentication)'),
                ('user', 'User (Authenticated Users)'),
                ('admin', 'Admin (Administrators Only)')
            ],
            'coerce': lambda x: x if x else None,
            'description': 'Select the minimum role required to access this endpoint'
        },
        'method': {
            'choices': [
                ('GET', 'GET'),
                ('POST', 'POST'),
                ('PUT', 'PUT'),
                ('DELETE', 'DELETE'),
                ('PATCH', 'PATCH')
            ],
            'default': 'GET',
            'description': 'HTTP method for this endpoint'
        },
        'endpoint': {
            'validators': [DataRequired()],
            'description': 'API endpoint path (e.g., /status, /history/<limit>)'
        },
        'description': {
            'description': 'Description of what this endpoint does'
        },
        'is_active': {
            'default': True,
            'description': 'Uncheck to disable this endpoint temporarily'
        }
    }
    
    # Format role display
    def _role_formatter(view, context, model, name):
        role = model.required_role
        if role is None:
            return Markup('<span style="color: lightgreen;">🌐 Public</span>')
        elif role == 'user':
            return Markup('<span style="color: aliceblue;">👤 User</span>')
        elif role == 'admin':
            return Markup('<span style="color: lightcoral;">👑 Admin</span>')
        return role
    
    # Format active status
    def _active_formatter(view, context, model, name):
        if model.is_active:
            return Markup('<span style="color: lightgreen;">✓ Active</span>')
        return Markup('<span style="color: lightcoral;">✗ Disabled</span>')
    
    column_formatters = {
        'required_role': _role_formatter,
        'is_active': _active_formatter
    }
    
    # Help text for the view
    column_descriptions = {
        'endpoint': 'The API endpoint path',
        'required_role': 'Minimum role required to access this endpoint',
        'is_active': 'Whether this endpoint is currently accessible',
        'method': 'HTTP method (GET, POST, etc.)'
    }
    
    def after_model_change(self, form, model, is_created):
        """Log permission changes"""
        action = "created" if is_created else "updated"
        logger.info(f"Admin {current_user.username} {action} API permission: {model.endpoint} -> {model.required_role or 'public'}")
        flash(f'Endpoint permission {action} successfully!', 'success')


class DashboardView(AdminIndexView):
    """Custom admin dashboard with API statistics"""
    
    def __init__(self, APIUsageLog=None, db=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.APIUsageLog = APIUsageLog
        self.db = db
    
    @expose('/')
    def index(self):
        if not current_user.is_authenticated or current_user.role != 'admin':
            return redirect(url_for('login'))
        
        # Get API usage stats
        stats = self.get_api_stats()
        
        return self.render('admin/dashboard.html', stats=stats)
    
    def get_api_stats(self):
        """Calculate API usage statistics"""
        APIUsageLog = self.APIUsageLog
        db = self.db
        
        now = datetime.now()
        last_24h = now - timedelta(hours=24)
        last_7d = now - timedelta(days=7)
        last_30d = now - timedelta(days=30)
        
        # Total requests
        total_requests = APIUsageLog.query.count()
        requests_24h = APIUsageLog.query.filter(APIUsageLog.timestamp >= last_24h).count()
        requests_7d = APIUsageLog.query.filter(APIUsageLog.timestamp >= last_7d).count()
        requests_30d = APIUsageLog.query.filter(APIUsageLog.timestamp >= last_30d).count()
        
        # Top users (last 30 days)
        top_users = db.session.query(
            APIUsageLog.username,
            func.count(APIUsageLog.id).label('count')
        ).filter(
            APIUsageLog.timestamp >= last_30d
        ).group_by(
            APIUsageLog.username
        ).order_by(desc('count')).limit(10).all()
        
        # Top endpoints (last 30 days)
        top_endpoints = db.session.query(
            APIUsageLog.endpoint,
            func.count(APIUsageLog.id).label('count')
        ).filter(
            APIUsageLog.timestamp >= last_30d
        ).group_by(
            APIUsageLog.endpoint
        ).order_by(desc('count')).limit(10).all()
        
        # Error statistics
        total_errors = APIUsageLog.query.filter(
            APIUsageLog.status_code >= 400
        ).count()
        
        errors_24h = APIUsageLog.query.filter(
            APIUsageLog.timestamp >= last_24h,
            APIUsageLog.status_code >= 400
        ).count()
        
        # Average response time (last 7 days)
        avg_response_time = db.session.query(
            func.avg(APIUsageLog.response_time_ms)
        ).filter(
            APIUsageLog.timestamp >= last_7d,
            APIUsageLog.response_time_ms.isnot(None)
        ).scalar()
        
        # Recent activity (last 10 requests)
        recent_activity = APIUsageLog.query.order_by(
            desc(APIUsageLog.timestamp)
        ).limit(10).all()
        
        return {
            'total_requests': total_requests,
            'requests_24h': requests_24h,
            'requests_7d': requests_7d,
            'requests_30d': requests_30d,
            'top_users': top_users,
            'top_endpoints': top_endpoints,
            'total_errors': total_errors,
            'errors_24h': errors_24h,
            'error_rate': (total_errors / total_requests * 100) if total_requests > 0 else 0,
            'error_rate_24h': (errors_24h / requests_24h * 100) if requests_24h > 0 else 0,
            'avg_response_time': round(avg_response_time, 2) if avg_response_time else 0,
            'recent_activity': recent_activity
        }


def init_admin(app, db, User, APIUsageLog, APIEndpointPermission):
    """Initialize Flask-Admin with models passed as parameters to avoid circular imports"""
    admin = Admin(
        app,
        name='Momamouse Admin',
        index_view=DashboardView(APIUsageLog=APIUsageLog, db=db, name='Dashboard', url='/admin')
    )
    
    # Add model views
    admin.add_view(UserAdminView(User, db.session, name='Users', category='User Management'))
    admin.add_view(APIUsageView(APIUsageLog, db.session, name='API Usage Logs', category='API Management'))
    admin.add_view(APIEndpointPermissionView(APIEndpointPermission, db.session, name='Endpoint Permissions', category='API Management'))
    
    logger.info("Flask-Admin initialized successfully")
    
    return admin
