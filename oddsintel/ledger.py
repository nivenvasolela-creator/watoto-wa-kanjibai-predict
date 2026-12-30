"""SQLite evidence ledger for pre-match predictions and tipster records.

Prediction identity, selection, quoted price and publication timestamp are
immutable after insert. Settlement fields can be filled once; corrections must
be appended as separate audit events in a production deployment.
"""
from __future__ import annotations
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS prediction_ledger (
 id TEXT PRIMARY KEY, source_type TEXT NOT NULL, source_name TEXT NOT NULL,
 source_url TEXT NOT NULL, evidence_url TEXT, sport TEXT NOT NULL,
 event_id TEXT NOT NULL, event_name TEXT NOT NULL, market TEXT NOT NULL, market_line REAL,
 selection TEXT NOT NULL, bookmaker TEXT, decimal_odds REAL,
 model_probability REAL, market_probability REAL, model_version TEXT,
 published_at TEXT NOT NULL, captured_at TEXT NOT NULL, commence_time TEXT NOT NULL,
 result TEXT, settled_at TEXT, metadata_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS audit_events (
 id INTEGER PRIMARY KEY AUTOINCREMENT, prediction_id TEXT NOT NULL,
 event_type TEXT NOT NULL, event_time TEXT NOT NULL, payload_json TEXT NOT NULL,
 FOREIGN KEY(prediction_id) REFERENCES prediction_ledger(id)
);
DROP TRIGGER IF EXISTS immutable_prediction_fields;
CREATE TRIGGER immutable_prediction_fields
BEFORE UPDATE OF source_type,source_name,source_url,evidence_url,sport,event_id,event_name,market,market_line,selection,bookmaker,decimal_odds,model_probability,market_probability,model_version,published_at,captured_at,commence_time,metadata_json
ON prediction_ledger BEGIN SELECT RAISE(ABORT,'prediction fields are immutable'); END;
CREATE TRIGGER IF NOT EXISTS no_prediction_delete
BEFORE DELETE ON prediction_ledger BEGIN SELECT RAISE(ABORT,'prediction records cannot be deleted'); END;
"""

class PredictionLedger:
    def __init__(self, path: str | Path = "oddsintel.sqlite3"):
        self.path = str(path)
        with self._connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def record(self, record: dict[str, Any]) -> None:
        required = {"id","source_type","source_name","source_url","sport","event_id","event_name","market","selection","published_at","captured_at","commence_time"}
        missing = required - set(record)
        if missing:
            raise ValueError(f"Missing required ledger fields: {sorted(missing)}")
        published = datetime.fromisoformat(record["published_at"])
        kickoff = datetime.fromisoformat(record["commence_time"])
        captured = datetime.fromisoformat(record["captured_at"])
        if any(d.tzinfo is None for d in (published,kickoff,captured)):
            raise ValueError("Ledger timestamps must include timezone offsets.")
        if published >= kickoff or captured >= kickoff:
            raise ValueError("Predictions and capture must occur before kickoff.")
        values = dict(record)
        values.setdefault("metadata_json", "{}")
        if not isinstance(values["metadata_json"], str):
            values["metadata_json"] = json.dumps(values["metadata_json"], sort_keys=True)
        cols = ["id","source_type","source_name","source_url","evidence_url","sport","event_id","event_name","market","market_line","selection","bookmaker","decimal_odds","model_probability","market_probability","model_version","published_at","captured_at","commence_time","metadata_json"]
        with self._connect() as db:
            db.execute(f"INSERT INTO prediction_ledger ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})", [values.get(c) for c in cols])
            db.execute("INSERT INTO audit_events(prediction_id,event_type,event_time,payload_json) VALUES(?,?,?,?)",
                       (values["id"],"PREDICTION_RECORDED",datetime.now(timezone.utc).isoformat(),"{}"))

    def settle(self, prediction_id: str, result: str, *, settled_at: datetime | None = None, evidence_url: str | None = None) -> None:
        if result not in {"win","loss","push","void"}:
            raise ValueError("result must be win/loss/push/void")
        settled_at = settled_at or datetime.now(timezone.utc)
        with self._connect() as db:
            cur = db.execute("UPDATE prediction_ledger SET result=?,settled_at=? WHERE id=? AND result IS NULL",
                             (result,settled_at.isoformat(),prediction_id))
            if cur.rowcount != 1:
                raise ValueError("Prediction not found or already settled; append a correction audit instead.")
            db.execute("INSERT INTO audit_events(prediction_id,event_type,event_time,payload_json) VALUES(?,?,?,?)",
                       (prediction_id,"RESULT_SETTLED",settled_at.isoformat(),json.dumps({"result":result,"evidence_url":evidence_url})))

    def rows(self, *, source_name: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as db:
            if source_name:
                rows = db.execute("SELECT * FROM prediction_ledger WHERE source_name=? ORDER BY published_at",(source_name,)).fetchall()
            else:
                rows = db.execute("SELECT * FROM prediction_ledger ORDER BY published_at").fetchall()
        return [dict(r) for r in rows]
