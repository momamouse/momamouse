CREATE TABLE IF NOT EXISTS local_downloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    torrent_hash TEXT,
    title TEXT,
    author TEXT,
    format TEXT,
    size_bytes INTEGER,
    downloaded_at REAL NOT NULL,
    sent_to_client TEXT,
    category TEXT,
    tags TEXT,
    mam_torrent_id TEXT,
    import_requested INTEGER DEFAULT 0,
    client_ref TEXT,
    requested_by TEXT,
    UNIQUE(torrent_hash, downloaded_at)
);
