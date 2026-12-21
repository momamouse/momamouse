import time
import json
import os

from base_db import BaseDB
from constants import (CACHE_DB, CACHE_SCHEMA, CACHE_DIR, THUMBNAIL_CACHE_DIR, MAX_SESSION_AGE,
                        TIME_BETWEEN_FAILED_LOGINS, STATS_UPDATE_INTERVAL, RESULT_CACHE_INTERVAL)

from logger import setup_logger
logger = setup_logger(__name__)

def normalize_account_stats(stats):
    """MAM now puts unsat, sSat etc under snatch_summary so move them back up a level"""
    if isinstance(stats, dict) and isinstance(stats.get('snatch_summary'), dict):
        for key, value in stats['snatch_summary'].items():
            stats.setdefault(key, value)
    return stats

class CacheDB(BaseDB):
    DB = CACHE_DB
    SCHEMA = CACHE_SCHEMA

    def __init__(self):
        self.make_sure_required_dirs_exist()
        super().__init__()

#------------------------------------------------------------------------
# Init Methods
#------------------------------------------------------------------------
    def make_sure_required_dirs_exist(self):
        if not os.path.exists(CACHE_DIR):
            os.makedirs(CACHE_DIR, exist_ok=True)
        if not os.path.exists(THUMBNAIL_CACHE_DIR):
            os.makedirs(THUMBNAIL_CACHE_DIR, exist_ok=True)

#------------------------------------------------------------------------
# Retrieval Methods
#------------------------------------------------------------------------
    def get_account_stats(self):
        con, cur = self.get_db_connection()
        cur.execute('''
        SELECT * FROM accountStats
        ORDER BY retrievedAt DESC
        LIMIT 1;
        ''')
        result = cur.fetchone()
        con.close()

        if result:
            stats_last_received = result['retrievedAt']
            stats = normalize_account_stats(json.loads(result['stats']))

            # Only return user details if they were fetched longer ago than the set interval (default 1 Hour)
            elapsed = time.time() - stats_last_received
            if elapsed > STATS_UPDATE_INTERVAL:
                return False
            else:
                return stats
        else:
            return False

    def get_account_stats_age(self) -> float | None:
        """Seconds since account stats were last fetched, None if never"""
        con, cur = self.get_db_connection()
        cur.execute('SELECT MAX(retrievedAt) AS retrievedAt FROM accountStats')
        result = cur.fetchone()
        con.close()
        if result and result['retrievedAt']:
            return time.time() - result['retrievedAt']
        return None

    def search_thumbnail_cache(self, image_id):
        con, cur = self.get_db_connection()
        cur.execute(f'''
        SELECT * FROM thumbnailCache
        WHERE imageID="{image_id}"
        ''')
        result = cur.fetchone()
        con.close()

        if result:
            return True, result
        else:
            return False

    def get_cached_session(self):
        con, cur = self.get_db_connection()
        cur.execute('''
        SELECT * FROM sessionCookies
        ORDER BY createdAt DESC
        LIMIT 1;
        ''')
        result = cur.fetchone()
        con.close()

        if result:
            elapsed = time.time() - result['createdAt']
            if elapsed > MAX_SESSION_AGE:
                logger.info("Age of cached session cookies longer than MAX_SESSION_LENGTH, triggering creation of new session...")
                return False, False
            else:
                selenium_cookies = json.loads(result['seleniumCookies'])
                headers = json.loads(result['headers'])
                return selenium_cookies, headers
        else:
            logger.info("No cached session cookies found, triggering the creation of a new session...")
            return False, False

    def search_query_cache(self, query: str, main_cats: list):
        con, cur = self.get_db_connection()
        main_cats_json = json.dumps(main_cats)
        cache_key = f"{query}:{main_cats_json}"
        cur.execute('''
        SELECT * FROM queryCache
        WHERE cache_key=?
        ''', (cache_key,))
        result = cur.fetchone()
        con.close()

        if result:
            elapsed = time.time() - result['requestAt']
            if elapsed < RESULT_CACHE_INTERVAL:
                return True
            else:
                # Cache expired, clean it up
                self._delete_expired_query(cache_key)
                return False
        else:
            return False
        
    def fetch_query_from_cache(self, query: str, main_cats: list):
        con, cur = self.get_db_connection()
        main_cats_json = json.dumps(main_cats)
        cache_key = f"{query}:{main_cats_json}"
        cur.execute('''
        SELECT * FROM queryCache
        WHERE cache_key=?
        ''', (cache_key,))
        result = cur.fetchone()
        con.close()

        if not result:
            logger.warning(f"Cache miss for query '{query}' despite search_query_cache returning True")
            return None

        cached_query = dict(result)
        cached_query['data'] = json.loads(cached_query['data'])
        cached_query['mainCats'] = json.loads(cached_query['mainCats'])
        cached_query['data']['fromCache'] = True

        return cached_query

    def was_latest_failed_auth_too_soon(self):
        con, cur = self.get_db_connection()
        cur.execute('''
        SELECT * FROM failedAuthAttempts
        ORDER BY attemptedAt DESC
        LIMIT 1;
        ''')
        result = cur.fetchone()
        con.close()

        if result:
            elapsed = time.time() - result['attemptedAt']
            if elapsed > TIME_BETWEEN_FAILED_LOGINS:
                return False
            else:
                return True
        else:
            return False

