from datetime import datetime, timedelta, timezone

import pytest

from oddsintel import predictions as pred
from oddsintel import store
from oddsintel.providers.oddsrelay import OddsRelayClient

UTC = timezone.utc


def test_flatten_canonicalises_bookmaker_spellings():
    payload = {
        "data": [{
            "id": "e1", "sport_key": "soccer_epl", "sport_title": "Premier League",
            "commence_time": "2026-12-29T23:00:00Z", "home_team": "Home United", "away_team": "Away City",
            "bookmakers": [
                {"key": "book_a", "title": "Book A", "markets": [{"key": "h2h", "outcomes": [
                    {"name": "Home", "price": 2.0, "side": "home"},
                    {"name": "Draw", "price": 3.4, "side": "draw"},
                    {"name": "Away", "price": 3.8, "side": "away"},
                ]}]},
                {"key": "book_b", "title": "Book B", "markets": [{"key": "h2h", "outcomes": [
                    {"name": "Home United FC", "price": 2.05},
                    {"name": "Draw", "price": 3.3},
                    {"name": "Away City", "price": 3.9},
                ]}]},
                {"key": "book_c", "title": "Book C", "markets": [{"key": "over_under", "outcomes": [
                    {"name": "Over 2.5 Goals", "price": 1.9, "side": "over", "point": 2.5},
                    {"name": "Under 2.5 Goals", "price": 1.95, "side": "under", "point": 2.5},
                ]}]},
            ],
        }],
    }
    rows = OddsRelayClient.flatten_raw_board(payload, sport="soccer")
    h2h = [r for r in rows if r["market"] == "h2h"]
    assert len(h2h) == 6
    # "Home" and "Home United FC" both canonicalise to the event's home team.
    assert {r["outcome"] for r in h2h if r["bookmaker_key"] == "book_a"} == {"Home United", "Draw", "Away City"}
    assert {r["outcome"] for r in h2h if r["bookmaker_key"] == "book_b"} == {"Home United", "Draw", "Away City"}
    ou = [r for r in rows if r["market"] == "over_under"]
    assert {r["outcome"] for r in ou} == {"Over 2.5", "Under 2.5"}
    assert all(r["sport"] == "football" for r in rows)


def test_flatten_still_accepts_outcomes_without_side():
    # Backwards-compatible with the earlier smoke test payload (no side fields).
    payload = {"data": [{"id": "e1", "sport_key": "soccer_epl", "commence_time": "2026-12-29T18:00:00Z",
                         "home_team": "A", "away_team": "B",
                         "bookmakers": [{"key": "bk", "title": "Book", "markets": [{"key": "h2h", "outcomes": [
                             {"name": "A", "price": 2.1}, {"name": "Draw", "price": 3.2}, {"name": "B", "price": 3.4},
                         ]}]}]}]}
    rows = OddsRelayClient.flatten_raw_board(payload, sport="soccer")
    assert len(rows) == 3
    assert rows[0]["decimal_odds"] == 2.1
    assert rows[0]["outcome"] == "A"


def _event(home="Home FC", away="Away FC", kickoff=None):
    now = datetime(2026, 12, 29, 21, 0, tzinfo=UTC)
    return {
        "id": "oddsrelay:e1", "sport": "football", "competition": "Test League",
        "home": home, "away": away, "commence_time": (kickoff or now + timedelta(hours=2)).isoformat(),
        "status": "scheduled", "source": "OddsRelay",
    }


def _quotes(ev, now):
    rows = []
    for book, key, h, d, a in (
        ("Book A", "a", 1.95, 3.9, 3.9), ("Book B", "b", 1.95, 3.9, 3.9),
        ("Book C", "c", 1.95, 3.9, 3.9), ("Book D", "d", 2.20, 3.65, 3.40),
    ):
        for outcome, price in ((ev["home"], h), ("Draw", d), (ev["away"], a)):
            rows.append({"id": len(rows) + 1, "event_id": ev["id"], "bookmaker": book, "bookmaker_key": key,
                         "market": "h2h", "market_line": None, "outcome": outcome,
                         "decimal_odds": price, "captured_at": now.isoformat()})
    return rows


def test_consensus_picks_finds_line_shopping_value():
    now = datetime(2026, 12, 29, 21, 0, tzinfo=UTC)
    ev = _event()
    picks = pred.consensus_picks([ev], _quotes(ev, now), now=now, min_ev=0.03, min_books=4)
    assert len(picks) == 1
    p = picks[0]
    assert p["side"] == "home" and p["selection"] == "Home FC"
    assert p["bookmaker"] == "Book D"
    assert p["odds"] == 2.20
    assert p["model_probability"] == pytest.approx(0.5)
    assert p["expected_value"] == pytest.approx(0.10, abs=1e-6)
    assert p["book_count"] == 4


