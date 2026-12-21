-- Pending Transfers Table
-- Tracks torrents waiting to be imported after download completion.
-- Rows stay after the copy (transfer_status 'transferred') so /api/torrents/<hash> can report it.

CREATE TABLE IF NOT EXISTS pending_transfers (
    torrent_hash TEXT PRIMARY KEY,
    title TEXT,
    author TEXT,
    format TEXT,
    added_at REAL NOT NULL,
    last_checked REAL,
    retry_count INTEGER DEFAULT 0,
    error_message TEXT,
    client_ref TEXT,
    requested_by TEXT,
    mam_torrent_id TEXT,
    transfer_status TEXT DEFAULT 'pending',
    transferred_at REAL,
    transferred_files TEXT
);
