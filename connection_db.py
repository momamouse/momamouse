from datetime import datetime

from base_db import BaseDB
from constants import CONNECTION_DB, CONNECTION_SCHEMA
from constants import date_standard_to_universal

from logger import setup_logger
logger = setup_logger(__name__)

class ConnectionDB(BaseDB):
    DB = CONNECTION_DB
    SCHEMA = CONNECTION_SCHEMA

#------------------------------------------------------------------------
# Write Methods
#------------------------------------------------------------------------
    def add_connection_to_db(self, connection_info):
        try:
            con, cur = self.get_db_connection()
            columns = self.get_columns("connection_history")

            info = ()
            for column in columns:
                info = info + (connection_info.get(column),)

            cur.execute(f'''
                INSERT INTO connection_history({", ".join(columns)})
                VALUES ({("?, " * len(columns))[:-2]})
                ''', info)
            con.commit()
            con.close()

        except Exception as e:
            logger.exception(f"The following error occurred when trying to update connection.db:\n{e}")

#------------------------------------------------------------------------
# Read Methods
#------------------------------------------------------------------------
    def get_last_ping_time(self) -> datetime | None:
        """Time of the last ping, None if never"""
        try:
            con, cur = self.get_db_connection()
            row = cur.execute("SELECT MAX(timestamp) FROM connection_history").fetchone()
            con.close()
            return datetime.fromisoformat(row[0]) if row and row[0] else None
        except Exception as e:
            logger.exception(f"Failed to read last ping time from connection.db: {e}")
            return None

    def get_100_recent_connections(self):
        try:
            con, cur = self.get_db_connection()
            past_run_data = cur.execute(f"""
                SELECT timestamp, external_ip, connection, success, msg, trigger_type, asn, as_org
                FROM connection_history
                ORDER BY timestamp DESC
                LIMIT 100;
            """).fetchall()
            con.close()
            return past_run_data
        except Exception as e:
            logger.exception(f"The following error occurred when retrieving data about past runs from connection.db:\n{e}")
            return [("Error", "Error", "Error", "Error", "Error", "Error", None, None)]


    def get_range_past_connections(self, start_date, end_date):
        # Raises ValueError on bad dates
        start_date = date_standard_to_universal(start_date)
        end_date = date_standard_to_universal(end_date)
        try:
            logger.debug(f"Connection range - Start Date = {start_date} - End Date = {end_date}")
            con, cur = self.get_db_connection()
            past_run_data = cur.execute("""
                SELECT timestamp, external_ip, connection, success, msg, trigger_type, asn, as_org
                FROM connection_history
                WHERE date(timestamp) BETWEEN ? AND ?
                ORDER BY timestamp DESC;
            """, (start_date, end_date)).fetchall()
            con.close()
            logger.debug(past_run_data)
            return past_run_data
        except Exception as e:
            logger.exception(f"The following error occurred when retrieving data about past runs from connection.db:\n{e}")
            return [("Error", "Error", "Error", "Error", "Error", "Error", None, None)]

#------------------------------------------------------------------------
# TESTING
#------------------------------------------------------------------------
def main():
    from pprint import pprint
    db = ConnectionDB()

if __name__ == "__main__":
    main()