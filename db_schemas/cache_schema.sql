CREATE TABLE IF NOT EXISTS accountStats(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    retrievedAt REAL,
    stats TEXT
);

CREATE TABLE IF NOT EXISTS thumbnailCache(
    imageID TEXT PRIMARY KEY, 
    url TEXT,
    imageFormat TEXT,
    filename TEXT, 
    cachedLocation TEXT,
    downloadedAt REAL
);

CREATE TABLE IF NOT EXISTS sessionCookies(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    createdAt REAL,
    seleniumCookies TEXT,
    headers TEXT
);

CREATE TABLE IF NOT EXISTS failedAuthAttempts(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    attemptedAt REAL,
    errorEncountered TEXT
);

CREATE TABLE IF NOT EXISTS queryCache(
    cache_key TEXT PRIMARY KEY,
    query TEXT NOT NULL,
    mainCats TEXT NOT NULL,
    data TEXT,
    requestAt REAL
);