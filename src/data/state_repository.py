# FILE: src/data/state_repository.py
# VERSION: 1.0.0
# START_MODULE_CONTRACT
# PURPOSE: Persist processing statuses for products in a local SQLite database.
# SCOPE: Initialize schema, read/update statuses, and provide aggregate stats.
# INPUTS: product_id, status, optional error message.
# OUTPUTS: skip decisions, persisted status rows, and stats dictionaries.
# DEPENDS: M-CONFIG, M-LOGGING, sqlite3.
# LINKS: M-STATE, M-EXPORT, M-CLI-ADMIN.
# END_MODULE_CONTRACT
#
# START_MODULE_MAP
# StateRepository - SQLite-backed repository for processing state.
# get_or_mark_processing - atomic skip/lock helper.
# mark_status - persist final status and optional error.
# get_stats - aggregate status counters.
# END_MODULE_MAP
#
# START_CHANGE_SUMMARY
# LAST_CHANGE: v1.0.0 - initial GRACE module implementation.
# END_CHANGE_SUMMARY

from __future__ import annotations

import sqlite3
from typing import Any

from src.common.logging_setup import build_logger
from src.config.config_provider import load_config


class StateRepository:
    # START_CONTRACT: StateRepository.__init__
    # PURPOSE: Initialize repository with sqlite path and ensure schema exists.
    # INPUTS: db_path optional override, logger optional override.
    # OUTPUTS: ready repository instance.
    # SIDE_EFFECTS: Creates database file and table if missing.
    # LINKS: M-STATE.
    # END_CONTRACT: StateRepository.__init__
    def __init__(self, db_path: str | None = None, logger=None):
        # START_BLOCK_RESOLVE_DEPENDENCIES
        config = load_config(required_keys=())
        self.db_path = db_path or config.state_db_path
        self.logger = logger or build_logger("grace.state", "state_repository.log")
        # END_BLOCK_RESOLVE_DEPENDENCIES
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def _init_db(self) -> None:
        # START_BLOCK_INIT_SCHEMA
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS processed_products (
                    product_id INTEGER PRIMARY KEY,
                    status TEXT NOT NULL,
                    processed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    error_message TEXT
                )
                """
            )
        # END_BLOCK_INIT_SCHEMA

    # START_CONTRACT: get_or_mark_processing
    # PURPOSE: Atomically check completed status and mark product as processing.
    # INPUTS: product_id.
    # OUTPUTS: True if product is already completed, else False.
    # SIDE_EFFECTS: Writes Processing status in SQLite.
    # LINKS: M-STATE, M-EXPORT.
    # END_CONTRACT: get_or_mark_processing
    def get_or_mark_processing(self, product_id: int) -> bool:
        # START_BLOCK_CHECK_AND_MARK
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT status FROM processed_products WHERE product_id = ?",
                (product_id,),
            )
            row = cursor.fetchone()
            if row and row[0] == "Completed":
                return True
            conn.execute(
                """
                INSERT INTO processed_products (product_id, status, error_message, processed_at)
                VALUES (?, 'Processing', '', CURRENT_TIMESTAMP)
                ON CONFLICT(product_id) DO UPDATE SET
                    status='Processing',
                    error_message='',
                    processed_at=CURRENT_TIMESTAMP
                """,
                (product_id,),
            )
        # END_BLOCK_CHECK_AND_MARK
        return False

    def getOrMarkProcessing(self, product_id: int) -> bool:
        """Compatibility alias for development-plan export name."""
        return self.get_or_mark_processing(product_id)

    # START_CONTRACT: mark_status
    # PURPOSE: Save completed/failed processing status for a product.
    # INPUTS: product_id, status, error_message.
    # OUTPUTS: None.
    # SIDE_EFFECTS: Upserts SQLite row and logs status update.
    # LINKS: M-STATE, M-EXPORT.
    # END_CONTRACT: mark_status
    def mark_status(self, product_id: int, status: str, error_message: str = "") -> None:
        # START_BLOCK_UPSERT_STATUS
        self.logger.info("[StateRepository][mark_status][UPSERT_STATUS] %s -> %s", product_id, status)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO processed_products (product_id, status, error_message, processed_at)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(product_id) DO UPDATE SET
                    status=excluded.status,
                    error_message=excluded.error_message,
                    processed_at=CURRENT_TIMESTAMP
                """,
                (product_id, status, error_message),
            )
        # END_BLOCK_UPSERT_STATUS

    def markStatus(self, product_id: int, status: str, error_message: str = "") -> None:
        """Compatibility alias for development-plan export name."""
        self.mark_status(product_id, status, error_message)

    # START_CONTRACT: get_stats
    # PURPOSE: Return grouped status counters from state storage.
    # INPUTS: None.
    # OUTPUTS: dictionary {status -> count}.
    # SIDE_EFFECTS: None.
    # LINKS: M-STATE, M-CLI-ADMIN.
    # END_CONTRACT: get_stats
    def get_stats(self) -> dict[str, int]:
        # START_BLOCK_READ_STATS
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT status, COUNT(*) FROM processed_products GROUP BY status"
            )
            rows: list[tuple[str, Any]] = cursor.fetchall()
        # END_BLOCK_READ_STATS
        return {status: int(count) for status, count in rows}

    def getStats(self) -> dict[str, int]:
        """Compatibility alias for development-plan export name."""
        return self.get_stats()

    def clear_completed(self) -> int:
        """Delete only completed rows and return deleted count."""
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM processed_products WHERE status = 'Completed'")
            deleted = cursor.rowcount
        return int(deleted or 0)

    def clear_all(self) -> int:
        """Delete all rows and return deleted count."""
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM processed_products")
            deleted = cursor.rowcount
        return int(deleted or 0)
