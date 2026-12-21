import sqlite3
import re
import os
from datetime import datetime
import json
from pathlib import Path

from constants import CONFIG_DIR
from logger import setup_logger
logger = setup_logger(__name__)

class DBIntegrityError(Exception):
    pass

class BaseDB:
    # Child classes should set these class variables
    DB = None
    SCHEMA = None

    def __init__(self):
        self.mismatch_retry_counter = 0
        self.table_names = []
        self.tables, self.schema = self.create_tables()
        self.db_info = None
        self.migrate_columns()
        self.ensure_no_db_schema_mismatch()

#------------------------------------------------------------------------
# Init Methods
#------------------------------------------------------------------------

    def get_db_connection(self) -> tuple[sqlite3.Connection, sqlite3.Cursor] | None:
        """Establish a connection to the database."""
        try:
            con = sqlite3.connect(self.DB)
            con.row_factory = sqlite3.Row
            logger.debug(f"Connection with the DB successful!")
            cur = con.cursor()
            return con, cur
        except sqlite3.Error as e:
            logger.error(f"Error connecting to the DB: {e}")
            raise DBIntegrityError

    def _get_table_name_from_schema(self, table: str) -> str:
        """Extracts the table name from a CREATE TABLE statement."""
        matches = re.search(r'(CREATE\sTABLE\sIF\sNOT\sEXISTS\s)(\w+)', table)
        if matches:
            table_name = matches.group(2)
            if table_name not in self.table_names:
                self.table_names.append(table_name)
            return table_name
        else:
            logger.info("Unable to extract table name from table creation statement")
            return "UNKNOWN"

    def create_tables(self) -> tuple[list[str], list[str]]:
        """Reads the schema file and creates the tables if they do not exist."""
        con, cur = self.get_db_connection()

        # Read required tables from the schema file
        schema = []
        with open(self.SCHEMA, 'r') as f:
            for line in f:
                if line.strip():  # skip empty lines
                    schema.append(line)
        tables = "".join(schema).split(';')
        tables.pop(-1)  # Remove the last empty element

        # Add semicolon back and create each table
        for i in range(len(tables)):
            tables[i] = tables[i] + ";"
        for table in tables:
            table_name = self._get_table_name_from_schema(table)
            logger.debug(f"Making sure table {table_name} exists...")
            cur.execute(table)
            con.commit()

        con.close()
        return tables, schema

    def _get_column_data_types_from_schema(self, table: str) -> dict:
        """Extracts column names and their data types from the table schema."""
        columns = re.findall(r'\n\s{4}(\w+)', table)
        data_types = re.findall(r'\n\s{4}\w+\s(\w+)', table)
        return dict(zip(columns, data_types))

    def _get_column_defaults_from_schema(self):
        defaults = {}
        for table in self.tables:
            columns = re.findall(r'\n\s{4}(\w+)', table)
            default_values = re.findall(r'DEFAULT\s+((?:\"[^\"]*\"|\'[^\']*\'|[^,\n\)]+))', table)

            if default_values:
                defaults |= dict(zip(list(columns), list(default_values)))
            else:
                for column in columns:
                    defaults[column] = None

        return defaults

    def _get_db_info_from_schema(self) -> dict:
        """Builds a dictionary of table names and their column info from the provided schema file"""
        db_info = {}
        for table in self.tables:
            table_name = self._get_table_name_from_schema(table)
            table_data_types = self._get_column_data_types_from_schema(table)
            table_defaults = self._get_column_defaults_from_schema()

            table_data = {}
            for setting in table_data_types.keys():
                table_data[setting] = {
                    "type":table_data_types[setting],
                    "default":table_defaults.get(setting)  # Use .get() to handle missing defaults
                }

            db_info[table_name] = table_data
        return db_info

    def _get_db_info_from_db(self):
        schema = {}
        con, cur = self.get_db_connection()

        # Get all table names
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';")
        tables = [row[0] for row in cur.fetchall()]

        schema = {}
        for table in tables:
            # Get table schema
            cur.execute(f"PRAGMA table_info({table});")
            columns = cur.fetchall()

            table_data = {}
            for column in columns:
                column = dict(column)
                table_data[column["name"]] = {
                    "type":column["type"],
                    "default":column["dflt_value"]
                }

            schema[table] = table_data

        con.close()
        return schema

    def _backup_data_from_deprecated_db(self) -> tuple[bool, str, dict]:
        """
        Export all data from the current database to a json file in CONFIG_DIR.
        
        Returns:
            tuple: (success: bool, backup_path: str, backup_data: dict)
        """
        export_data = {}
        con, cur = self.get_db_connection()
        
        try:
            for table_name in self.table_names:
                cur.execute(f"SELECT * FROM {table_name}")
                columns = [description[0] for description in cur.description]
                
                # Fetch all rows and convert to list of dictionaries
                rows = [dict(zip(columns, row)) for row in cur.fetchall()]
                export_data[table_name] = rows

            logger.debug(export_data)
            db_name = (Path(self.SCHEMA).stem).replace("schema", "db")
            backup_path = f"{CONFIG_DIR}/{db_name}_backup_{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
            with open(backup_path, 'w') as f:
                json.dump(export_data, f, indent=4)
            logger.info(f"DB contents successfully backed up to {backup_path}")
            return True, backup_path, export_data
        
        except sqlite3.Error as e:
            logger.error(f"Error occurred when exporting database data: {e}")
            return False, "", {}
        
        finally:
            con.close()

    def _restore_data_from_backup(self, backup_data: dict) -> bool:
        """
        Restore data from backup into the newly created database.
        
        Args:
            backup_data: Dictionary of table names to rows
            
        Returns:
            bool: True if restoration was successful
        """
        con, cur = self.get_db_connection()
        
        try:
            for table_name, rows in backup_data.items():
                if not rows:
                    continue
                    
                # Skip columns that were removed from the schema
                current = {row[1] for row in cur.execute(f"PRAGMA table_info({table_name})").fetchall()}
                columns = [column for column in rows[0].keys() if column in current]
                placeholders = ', '.join(['?' for _ in columns])
                column_names = ', '.join(columns)
                
                # Insert each row
                for row in rows:
                    values = [row[col] for col in columns]
                    cur.execute(f"INSERT OR IGNORE INTO {table_name} ({column_names}) VALUES ({placeholders})", values)
                
                logger.info(f"Restored {len(rows)} rows to {table_name}")
            
            con.commit()
            logger.info("Data restoration complete!")
            return True
            
        except sqlite3.Error as e:
            logger.error(f"Error restoring data: {e}")
            con.rollback()
            return False
        
        finally:
            con.close()

    def _delete_deprecated_db(self) -> bool:
        try:
            os.remove(self.DB)
            logger.info("DB deleted successfully")
            return True
        except FileNotFoundError:
            logger.error("DB not found, nothing to delete")
            return False
        except PermissionError:
            logger.error("Permission denied: Unable to delete the DB")
            return False
        except Exception as e:
            logger.error(f"An error occurred when trying to delete the existing DB: {e}")
            return False

    def migrate_columns(self) -> None:
        """Adds new schema columns and drops removed ones in place instead of rebuilding the db"""
        db_info_db = self._get_db_info_from_db()
        con, cur = self.get_db_connection()
        try:
            for table in self.tables:
                table_name = self._get_table_name_from_schema(table)
                existing = db_info_db.get(table_name)
                if not existing:
                    continue
                definitions = re.findall(r'\n\s{4}(\w+\s[^,\n]*)', table)
                wanted = [d.split()[0] for d in definitions]
                for definition in definitions:
                    column = definition.split()[0]
                    if column not in existing:
                        cur.execute(f"ALTER TABLE {table_name} ADD COLUMN {definition.rstrip(');').strip()}")
                        logger.info(f"Added column {column} to {table_name}")
                for column in existing:
                    if column not in wanted:
                        cur.execute(f"ALTER TABLE {table_name} DROP COLUMN {column}")
                        logger.info(f"Dropped column {column} from {table_name}")
            con.commit()
        except sqlite3.Error as e:
            con.rollback()
            logger.error(f"Could not migrate columns in place, falling back to a rebuild: {e}")
        finally:
            con.close()

    def ensure_no_db_schema_mismatch(self) -> None:
        db_info_db = self._get_db_info_from_db()
        db_info_schema = self._get_db_info_from_schema()

        if db_info_db != db_info_schema:
            logger.info("DB Mismatch detected, attempting to rectify...")
            success, backup_path, backup_data = self._backup_data_from_deprecated_db()
            if success:
                if self.mismatch_retry_counter < 5:
                    try:
                        self.mismatch_retry_counter += 1
                        deleted = self._delete_deprecated_db()
                        if deleted:
                            self.create_tables()
                            # Restore data from backup
                            self._restore_data_from_backup(backup_data)
                            self.ensure_no_db_schema_mismatch()
                        else:
                            raise DBIntegrityError("An error occurred when trying to delete the existing DB. For details, see above.")
                    except Exception as e:
                        logger.error(f"ATTEMPT NO. {self.mismatch_retry_counter} - The following error occurred when trying to correct a mismatch between the DB structure and schema: {e}")
                        self.ensure_no_db_schema_mismatch()
                else:
                    logger.error("Maximum number of attempts exceeded to correct DB mismatch. To to fix manually and/or leave an Issue on the GitHub.")
                    raise DBIntegrityError
            else:
                raise DBIntegrityError
        else:
            if self.mismatch_retry_counter > 0:
                logger.info("DB Mismatch successfully resolved!")
            else:
                logger.debug("No DB Mismatch detected")

            self.db_info = db_info_db

#------------------------------------------------------------------------
# QoL Functions
#------------------------------------------------------------------------
    def get_columns(self, table_name: str) -> list:
        """Returns a list of column names (excluding 'id') for the given table."""
        columns = list(self.db_info.get(table_name, {}).keys())
        if "id" in columns:
            columns.remove("id")
        return columns