#------------------------------------------------------------------------
# Writing Methods
#------------------------------------------------------------------------
    def invalidate_account_stats(self):
        """Marks cached stats as old so they get fetched again"""
        con, cur = self.get_db_connection()
        cur.execute('UPDATE accountStats SET retrievedAt = 0')
        con.commit()
        con.close()

    def cache_account_stats(self, stats):
        con, cur = self.get_db_connection()
        account_stats = json.dumps(stats)
        current_time = time.time()

        # Use single row approach - update if exists, insert if not
        cur.execute('''
        INSERT OR REPLACE INTO accountStats (id, retrievedAt, stats)
        VALUES (1, ?, ?)
        ''', (current_time, account_stats))
        con.commit()
        
        # Cleanup: Keep only last 100 entries (fallback if multiple IDs somehow exist)
        cur.execute('''
        DELETE FROM accountStats
        WHERE id NOT IN (
            SELECT id FROM accountStats
            ORDER BY retrievedAt DESC
            LIMIT 100
        )
        ''')
        con.commit()
        con.close()

    def cache_thumbnail(self, image_info: dict):
        con, cur = self.get_db_connection()
        image_info['downloadedAt'] = time.time()
        columns = self.get_columns("thumbnailCache")

        # Get info in image_info into a tuple in the order the DB is expecting
        info = ()
        for column in columns:
            info = info + (image_info[column],)

        cur.execute(f'''
        INSERT OR REPLACE INTO thumbnailCache ({", ".join(columns)})
        VALUES ({("?, " * len(columns))[:-2]})
        ''', info)
        con.commit()
        con.close()

    def cache_session(self, session_data):
        con, cur = self.get_db_connection()
        columns = self.get_columns("sessionCookies")

        data = ()
        for column in columns:
            # If data given is in list or dict format, it needs to be converted to str to be stored
            if type(session_data[column]) == dict or type(session_data[column]) == list:
                session_data[column] = json.dumps(session_data[column])
            data = data + (session_data[column],)

        cur.execute(f'''
        INSERT INTO sessionCookies ({", ".join(columns)})
        VALUES ({("?, " * len(columns))[:-2]})
        ''', data)
        con.commit()
        con.close()

    def cache_query(self, query_data):
        con, cur = self.get_db_connection()
        columns = self.get_columns("queryCache")

        # Create cache_key from query and mainCats
        query = query_data['query']
        main_cats = query_data['mainCats'] if isinstance(query_data['mainCats'], str) else json.dumps(query_data['mainCats'])
        cache_key = f"{query}:{main_cats}"
        query_data['cache_key'] = cache_key

        data = ()
        for column in columns:
            # If data given is in list or dict format, it needs to be converted to str to be stored
            if type(query_data[column]) == dict or type(query_data[column]) == list:
                query_data[column] = json.dumps(query_data[column])
            data = data + (query_data[column],)

        cur.execute(f'''
        INSERT OR REPLACE INTO queryCache ({(", ".join(columns))})
        VALUES ({("?, " * len(columns))[:-2]})
        ''', data)
        con.commit()
        con.close()

    def cache_failed_auth_attempt(self, error):
        con, cur = self.get_db_connection()
        cur.execute('''
        INSERT INTO failedAuthAttempts (attemptedAt, errorEncountered)
        VALUES (?, ?)
        ''', (time.time(), error))
        con.commit()
        con.close()
        
        # Cleanup old failed attempts (keep last 50)
        self._cleanup_failed_auth_attempts()

    def clear_account_stats(self):
        """Clear cached account stats to force a fresh fetch"""
        try:
            con, cur = self.get_db_connection()
            cur.execute('DELETE FROM accountStats')
            con.commit()
            con.close()
            logger.info("Cleared account stats cache")
        except Exception as e:
            logger.error(f"Failed to clear account stats: {e}")

