CREATE TABLE IF NOT EXISTS app(
    mam_id TEXT DEFAULT NULL,
    ping_mam_enabled SMALLINT DEFAULT 1,
    search_bar_formats TEXT DEFAULT '["Ebooks"]',
    auto_purchase_vip SMALLINT DEFAULT 0,
    auto_purchase_upload SMALLINT DEFAULT 0,
    upload_purchase_interval_hours INT DEFAULT 6,
    minimum_bonus INT DEFAULT 5000,
    daily_spend_cap INT DEFAULT 100000,
    restrict_languages SMALLINT DEFAULT 0,
    desired_languages TEXT DEFAULT '["ENG"]',
    log_level TEXT DEFAULT 'info',
    remember_me_session_length INT DEFAULT 14,
    date_format TEXT DEFAULT 'DD.MM.YYYY',
    disable_animations SMALLINT DEFAULT 0,
    disable_momamouse_says SMALLINT DEFAULT 0,
    disable_tutorial_messages SMALLINT DEFAULT 0,
    import_enabled SMALLINT DEFAULT 0,
    import_path TEXT DEFAULT '/data/import',
    import_monitor_keep_alive SMALLINT DEFAULT 1,
    import_delivery TEXT DEFAULT 'folder',
    import_manifest_suffix TEXT DEFAULT '.momamouse.json',
    push_events_url TEXT DEFAULT NULL,
    push_deliver_url TEXT DEFAULT NULL,
    push_secret TEXT DEFAULT NULL,
    telegram_bot_token TEXT DEFAULT NULL,
    telegram_chat_id TEXT DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS mam(
    stats_update_interval INT DEFAULT 3600,
    result_cache_interval INT DEFAULT 3600,
    time_between_failed_logins INT DEFAULT 300,
    max_session_age INT DEFAULT 3600
);

CREATE TABLE IF NOT EXISTS download_client(
    downloads_enabled SMALLINT DEFAULT 0,
    client_type TEXT DEFAULT 'qBittorrent',
    client_host TEXT DEFAULT '127.0.0.1',
    client_port INT DEFAULT 8080,
    client_username TEXT DEFAULT 'admin',
    client_password TEXT DEFAULT 'admin123',
    client_path TEXT DEFAULT '/transmission/rpc',
    client_category TEXT DEFAULT 'books',
    client_tags TEXT DEFAULT 'myanonamouse',
    save_path TEXT DEFAULT NULL,
    client_connection_timeout INT DEFAULT 10
);