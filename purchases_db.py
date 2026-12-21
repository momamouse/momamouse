from datetime import datetime, timedelta

from base_db import BaseDB
from constants import PURCHASES_DB, PURCHASES_SCHEMA

from logger import setup_logger
logger = setup_logger(__name__)

# status: pending, success, failed or unknown
SPENDING_STATUSES = ("pending", "success", "unknown")


class PurchasesDB(BaseDB):
    DB = PURCHASES_DB
    SCHEMA = PURCHASES_SCHEMA

#------------------------------------------------------------------------
# Write Methods
#------------------------------------------------------------------------
    def start(self, item: str, amount: str, trigger_type: str, points_before: float | None, estimated_cost: float | None) -> int:
        """Saves the attempt before the request is sent so nothing gets bought twice"""
        con, cur = self.get_db_connection()
        try:
            cur.execute("""
                INSERT INTO purchases(timestamp, item, amount, trigger_type, status, message, points_before, points_after, points_spent)
                VALUES (?, ?, ?, ?, 'pending', '', ?, NULL, ?)
            """, (datetime.now().isoformat(sep=" "), item, amount, trigger_type, points_before, estimated_cost))
            con.commit()
            return cur.lastrowid
        finally:
            con.close()

    def finish(self, purchase_id: int, status: str, message: str, points_after: float | None, points_spent: float | None) -> None:
        con, cur = self.get_db_connection()
        try:
            cur.execute("UPDATE purchases SET status=?, message=?, points_after=?, points_spent=? WHERE id=?",
                        (status, message, points_after, points_spent, purchase_id))
            con.commit()
        finally:
            con.close()

#------------------------------------------------------------------------
# Read Methods
#------------------------------------------------------------------------
    def last_attempt(self, item: str) -> tuple[datetime, str] | None:
        """(timestamp, status) of the last attempt for this item"""
        con, cur = self.get_db_connection()
        try:
            row = cur.execute("SELECT timestamp, status FROM purchases WHERE item=? ORDER BY id DESC LIMIT 1", (item,)).fetchone()
        finally:
            con.close()
        return (datetime.fromisoformat(row["timestamp"]), row["status"]) if row else None

    def spent_since(self, since: datetime) -> float:
        """Points spent since the given time"""
        con, cur = self.get_db_connection()
        try:
            row = cur.execute(f"""
                SELECT COALESCE(SUM(points_spent), 0) FROM purchases
                WHERE timestamp >= ? AND status IN ({", ".join("?" * len(SPENDING_STATUSES))})
            """, (since.isoformat(sep=" "), *SPENDING_STATUSES)).fetchone()
        finally:
            con.close()
        return float(row[0] or 0)

    def spent_last_24h(self) -> float:
        return self.spent_since(datetime.now() - timedelta(hours=24))

    def recent(self, limit: int = 50) -> list:
        con, cur = self.get_db_connection()
        try:
            return [dict(r) for r in cur.execute("SELECT * FROM purchases ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
        finally:
            con.close()