def test_consensus_ignores_incomplete_books_and_inplay_events():
    now = datetime(2026, 12, 29, 21, 0, tzinfo=UTC)
    ev = _event()
    quotes = _quotes(ev, now)
    # Remove Book D's draw: it becomes an incomplete 3-way market and must not be used.
    quotes = [q for q in quotes if not (q["bookmaker_key"] == "d" and q["outcome"] == "Draw")]
    # With only 3 complete books and min_books=4 there is no usable consensus.
    assert pred.consensus_picks([ev], quotes, now=now, min_ev=0.0, min_books=4) == []
    # An event that already kicked off is never picked (no in-play "value" from stale pre-match odds).
    started = _event(kickoff=now - timedelta(minutes=10))
    assert pred.consensus_picks([started], _quotes(started, now), now=now, min_ev=0.0, min_books=3) == []


def test_grade_pick_rules():
    football_final = {"sport": "football", "status": "Final", "home_score": 2, "away_score": 1}
    assert pred.grade_pick("football", "h2h", "home", None, football_final) == "win"
    assert pred.grade_pick("football", "h2h", "draw", None, football_final) == "loss"
    assert pred.grade_pick("football", "over_under", "over", 2.5, football_final) == "win"
    assert pred.grade_pick("football", "over_under", "under", 2.5, football_final) == "loss"
    push = {"sport": "football", "status": "Final", "home_score": 2, "away_score": 1}
    assert pred.grade_pick("football", "over_under", "over", 3.0, push) == "push"
    tennis_final = {"sport": "tennis", "status": "Final · Away Player", "home": "Home Player",
                    "away": "Away Player", "home_score": None, "away_score": None}
    assert pred.grade_pick("tennis", "h2h", "away", None, tennis_final) == "win"
    assert pred.grade_pick("tennis", "h2h", "home", None, tennis_final) == "loss"
    assert pred.grade_pick("football", "h2h", "home", None, {"status": "Live"}) is None


def _seed_db(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "test.db")
    store.init_db()
    return store.connect()


def test_picks_persist_dedupe_and_settle_against_free_results(tmp_path, monkeypatch):
    now = datetime(2026, 12, 29, 21, 0, tzinfo=UTC)
    ev = _event()
    with _seed_db(tmp_path, monkeypatch) as c:
        c.execute("""INSERT INTO events(id,sport,competition,home,away,commence_time,status,source,updated_at)
                     VALUES(?,?,?,?,?,?,?,?,?)""",
                  (ev["id"], ev["sport"], ev["competition"], ev["home"], ev["away"], ev["commence_time"],
                   "scheduled", "OddsRelay", now.isoformat()))
        for q in _quotes(ev, now):
            c.execute("""INSERT INTO odds_quotes(event_id,bookmaker,bookmaker_key,market,market_line,outcome,
                         decimal_odds,captured_at,price_updated_at,region,source) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                      (q["event_id"], q["bookmaker"], q["bookmaker_key"], q["market"], q["market_line"],
                       q["outcome"], q["decimal_odds"], q["captured_at"], q["captured_at"], "tz", "OddsRelay"))

    first = pred.generate_and_store(now=now, min_ev=0.03, min_books=4)
    assert first["computed"] == 1 and first["inserted"] == 1
    assert first["stats"]["open"] == 1
    again = pred.generate_and_store(now=now + timedelta(minutes=5), min_ev=0.03, min_books=4)
    assert again["inserted"] == 0 and again["skipped_duplicate"] == 1
    assert again["stats"]["open"] == 1

    # ESPN's free feed reports the result; the OddsRelay event itself never carries a score.
    with store.connect() as c:
        c.execute("""INSERT INTO events(id,sport,competition,home,away,commence_time,status,home_score,away_score,source,updated_at)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                  ("espn:football:1", "football", "Test League", "Home FC", "Away FC",
                   ev["commence_time"], "Final", 2, 0, "ESPN", now.isoformat()))
        counts = pred.settle_predictions(c, now=now + timedelta(hours=3))
        stats = pred.prediction_stats(c)
    assert counts["win"] == 1 and counts["settled"] == 1
    assert stats["wins"] == 1 and stats["losses"] == 0
    assert stats["hit_rate"] == 1.0
    assert stats["roi"] == pytest.approx(1.2)  # 2.20 winner: +1.20 units on a 1-unit stake
