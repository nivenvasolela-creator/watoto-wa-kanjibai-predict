from __future__ import annotations
import os, sqlite3
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
_configured_db = os.getenv('ODDSINTEL_DB')
DB_PATH = Path(_configured_db) if _configured_db else ROOT / 'data' / 'oddsintel.db'
if not DB_PATH.is_absolute():
    DB_PATH = (ROOT / DB_PATH).resolve()
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

def connect():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA foreign_keys=ON')
    con.execute('PRAGMA journal_mode=WAL')
    return con

def now(): return datetime.now(timezone.utc).isoformat()

def init_db():
    with connect() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS events (
          id TEXT PRIMARY KEY, sport TEXT NOT NULL, competition TEXT, home TEXT NOT NULL, away TEXT NOT NULL,
          commence_time TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'scheduled', home_score INTEGER,
          away_score INTEGER, source TEXT NOT NULL, raw_json TEXT, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS odds_quotes (
          id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL, bookmaker TEXT NOT NULL,
          bookmaker_key TEXT, market TEXT NOT NULL, market_line REAL, outcome TEXT NOT NULL,
          decimal_odds REAL NOT NULL, captured_at TEXT NOT NULL, price_updated_at TEXT,
          region TEXT NOT NULL DEFAULT 'tz', source TEXT NOT NULL,
          FOREIGN KEY(event_id) REFERENCES events(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_quotes_event ON odds_quotes(event_id, captured_at);
        CREATE TABLE IF NOT EXISTS predictions (
          id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL, sport TEXT NOT NULL,
          market TEXT NOT NULL, selection TEXT NOT NULL, model_probability REAL NOT NULL,
          probability_lower REAL, odds REAL, model_version TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'research', created_at TEXT NOT NULL,
          result TEXT, settled_at TEXT, source_json TEXT
        );
        CREATE TABLE IF NOT EXISTS tipster_picks (
          id INTEGER PRIMARY KEY AUTOINCREMENT, source_name TEXT NOT NULL, source_url TEXT,
          published_at TEXT, captured_at TEXT NOT NULL, event_text TEXT NOT NULL,
          market TEXT NOT NULL, selection TEXT NOT NULL, odds REAL, bookmaker TEXT,
          status TEXT NOT NULL DEFAULT 'unverified', result TEXT, evidence_url TEXT,
          notes TEXT
        );
        CREATE TABLE IF NOT EXISTS sync_runs (
          id INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT NOT NULL, sport TEXT,
          status TEXT NOT NULL, records INTEGER NOT NULL DEFAULT 0, message TEXT,
          started_at TEXT NOT NULL, finished_at TEXT
        );
        ''')

