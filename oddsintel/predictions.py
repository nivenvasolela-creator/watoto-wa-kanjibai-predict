"""Market-consensus value picks, persistence and settlement.

Research only. This is deliberately *not* the old league-average model: a
generic average team tells you nothing about Arsenal vs Burnley, and comparing
that to real prices manufactures fake edges. Instead the model probability is
the consensus (median) de-vigged probability across bookmakers quoting the
same event and market. A pick is flagged only when the best available price
across those bookmakers is higher than the consensus fair price by a
pre-registered margin.

The edge is therefore a line-shopping / market-dispersion edge, not a claim to
beat the market with a superior forecasting model. Picks are recorded with the
quoted price and bookmaker at entry and graded later against final results.
"""
from __future__ import annotations

import json
import re
import statistics
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from .mathx import devig_probabilities
from .providers.oddsrelay import _name_similarity, _norm_name
from .store import connect

MODEL_VERSION = "market_consensus_v1"
RESEARCH_NOTE = (
    "Research pick: model probability is the median de-vigged probability across "
    "bookmakers quoting this market; EV compares that consensus with the best "
    "available price. Not a guarantee and not certified for publication."
)

# Which outcome sides must be present for a bookmaker's market to be usable.
REQUIRED_SIDES: dict[str, dict[str, tuple[str, ...]]] = {
    "h2h": {
        "football": ("home", "draw", "away"),
        "basketball": ("home", "away"),
        "tennis": ("home", "away"),
    },
    "over_under": {
        "football": ("over", "under"),
        "basketball": ("over", "under"),
        "tennis": ("over", "under"),
    },
}
_CONFIDENCE_RANK = {"HIGH": 3, "MEDIUM": 2, "LOW": 1, "VERIFY": 0}


# ------------------------------------------------------------------ helpers
def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_time(value: Any) -> datetime:
    """Parse stored ISO timestamps (Z or offset) into an aware UTC datetime."""
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value or "").strip()
        if not text:
            raise ValueError("empty timestamp")
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _side_from_outcome(outcome: Any, home: Any, away: Any) -> str | None:
    """Recover the market side from a canonical stored outcome label."""
    text = str(outcome or "").strip().lower()
    if text in {"draw", "tie"}:
        return "draw"
    if text.startswith("over"):
        return "over"
    if text.startswith("under"):
        return "under"
    norm = _norm_name(outcome)
    if norm and norm == _norm_name(home):
        return "home"
    if norm and norm == _norm_name(away):
        return "away"
    return None


def _is_prematch(event: dict[str, Any], now: datetime, min_lead_minutes: float = 5.0,
                 max_hours_ahead: float | None = None) -> bool:
    status = str(event.get("status") or "").lower()
    if any(word in status for word in ("final", "postpon", "cancel", "abandon", "suspend")):
        return False
    if any(word in status for word in ("first half", "second half", "halftime", "half-time",
                                       "live", "in progress", "in-play", "extra time", "penalt")):
        return False
    try:
        commence = parse_time(event.get("commence_time"))
    except (ValueError, TypeError):
        return False
    if commence <= now + timedelta(minutes=min_lead_minutes):
        return False
    if max_hours_ahead is not None and commence > now + timedelta(hours=float(max_hours_ahead)):
        return False
    return True


def _line_key(line: Any) -> float | None:
    if line is None or line == "":
        return None
    try:
        return round(float(line), 4)
    except (TypeError, ValueError):
        return None


def _identity(event_id: Any, market: Any, side: Any, line: Any) -> tuple[str, str, str, float | None]:
    return (str(event_id), str(market), str(side), _line_key(line))


