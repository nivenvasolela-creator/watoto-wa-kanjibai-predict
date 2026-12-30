"""Strict CSV loaders for competition-specific, time-aware historical data.

Do not combine leagues/tours in one rating fit. Use one CSV per competition
(or tour) and keep provider-native identifiers in a separate mapping table.
"""
from __future__ import annotations
import csv
from datetime import datetime
from pathlib import Path
from typing import Iterable


def _dt(value: str) -> datetime:
    dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Every date/time must include a timezone offset or Z.")
    return dt


def _read(path: str | Path) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            raise ValueError(f"CSV has no header: {path}")
        rows = list(reader)
    if not rows:
        raise ValueError(f"No rows found in {path}")
    return rows


def _require_columns(rows: list[dict[str, str]], required: set[str], label: str) -> None:
    actual = set(rows[0])
    missing = required - actual
    if missing:
        raise ValueError(f"{label} CSV requires columns: {sorted(missing)}")
    for row_no, row in enumerate(rows, start=2):
        absent = [name for name in required if row.get(name) is None]
        if absent:
            raise ValueError(f"{label} CSV row {row_no} is missing columns: {absent}")


def _one_scope(rows: list[dict[str, str]], field: str, label: str) -> str:
    vals = {str(r.get(field, "")).strip() for r in rows}
    vals.discard("")
    if len(vals) != 1:
        raise ValueError(f"{label} training file must contain exactly one {field}; found {sorted(vals)}")
    if any(not str(r.get(field, "")).strip() for r in rows):
        raise ValueError(f"{label} training file has blank {field} values")
    return next(iter(vals))


def load_football_matches(path: str | Path) -> list[dict]:
    required = {"competition", "date", "home_team", "away_team", "home_goals", "away_goals"}
    rows = _read(path)
    _require_columns(rows, required, "Football")
    _one_scope(rows, "competition", "Football")
    out = []
    for row_no, r in enumerate(rows, start=2):
        home, away = r["home_team"].strip(), r["away_team"].strip()
        hg, ag = int(r["home_goals"]), int(r["away_goals"])
        if not home or not away or home == away:
            raise ValueError(f"Football CSV row {row_no}: invalid team names")
        if hg < 0 or ag < 0:
            raise ValueError(f"Football CSV row {row_no}: goals cannot be negative")
        out.append({"date": _dt(r["date"]), "home_team": home, "away_team": away,
                    "home_goals": hg, "away_goals": ag,
                    "competition": r["competition"].strip(), "season": r.get("season", "").strip()})
    return sorted(out, key=lambda x: x["date"])


def load_basketball_games(path: str | Path) -> list[dict]:
    required = {"competition", "date", "home_team", "away_team", "home_points", "away_points",
                "home_possessions", "away_possessions"}
    rows = _read(path)
    _require_columns(rows, required, "Basketball")
    _one_scope(rows, "competition", "Basketball")
    out = []
    for row_no, r in enumerate(rows, start=2):
        home, away = r["home_team"].strip(), r["away_team"].strip()
        hp, ap = float(r["home_points"]), float(r["away_points"])
        hposs, aposs = float(r["home_possessions"]), float(r["away_possessions"])
        if not home or not away or home == away:
            raise ValueError(f"Basketball CSV row {row_no}: invalid team names")
        if hp < 0 or ap < 0 or hposs <= 0 or aposs <= 0:
            raise ValueError(f"Basketball CSV row {row_no}: invalid points or possessions")
        out.append({"date": _dt(r["date"]), "home_team": home, "away_team": away,
                    "home_points": hp, "away_points": ap, "home_possessions": hposs,
                    "away_possessions": aposs, "competition": r["competition"].strip(),
                    "season": r.get("season", "").strip()})
    return sorted(out, key=lambda x: x["date"])


def load_tennis_matches(path: str | Path) -> list[dict]:
    required = {"tour", "date", "surface", "player_a", "player_b", "winner"}
    rows = _read(path)
    _require_columns(rows, required, "Tennis")
    tour = _one_scope(rows, "tour", "Tennis").upper()
    out = []
    for row_no, r in enumerate(rows, start=2):
        a, b, winner = r["player_a"].strip(), r["player_b"].strip(), r["winner"].strip()
        surface = r["surface"].strip().lower()
        if not a or not b or a == b or winner not in {a, b}:
            raise ValueError(f"Tennis CSV row {row_no}: invalid players or winner")
        if surface not in {"hard", "clay", "grass", "indoor", "carpet", "unknown"}:
            raise ValueError(f"Tennis CSV row {row_no}: unsupported surface {surface!r}")
        out.append({"date": _dt(r["date"]), "surface": surface, "player_a": a,
                    "player_b": b, "winner": winner, "tour": tour,
                    "tournament": r.get("tournament", "").strip(),
                    "season": r.get("season", "").strip(),
                    "best_of": int(r.get("best_of") or 3)})
    return sorted(out, key=lambda x: x["date"])
