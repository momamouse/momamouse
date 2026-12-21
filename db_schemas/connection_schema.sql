CREATE TABLE IF NOT EXISTS connection_history(
    id INTEGER PRIMARY KEY AUTOINCREMENT, 
    timestamp TEXT,
    external_ip TEXT,
    connection SMALLINT, 
    success SMALLINT,
    msg TEXT,
    trigger_type TEXT,
    asn INTEGER,
    as_org TEXT
);