# ------------------------------------------------------------ consensus math
def consensus_picks(
    events: Iterable[dict[str, Any]],
    quotes: Iterable[dict[str, Any]],
    *,
    now: datetime | None = None,
    min_ev: float = 0.03,
    min_books: int = 4,
    max_age_hours: float = 18.0,
    min_lead_minutes: float = 5.0,
    max_hours_ahead: float | None = 48.0,
    limit: int = 80,
    min_probability: float = 0.12,
    max_overround: float = 0.35,
) -> list[dict[str, Any]]:
    """Return value picks where the best price beats the cross-book consensus.

    ``events``: dicts with id, sport, competition, home, away, commence_time, status, source.
    ``quotes``: dicts with event_id, bookmaker, bookmaker_key, market, market_line,
    outcome, decimal_odds, captured_at (and optionally id, outcome_side).

    A bookmaker only contributes when it quotes every required side for the
    market. Each bookmaker's prices are de-vigged separately; the consensus is
    the median probability per side across those books. The best price for a
    side must then clear ``min_ev`` against that consensus.
    """
    now_dt = now or utcnow()
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    now_dt = now_dt.astimezone(timezone.utc)
    cutoff = now_dt - timedelta(hours=float(max_age_hours))

    event_map: dict[str, dict[str, Any]] = {}
    for raw in events:
        ev = dict(raw)
        if not ev.get("id"):
            continue
        event_map[str(ev["id"])] = ev

    recent_quotes: dict[str, list[dict[str, Any]]] = {}
    for raw in quotes:
        q = dict(raw)
        captured = q.get("captured_at")
        if captured:
            try:
                if parse_time(captured) < cutoff:
                    continue
            except (ValueError, TypeError):
                pass
        eid = str(q.get("event_id") or "")
        if eid in event_map:
            recent_quotes.setdefault(eid, []).append(q)

    picks: list[dict[str, Any]] = []
    for eid, ev_quotes in recent_quotes.items():
        ev = event_map[eid]
        sport = str(ev.get("sport") or "")
        if sport not in REQUIRED_SIDES["h2h"]:
            continue
        if not _is_prematch(ev, now_dt, min_lead_minutes, max_hours_ahead):
            continue
        home, away = ev.get("home"), ev.get("away")

        # Latest quote per bookmaker/market/line/side.
        ev_quotes.sort(key=lambda q: (q.get("id") or 0, str(q.get("captured_at") or "")), reverse=True)
        latest: dict[tuple[str, str, float | None, str], dict[str, Any]] = {}
        for q in ev_quotes:
            side = str(q.get("outcome_side") or "").strip().lower() or None
            if side is None:
                side = _side_from_outcome(q.get("outcome"), home, away)
            if side is None:
                continue
            market = str(q.get("market") or "").lower()
            line = _line_key(q.get("market_line"))
            book_id = str(q.get("bookmaker_key") or q.get("bookmaker") or "unknown")
            key = (book_id, market, line, side)
            if key not in latest:
                latest[key] = q

        # Group by market/line, then by bookmaker.
        markets: dict[tuple[str, float | None], dict[str, dict[str, dict[str, Any]]]] = {}
        for (book_id, market, line, side), q in latest.items():
            markets.setdefault((market, line), {}).setdefault(book_id, {})[side] = q

        for (market, line), book_outcomes in markets.items():
            required = REQUIRED_SIDES.get(market, {}).get(sport)
            if not required:
                continue
            books: list[dict[str, Any]] = []
            for book_id, sides in book_outcomes.items():
                if any(side not in sides for side in required):
                    continue  # incomplete market for this bookmaker
                try:
                    odds_list = [float(sides[side]["decimal_odds"]) for side in required]
                except (KeyError, TypeError, ValueError):
                    continue
                if any(o <= 1.0 for o in odds_list):
                    continue
                overround = sum(1.0 / o for o in odds_list) - 1.0
                if overround < -0.02 or overround > max_overround:
                    continue  # implausible or corrupt quote set
                try:
                    fair = devig_probabilities(odds_list)
                except (ValueError, ZeroDivisionError):
                    continue
                captured_ts = 0.0
                for side in required:
                    try:
                        captured_ts = max(captured_ts, parse_time(sides[side].get("captured_at")).timestamp())
                    except (ValueError, TypeError):
                        pass
                first = sides[required[0]]
                books.append({
                    "book_id": book_id,
                    "bookmaker": first.get("bookmaker") or book_id,
                    "bookmaker_key": first.get("bookmaker_key") or book_id,
                    "odds": dict(zip(required, odds_list)),
                    "probs": dict(zip(required, fair)),
                    "captured": {side: sides[side].get("captured_at") for side in required},
                    "price_updated": {side: sides[side].get("price_updated_at") for side in required},
                    "captured_ts": captured_ts,
                    "overround": overround,
                })
            if len(books) < max(2, int(min_books)):
                continue

            for side in required:
                side_probs = [b["probs"][side] for b in books]
                consensus = statistics.median(side_probs)
                if consensus < min_probability or consensus > 1.0 - min_probability:
                    continue
                # Best available price, preferring the fresher quote on a tie.
                best_book = max(books, key=lambda b: (b["odds"][side], b["captured_ts"]))
                best_odds = float(best_book["odds"][side])
                ev_value = consensus * best_odds - 1.0
                if ev_value < float(min_ev):
                    continue
                lower = min(side_probs)
                dispersion = statistics.pstdev(side_probs) if len(side_probs) > 1 else 0.0
                cv = dispersion / consensus if consensus > 0 else 0.0
                if ev_value >= 0.30:
                    confidence = "VERIFY"  # unusually large gap: check for a stale line
                elif len(books) >= 5 and ev_value >= 0.05 and cv <= 0.10:
                    confidence = "HIGH"
                elif len(books) >= 4 and ev_value >= 0.035:
                    confidence = "MEDIUM"
                else:
                    confidence = "LOW"
                best_quote = latest[(str(best_book["book_id"]), market, line, side)]
                selection = str(best_quote.get("outcome"))
                pick = {
                    "event_id": eid,
                    "sport": sport,
                    "competition": ev.get("competition"),
                    "home": home,
                    "away": away,
                    "commence_time": ev.get("commence_time"),
                    "market": market,
                    "market_line": line,
                    "selection": selection,
                    "side": side,
                    "bookmaker": best_book["bookmaker"],
                    "bookmaker_key": best_book["bookmaker_key"],
                    "odds": round(best_odds, 4),
                    "decimal_odds": round(best_odds, 4),
                    "model_probability": round(consensus, 6),
                    "probability_lower": round(lower, 6),
                    "market_probability": round(1.0 / best_odds, 6),
                    "fair_odds": round(1.0 / consensus, 4),
                    "expected_value": round(ev_value, 6),
                    "edge": round(consensus - 1.0 / best_odds, 6),
                    "confidence": confidence,
                    "book_count": len(books),
                    "dispersion": round(dispersion, 6),
                    "overround_median": round(statistics.median([b["overround"] for b in books]), 6),
                    "captured_at": best_book["captured"][side],
                    "price_updated_at": best_book["price_updated"][side],
                }
                picks.append(pick)

    picks.sort(key=lambda p: (-float(p["expected_value"]), -_CONFIDENCE_RANK.get(p["confidence"], 0), -int(p["book_count"])))
    return picks[: max(1, int(limit))]