#------------------------------------------------------------------------
# Cleanup Methods
#------------------------------------------------------------------------
    def _delete_expired_query(self, cache_key: str):
        """Delete a specific expired query from cache"""
        try:
            con, cur = self.get_db_connection()
            cur.execute('''
            DELETE FROM queryCache
            WHERE cache_key=?
            ''', (cache_key,))
            con.commit()
            con.close()
            logger.debug(f"Deleted expired cache with key: {cache_key}")
        except Exception as e:
            logger.error(f"Failed to delete expired query: {e}")

    def _cleanup_failed_auth_attempts(self):
        """Keep only last 50 failed auth attempts"""
        try:
            con, cur = self.get_db_connection()
            cur.execute('''
            DELETE FROM failedAuthAttempts
            WHERE id NOT IN (
                SELECT id FROM failedAuthAttempts
                ORDER BY attemptedAt DESC
                LIMIT 50
            )
            ''')
            con.commit()
            con.close()
        except Exception as e:
            logger.error(f"Failed to cleanup failed auth attempts: {e}")

    def cleanup_old_sessions(self):
        """Remove session cookies older than MAX_SESSION_AGE"""
        try:
            con, cur = self.get_db_connection()
            cutoff_time = time.time() - MAX_SESSION_AGE
            cur.execute('''
            DELETE FROM sessionCookies
            WHERE createdAt < ?
            ''', (cutoff_time,))
            deleted = cur.rowcount
            con.commit()
            con.close()
            if deleted > 0:
                logger.info(f"Cleaned up {deleted} old session cookies")
        except Exception as e:
            logger.error(f"Failed to cleanup old sessions: {e}")

    def cleanup_expired_query_cache(self):
        """Remove queries older than RESULT_CACHE_INTERVAL"""
        try:
            con, cur = self.get_db_connection()
            cutoff_time = time.time() - RESULT_CACHE_INTERVAL
            cur.execute('''
            DELETE FROM queryCache
            WHERE requestAt < ?
            ''', (cutoff_time,))
            deleted = cur.rowcount
            con.commit()
            con.close()
            if deleted > 0:
                logger.info(f"Cleaned up {deleted} expired query caches")
        except Exception as e:
            logger.error(f"Failed to cleanup expired queries: {e}")

    def get_cache_stats(self):
        """Return statistics about cache usage"""
        try:
            con, cur = self.get_db_connection()
            stats = {}
            
            # Count entries in each table
            for table in ['accountStats', 'thumbnailCache', 'sessionCookies', 'failedAuthAttempts', 'queryCache']:
                cur.execute(f'SELECT COUNT(*) as count FROM {table}')
                result = cur.fetchone()
                stats[table] = result['count'] if result else 0
            
            con.close()
            return stats
        except Exception as e:
            logger.error(f"Failed to get cache stats: {e}")
            return {}


#------------------------------------------------------------------------
# TESTING
#------------------------------------------------------------------------

def main():
    from pprint import pprint

    db = CacheDB()
    pprint(db.db_info_schema)
    pprint(db.db_info_db)

    print(db.db_info_schema == db.db_info_db)


if __name__ == "__main__":
    main()