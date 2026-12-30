"""Bookmaker market normalisation and price comparison helpers."""
from __future__ import annotations
from collections import defaultdict
from dataclasses import dataclass
from .domain import OddsQuote
from .mathx import devig_probabilities, overround

@dataclass(frozen=True)
class PricedOutcome:
    event_id: str
    bookmaker: str
    market: str
    market_line: float | None
    outcome: str
    decimal_odds: float
    raw_implied_probability: float
    devigged_market_probability: float
    market_overround: float
    captured_at: str

def _expected_outcomes(sport: str, market: str) -> int | None:
    key=market.casefold().strip()
    if key in {"1x2","three_way_result","match_result"}:
        return 3
    if key == "h2h":
        return 3 if sport == "football" else 2
    if key in {"moneyline","match_winner","btts","btts_yes_no","over_under","totals","spread","handicap","set_winner","first_set_winner"}:
        return 2
    return None

def compare_market_quotes(quotes: list[OddsQuote]) -> list[PricedOutcome]:
    """De-vig only complete bookmaker/event/market outcome sets.

    Outcome labels must already be canonicalised to a shared vocabulary. Never
    compare differently named markets merely because their labels look similar.
    """
    groups=defaultdict(list)
    for q in quotes:
        groups[(q.event_id,q.bookmaker,q.market,q.market_line,q.sport)].append(q)
    results=[]
    for (event_id,bookmaker,market,line,sport), items in groups.items():
        outcomes=[x.outcome.casefold().strip() for x in items]
        if len(set(outcomes)) != len(outcomes):
            continue
        expected = _expected_outcomes(sport, market)
        if expected is None or len(items) != expected:
            continue
        fair=devig_probabilities([x.decimal_odds for x in items])
        margin=overround([x.decimal_odds for x in items])
        for q,p in zip(items,fair):
            results.append(PricedOutcome(event_id,bookmaker,market,line,q.outcome,q.decimal_odds,1/q.decimal_odds,p,margin,q.captured_at.isoformat()))
    return results

def best_available_prices(quotes: list[OddsQuote]) -> dict[tuple[str,str,str], OddsQuote]:
    """Best decimal price per event/market/outcome across supplied bookmakers."""
    best={}
    for q in quotes:
        key=(q.event_id,q.market,str(q.market_line),q.outcome.casefold().strip())
        if key not in best or q.decimal_odds > best[key].decimal_odds:
            best[key]=q
    return best
