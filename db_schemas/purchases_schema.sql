CREATE TABLE IF NOT EXISTS purchases(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT,
    item TEXT,
    amount TEXT,
    trigger_type TEXT,
    status TEXT,
    message TEXT,
    points_before REAL,
    points_after REAL,
    points_spent REAL
);