# --------------------------------------------------------------- persistence
def _pick_identity(pick: dict[str, Any]) -> tuple[str, str, str, float | None]:
    return _identity(pick.get("event_id"), pick.get("market"), pick.get("side"), pick.get("market_line"))


def persist_picks(
    c,
    picks: Iterable[dict[str, Any]],
    *,
    now: datetime | None = None,
    batch_id: str | None = None,
) -> dict[str, int]:
    """Insert new open picks, skipping identities already open.

    Existing open picks keep the odds/bookmaker recorded at entry. That makes
    the tracked result an honest record of the recommendation instead of
    silently moving the price after the fact.
    """
    now_dt = now or utcnow()
    now_iso = now_dt.astimezone(timezone.utc).isoformat()
    batch = batch_id or now_dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    existing: set[tuple[str, str, str, float | None]] = set()
    for row in c.execute("SELECT event_id, market, source_json FROM predictions WHERE status='open'"):
        try:
            meta = json.loads(row["source_json"] or "{}")
        except (TypeError, ValueError):
            meta = {}
        existing.add(_identity(row["event_id"], row["market"], meta.get("side"), meta.get("market_line")))

    inserted = skipped = 0
    for p in picks:
        ident = _pick_identity(p)
        if ident in existing:
            skipped += 1
            continue
        meta = {
            "batch_id": batch,
            "home": p.get("home"), "away": p.get("away"),
            "competition": p.get("competition"),
            "commence_time": p.get("commence_time"),
            "side": p.get("side"), "market_line": p.get("market_line"),
            "bookmaker": p.get("bookmaker"), "bookmaker_key": p.get("bookmaker_key"),
            "market_probability": p.get("market_probability"),
            "fair_odds": p.get("fair_odds"),
            "expected_value": p.get("expected_value"),
            "edge": p.get("edge"),
            "confidence": p.get("confidence"),
            "book_count": p.get("book_count"),
            "dispersion": p.get("dispersion"),
            "overround_median": p.get("overround_median"),
            "captured_at": p.get("captured_at"),
            "price_updated_at": p.get("price_updated_at"),
            "model_version": MODEL_VERSION,
            "note": RESEARCH_NOTE,
        }
        c.execute(
            """INSERT INTO predictions(event_id,sport,market,selection,model_probability,
                   probability_lower,odds,model_version,status,created_at,source_json)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (p["event_id"], p["sport"], p["market"], p["selection"],
             float(p["model_probability"]), float(p.get("probability_lower") or p["model_probability"]),
             float(p["odds"]), MODEL_VERSION, "open", now_iso, json.dumps(meta)),
        )
        existing.add(ident)
        inserted += 1
    return {"inserted": inserted, "skipped_duplicate": skipped}


def _row_to_pick(row, now: datetime | None = None) -> dict[str, Any]:
    try:
        meta = json.loads(row["source_json"] or "{}")
    except (TypeError, ValueError):
        meta = {}
    now_dt = now or utcnow()
    commence = meta.get("commence_time")
    live = False
    if row["status"] == "open" and commence:
        try:
            live = parse_time(commence) <= now_dt
        except (ValueError, TypeError):
            live = False
    return {
        "id": row["id"],
        "event_id": row["event_id"],
        "sport": row["sport"],
        "competition": meta.get("competition"),
        "home": meta.get("home"),
        "away": meta.get("away"),
        "commence_time": commence,
        "market": row["market"],
        "market_line": meta.get("market_line"),
        "selection": row["selection"],
        "side": meta.get("side"),
        "bookmaker": meta.get("bookmaker"),
        "bookmaker_key": meta.get("bookmaker_key"),
        "odds": row["odds"],
        "decimal_odds": row["odds"],
        "model_probability": row["model_probability"],
        "probability_lower": row["probability_lower"],
        "market_probability": meta.get("market_probability"),
        "fair_odds": meta.get("fair_odds"),
        "expected_value": meta.get("expected_value"),
        "edge": meta.get("edge"),
        "confidence": meta.get("confidence"),
        "book_count": meta.get("book_count"),
        "dispersion": meta.get("dispersion"),
        "overround_median": meta.get("overround_median"),
        "captured_at": meta.get("captured_at"),
        "created_at": row["created_at"],
        "status": row["status"],
        "result": row["result"],
        "settled_at": row["settled_at"],
        "model_version": row["model_version"],
        "live": live,
    }


def load_predictions(
    c,
    *,
    status: str = "open",
    sport: str | None = None,
    limit: int = 100,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Load stored picks. status: open | settled | unresolved | history | all."""
    now_dt = now or utcnow()
    clauses = ["model_version=?"]
    args: list[Any] = [MODEL_VERSION]
    if status == "open":
        clauses.append("status='open'")
    elif status == "settled":
        clauses.append("status='settled'")
    elif status == "unresolved":
        clauses.append("status='unresolved'")
    elif status == "history":
        clauses.append("status IN ('settled','unresolved')")
    elif status != "all":
        raise ValueError("status must be open, settled, unresolved, history or all")
    if sport:
        clauses.append("sport=?")
        args.append(sport)
    rows = c.execute(f"SELECT * FROM predictions WHERE {' AND '.join(clauses)}", args).fetchall()
    picks = [_row_to_pick(row, now_dt) for row in rows]
    if status == "open":
        picks.sort(key=lambda p: (-(p.get("expected_value") or 0), -(p.get("book_count") or 0), p.get("commence_time") or ""))
    elif status == "all":
        picks.sort(key=lambda p: (0 if p["status"] == "open" else 1, -(p.get("expected_value") or 0),
                                  p.get("commence_time") or ""))
    else:
        picks.sort(key=lambda p: (p.get("settled_at") or p.get("created_at") or ""), reverse=True)
    return picks[: max(1, int(limit))]


def last_generated_at(c) -> str | None:
    row = c.execute("SELECT MAX(created_at) FROM predictions WHERE model_version=?", (MODEL_VERSION,)).fetchone()
    return row[0] if row and row[0] else None


# ------------------------------------------------------------------ grading
def _to_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _winner_from_status(status: Any) -> str | None:
    """Extract the winner from ESPN tennis status like 'Final · Aneta Kucmova'."""
    text = str(status or "").strip()
    if not text.lower().startswith("final"):
        return None
    tail = text[5:].strip()
    tail = re.sub(r"^[^0-9A-Za-z\u00C0-\u024F]+", "", tail).strip()
    return tail or None


def find_result_event(pick_event: dict[str, Any], result_events: Iterable[dict[str, Any]],
                      max_hours: float = 18.0) -> dict[str, Any] | None:
    """Match a pick's event to a final result by teams/players and kickoff time."""
    sport = pick_event.get("sport")
    home, away = pick_event.get("home"), pick_event.get("away")
    if not home or not away:
        return None
    try:
        kickoff = parse_time(pick_event.get("commence_time"))
    except (ValueError, TypeError):
        return None
    best: dict[str, Any] | None = None
    best_score = 0.0
    for cand in result_events:
        if cand.get("sport") != sport:
            continue
        if cand.get("id") == pick_event.get("id"):
            return cand
        try:
            cand_kickoff = parse_time(cand.get("commence_time"))
        except (ValueError, TypeError):
            continue
        if abs((cand_kickoff - kickoff).total_seconds()) > max_hours * 3600:
            continue
        sh = _name_similarity(home, cand.get("home"))
        sa = _name_similarity(away, cand.get("away"))
        if sh < 0.72 or sa < 0.72:
            continue
        score = sh + sa
        if score > best_score:
            best, best_score = cand, score
    return best


def grade_pick(sport: str, market: str, side: str | None, line: Any,
               result_event: dict[str, Any]) -> str | None:
    """Grade a pick: win/loss/push, or None when the result is not usable."""
    if not side:
        return None
    market = str(market or "").lower()
    if market == "h2h":
        if sport == "tennis":
            winner = _winner_from_status(result_event.get("status"))
            if not winner:
                return None
            sh = _name_similarity(winner, result_event.get("home"))
            sa = _name_similarity(winner, result_event.get("away"))
            if sh < 0.72 and sa < 0.72:
                return None
            winning_side = "home" if sh >= sa else "away"
            return "win" if side == winning_side else "loss"
        home_score, away_score = _to_int(result_event.get("home_score")), _to_int(result_event.get("away_score"))
        if home_score is None or away_score is None:
            return None
        if home_score > away_score:
            winning_side = "home"
        elif away_score > home_score:
            winning_side = "away"
        else:
            winning_side = "draw"
        return "win" if side == winning_side else "loss"
    if market in {"over_under", "totals"}:
        home_score, away_score = _to_int(result_event.get("home_score")), _to_int(result_event.get("away_score"))
        if home_score is None or away_score is None or line is None:
            return None
        total = home_score + away_score
        line_value = float(line)
        if abs(total - line_value) < 1e-9:
            return "push"
        winning_side = "over" if total > line_value else "under"
        return "win" if side == winning_side else "loss"
    return None


def settle_predictions(c, *, now: datetime | None = None, unresolved_after_hours: float = 12.0) -> dict[str, int]:
    """Grade open picks whose result is known; expire ones that stay unresolved."""
    now_dt = now or utcnow()
    now_iso = now_dt.astimezone(timezone.utc).isoformat()
    counts = {"win": 0, "loss": 0, "push": 0, "void": 0, "unresolved": 0, "still_open": 0, "settled": 0}
    open_rows = c.execute("SELECT * FROM predictions WHERE status='open' AND model_version=?", (MODEL_VERSION,)).fetchall()
    if not open_rows:
        return counts
    finals: dict[str, list[dict[str, Any]]] = {}
    for row in c.execute("SELECT * FROM events WHERE status LIKE 'Final%'"):
        ev = dict(row)
        finals.setdefault(str(ev.get("sport")), []).append(ev)

    for row in open_rows:
        try:
            meta = json.loads(row["source_json"] or "{}")
        except (TypeError, ValueError):
            meta = {}
        ev_row = c.execute("SELECT * FROM events WHERE id=?", (row["event_id"],)).fetchone()
        ev_dict = dict(ev_row) if ev_row else {}
        pick_event = {
            **ev_dict,
            "sport": row["sport"],
            "home": meta.get("home") or ev_dict.get("home"),
            "away": meta.get("away") or ev_dict.get("away"),
            "commence_time": meta.get("commence_time") or ev_dict.get("commence_time"),
        }
        result_event = None
        if str(ev_dict.get("status") or "").lower().startswith("final"):
            result_event = ev_dict
        else:
            result_event = find_result_event(pick_event, finals.get(str(row["sport"]), []))
        if result_event:
            result = grade_pick(row["sport"], row["market"], meta.get("side"), meta.get("market_line"), result_event)
            if result:
                c.execute("UPDATE predictions SET status='settled', result=?, settled_at=? WHERE id=? AND status='open'",
                          (result, now_iso, row["id"]))
                counts[result] += 1
                counts["settled"] += 1
                continue
        status_text = str(ev_dict.get("status") or "").lower()
        if any(word in status_text for word in ("postpon", "cancel", "abandon")):
            c.execute("UPDATE predictions SET status='settled', result='void', settled_at=? WHERE id=? AND status='open'",
                      (now_iso, row["id"]))
            counts["void"] += 1
            counts["settled"] += 1
            continue
        try:
            kickoff = parse_time(pick_event.get("commence_time"))
        except (ValueError, TypeError):
            kickoff = now_dt
        if now_dt > kickoff + timedelta(hours=float(unresolved_after_hours)):
            c.execute("UPDATE predictions SET status='unresolved' WHERE id=? AND status='open'", (row["id"],))
            counts["unresolved"] += 1
        else:
            counts["still_open"] += 1
    return counts


def prediction_stats(c) -> dict[str, Any]:
    rows = c.execute("SELECT odds, result, status FROM predictions WHERE model_version=?", (MODEL_VERSION,)).fetchall()
    wins = losses = pushes = voids = open_count = unresolved = 0
    profit = 0.0
    for row in rows:
        result = row["result"]
        if result == "win":
            wins += 1
            profit += float(row["odds"] or 0) - 1.0
        elif result == "loss":
            losses += 1
            profit -= 1.0
        elif result == "push":
            pushes += 1
        elif result == "void":
            voids += 1
        elif row["status"] == "open":
            open_count += 1
        elif row["status"] == "unresolved":
            unresolved += 1
    decided = wins + losses
    return {
        "open": open_count,
        "settled": wins + losses + pushes + voids,
        "decided": decided,
        "wins": wins, "losses": losses, "pushes": pushes, "voids": voids,
        "unresolved": unresolved,
        "hit_rate": round(wins / decided, 4) if decided else None,
        "profit_units": round(profit, 4),
        "roi": round(profit / decided, 4) if decided else None,
        "staked_units": decided,
    }


# ---------------------------------------------------------------- orchestration
def generate_and_store(
    *,
    now: datetime | None = None,
    sport: str | None = None,
    min_ev: float = 0.03,
    min_books: int = 4,
    max_age_hours: float = 18.0,
    min_lead_minutes: float = 5.0,
    max_hours_ahead: float = 48.0,
    min_probability: float = 0.12,
    limit: int = 80,
) -> dict[str, Any]:
    """Compute consensus picks from the DB, settle old picks and persist new ones."""
    now_dt = now or utcnow()
    with connect() as c:
        settled = settle_predictions(c, now=now_dt)
        events = [dict(r) for r in c.execute(
            "SELECT id,sport,competition,home,away,commence_time,status,source FROM events")]
        if sport:
            events = [e for e in events if e["sport"] == sport]
        candidate_ids = {e["id"] for e in events if e["sport"] in REQUIRED_SIDES["h2h"]
                         and _is_prematch(e, now_dt, min_lead_minutes, max_hours_ahead)}
        quotes: list[dict[str, Any]] = []
        if candidate_ids:
            for row in c.execute(
                    "SELECT id,event_id,bookmaker,bookmaker_key,market,market_line,outcome,"
                    "decimal_odds,captured_at,price_updated_at,source FROM odds_quotes"):
                q = dict(row)
                if q["event_id"] in candidate_ids:
                    quotes.append(q)
        picks = consensus_picks(
            events, quotes, now=now_dt, min_ev=min_ev, min_books=min_books,
            max_age_hours=max_age_hours, min_lead_minutes=min_lead_minutes,
            max_hours_ahead=max_hours_ahead, min_probability=min_probability, limit=limit,
        )
        persisted = persist_picks(c, picks, now=now_dt)
        stats = prediction_stats(c)
        return {
            "computed": len(picks),
            "inserted": persisted["inserted"],
            "skipped_duplicate": persisted["skipped_duplicate"],
            "picks": picks,
            "stats": stats,
            "settled": settled,
            "model": MODEL_VERSION,
            "research_only": True,
            "note": RESEARCH_NOTE,
            "min_ev": min_ev,
            "min_books": min_books,
            "generated_at": now_dt.astimezone(timezone.utc).isoformat(),
        }
