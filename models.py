#----------------------------------------------------------------------------#
# SQLAlchemy models for users.db
#
# Models are in their own file so other files don't import app.py
#----------------------------------------------------------------------------#
import hashlib
import uuid
from datetime import datetime, timedelta

from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash

from api_models import create_api_models
from settings import SettingsDB

users = SQLAlchemy()

def get_remember_me_days() -> int:
    return SettingsDB().get_settings("app")["remember_me_session_length"]

# User Model (Database)
class User(users.Model, UserMixin):
    id = users.Column(users.Integer, primary_key=True)
    username = users.Column(users.String(20), unique=True, nullable=False)
    email = users.Column(users.String(120), unique=True, nullable=True)  # Email field (optional)
    password = users.Column(users.String(128), nullable=False)  # Store hashed passwords
    role = users.Column(users.String(20), nullable=False, default='user')  # Add role column
    join_date = users.Column(users.DateTime, default=datetime.utcnow)
    last_password_change = users.Column(users.DateTime, default=datetime.utcnow)  # Track last password change
    api_key = users.Column(users.String(128), unique=True, nullable=True)  # Increased size for SHA256 hash
    remember_me_token = users.Column(users.String(128), unique=True, nullable=True) # For remember me functionality
    remember_me_token_expiration = users.Column(users.DateTime, nullable=True) # Token Expiration

    def __repr__(self):
        return f'<User {self.username}>'

    def set_password(self, password):
        self.password = generate_password_hash(password)
        self.last_password_change = datetime.utcnow()  # update last_password_change

    def check_password(self, password):
        return check_password_hash(self.password, password)

    def generate_api_key(self):
        """Generate a new API key and hash it for storage"""
        # Generate a random UUID as the API key
        raw_key = str(uuid.uuid4())
        # Hash it before storing
        self.api_key = hashlib.sha256(raw_key.encode()).hexdigest()
        users.session.commit()
        # Return the unhashed key for display (only time it's available)
        return raw_key

    def regenerate_api_key(self):
        """Regenerate API key and return the new unhashed key"""
        return self.generate_api_key()

    def get_api_key_display(self):
        """Get first 8 characters of hashed API key for display"""
        return self.api_key[:8] if self.api_key else "Not Generated"

    def generate_remember_me_token(self):
        self.remember_me_token = str(uuid.uuid4())
        self.remember_me_token_expiration = datetime.utcnow() + timedelta(days=get_remember_me_days())
        users.session.commit()

    def clear_remember_me_token(self):
        self.remember_me_token = None
        self.remember_me_token_expiration = None
        users.session.commit()

    @property
    def is_remember_me_token_valid(self):
        return self.remember_me_token_expiration and self.remember_me_token_expiration > datetime.utcnow()

APIUsageLog, APIEndpointPermission = create_api_models(users)
