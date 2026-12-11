"""SQLite 적재 허브 (backend/weather_logs.db)"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent / "weather_logs.db"


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """작업마다 연결을 새로 연다. 정상 종료 시 커밋, 예외 시 롤백하고 항상 닫는다."""
    conn = sqlite3.connect(DB_PATH, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init() -> None:
    with connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS weather_logs (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                temperature REAL NOT NULL,
                condition   TEXT NOT NULL,
                timestamp   TEXT NOT NULL  -- 수집 시각 (ISO 8601, KST)
            )
            """
        )


def save(temperature: float, condition: str, timestamp: str) -> int:
    with connect() as conn:
        cursor = conn.execute(
            "INSERT INTO weather_logs (temperature, condition, timestamp) VALUES (?, ?, ?)",
            (temperature, condition, timestamp),
        )
        return cursor.lastrowid


def find(limit: int, offset: int) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, temperature, condition, timestamp FROM weather_logs ORDER BY id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        )
        return [dict(row) for row in rows]
