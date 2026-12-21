from datetime import datetime

def create_api_models(db):
    """Factory function to create API models using the existing SQLAlchemy instance"""
    
    class APIUsageLog(db.Model):
        """Log all API requests for admin monitoring"""
        __tablename__ = 'api_usage_logs'
        
        id = db.Column(db.Integer, primary_key=True)
        timestamp = db.Column(db.DateTime, default=datetime.utcnow, index=True)
        user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
        username = db.Column(db.String(20), nullable=False, index=True)
        endpoint = db.Column(db.String(200), nullable=False, index=True)
        method = db.Column(db.String(10), nullable=False)
        status_code = db.Column(db.Integer, nullable=False)
        ip_address = db.Column(db.String(45), nullable=True)
        user_agent = db.Column(db.String(200), nullable=True)
        response_time_ms = db.Column(db.Float, nullable=True)
        
        def __repr__(self):
            return f'<APILog {self.username} {self.method} {self.endpoint} [{self.status_code}]>'


    class APIEndpointPermission(db.Model):
        """Define access permissions for each API endpoint"""
        __tablename__ = 'api_endpoint_permissions'
        
        id = db.Column(db.Integer, primary_key=True)
        endpoint = db.Column(db.String(200), unique=True, nullable=False, index=True)
        required_role = db.Column(db.String(20), nullable=True)  # None = public, 'user' = authenticated, 'admin' = admin only
        description = db.Column(db.String(500), nullable=True)
        method = db.Column(db.String(10), default='GET')  # GET, POST, PUT, DELETE, etc.
        is_active = db.Column(db.Boolean, default=True)  # Can disable endpoints
        created_at = db.Column(db.DateTime, default=datetime.utcnow)
        updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
        
        def __repr__(self):
            return f'<APIEndpointPermission {self.endpoint} [{self.required_role or "public"}]>'
        
        @staticmethod
        def get_permission(endpoint):
            """Get the required role for an endpoint"""
            try:
                perm = db.session.query(APIEndpointPermission).filter_by(endpoint=endpoint, is_active=True).first()
                return perm.required_role if perm else 'user'  # Default to 'user' if not configured
            except:
                return 'user'  # Default to 'user' if query fails
        
        @staticmethod
        def is_endpoint_active(endpoint):
            """Check if an endpoint is active"""
            try:
                perm = db.session.query(APIEndpointPermission).filter_by(endpoint=endpoint).first()
                return perm.is_active if perm else True  # Default to active if not configured
            except:
                return True  # Default to active if query fails
        
        @staticmethod
        def discover_and_sync_endpoints(flask_app):
            """Auto-discover API endpoints with @require_api_key decorators and sync with database"""
            from logger import setup_logger
            logger = setup_logger('api_discovery')
            
            discovered_endpoints = []
            
            logger.info(f"Starting API endpoint discovery, scanning {len(list(flask_app.url_map.iter_rules()))} total routes")
            
            # Scan all registered routes in the Flask app
            for rule in flask_app.url_map.iter_rules():
                logger.debug(f"Checking route: {rule.rule} (endpoint: {rule.endpoint})")
                # Only process routes under /api prefix
                if not rule.rule.startswith('/api/'):
                    continue
                
                # Skip static and other non-API routes
                if rule.endpoint in ['static', 'api.static']:
                    continue
                
                # Get the endpoint function
                view_func = flask_app.view_functions.get(rule.endpoint)
                if not view_func:
                    continue
                
                # Since we can't reliably detect decorators at runtime,
                # we'll include ALL /api/* endpoints and let admins configure them
                # This is safer than missing endpoints
                is_protected = True
                
                # Extract endpoint path (remove /api prefix for storage)
                endpoint_path = rule.rule.replace('/api', '')
                
                # Get allowed methods
                methods = [m for m in rule.methods if m not in ['HEAD', 'OPTIONS']]
                
                # Extract docstring as description
                description = None
                if hasattr(view_func, '__doc__') and view_func.__doc__:
                    description = view_func.__doc__.strip()
                
                # Default to user role - admins can change this
                default_role = 'user'
                
                # Add endpoint for each HTTP method
                for method in methods:
                    discovered_endpoints.append({
                        'endpoint': endpoint_path,
                        'method': method,
                        'description': description,
                        'required_role': default_role
                    })
            
            # Sync with database
            added_count = 0
            updated_count = 0
            
            for endpoint_data in discovered_endpoints:
                existing = db.session.query(APIEndpointPermission).filter_by(
                    endpoint=endpoint_data['endpoint'],
                    method=endpoint_data['method']
                ).first()
                
                if existing:
                    # Update description if it changed (but preserve is_active and required_role)
                    if endpoint_data['description'] and existing.description != endpoint_data['description']:
                        existing.description = endpoint_data['description']
                        existing.updated_at = datetime.utcnow()
                        updated_count += 1
                else:
                    # Add new endpoint
                    perm = APIEndpointPermission(**endpoint_data)
                    db.session.add(perm)
                    added_count += 1
                    logger.info(f"Discovered new API endpoint: {endpoint_data['method']} {endpoint_data['endpoint']}")
            
            db.session.commit()
            
            logger.info(f"API endpoint discovery complete: {len(discovered_endpoints)} total, {added_count} added, {updated_count} updated")
            return {
                'total': len(discovered_endpoints),
                'added': added_count,
                'updated': updated_count,
                'endpoints': discovered_endpoints
            }
        
        @staticmethod
        def initialize_defaults():
            """Initialize default endpoint permissions (deprecated - use discover_and_sync_endpoints)"""
            default_permissions = [
                # Public endpoints (no auth required)
                {'endpoint': '/health', 'required_role': None, 'description': 'Health check endpoint', 'method': 'GET'},
                {'endpoint': '/docs', 'required_role': None, 'description': 'API documentation', 'method': 'GET'},
                {'endpoint': '/manifest.json', 'required_role': None, 'description': 'PWA manifest', 'method': 'GET'},
                {'endpoint': '/sw.js', 'required_role': None, 'description': 'Service worker', 'method': 'GET'},
                
                # User endpoints (any authenticated user)
                {'endpoint': '/me', 'required_role': 'user', 'description': 'Get current user info', 'method': 'GET'},
                {'endpoint': '/account', 'required_role': 'user', 'description': 'Get MAM account statistics', 'method': 'GET'},
                {'endpoint': '/next-scheduled-run', 'required_role': 'user', 'description': 'Get next scheduled ping time', 'method': 'GET'},
                {'endpoint': '/history', 'required_role': 'user', 'description': 'Get connection history', 'method': 'GET'},
                {'endpoint': '/history/<limit>', 'required_role': 'user', 'description': 'Get connection history with limit', 'method': 'GET'},
                {'endpoint': '/export-as-csv', 'required_role': 'user', 'description': 'Export connection data as CSV', 'method': 'GET'},
                {'endpoint': '/export-as-csv/<start>/<end>', 'required_role': 'user', 'description': 'Export date range as CSV', 'method': 'GET'},
                
                # Admin-only endpoints
                {'endpoint': '/status', 'required_role': 'admin', 'description': 'Get system status and uptime', 'method': 'GET'},
                {'endpoint': '/refresh-stats', 'required_role': 'admin', 'description': 'Force refresh MAM statistics', 'method': 'POST'},
                {'endpoint': '/ping-now', 'required_role': 'admin', 'description': 'Trigger immediate MAM ping', 'method': 'POST'},
                {'endpoint': '/scheduler/status', 'required_role': 'admin', 'description': 'Get scheduler status', 'method': 'GET'},
                {'endpoint': '/api-usage', 'required_role': 'admin', 'description': 'Get API usage logs and statistics', 'method': 'GET'},
            ]
            
            for perm_data in default_permissions:
                existing = db.session.query(APIEndpointPermission).filter_by(endpoint=perm_data['endpoint']).first()
                if not existing:
                    perm = APIEndpointPermission(**perm_data)
                    db.session.add(perm)
            
            db.session.commit()
    
    return APIUsageLog, APIEndpointPermission
