"""Tipster benchmarking: grade selections separately from accumulator slips."""
from __future__ import annotations
from collections import defaultdict
from dataclasses import dataclass
from typing import Iterable
from .domain import TipsterPick
from .mathx import wilson_interval, roi_from_flat_stakes

@dataclass(frozen=True)
class TipsterPerformance:
    source_name: str
    sport: str
    market: str
    market_line: float | None
    settled_picks: int
    wins: int
    losses: int
    pushes: int
    voids: int
    hit_rate: float
    hit_rate_95_ci: tuple[float,float]
    roi: float | None
    odds_available_pct: float

def evaluate_tipster(picks: Iterable[TipsterPick]) -> list[TipsterPerformance]:
    groups = defaultdict(list)
    for pick in picks:
        if pick.result is not None:
            groups[(pick.source_name,pick.sport,pick.market,pick.market_line)].append(pick)
    output=[]
    for (source,sport,market,market_line), rows in sorted(groups.items(), key=lambda item: (item[0][0], item[0][1], item[0][2], -1.0 if item[0][3] is None else item[0][3])):
        wins=sum(x.result=="win" for x in rows)
        losses=sum(x.result=="loss" for x in rows)
        pushes=sum(x.result=="push" for x in rows)
        voids=sum(x.result=="void" for x in rows)
        decisive=wins+losses
        prices=[x.quoted_odds for x in rows if x.result in ("win","loss") and x.quoted_odds is not None]
        priced_results=[x.result for x in rows if x.result in ("win","loss") and x.quoted_odds is not None]
        roi=roi_from_flat_stakes(prices,priced_results) if prices else None
        ci=wilson_interval(wins,decisive) if decisive else (0.0,1.0)
        output.append(TipsterPerformance(
            source_name=source,sport=sport,market=market,market_line=market_line,settled_picks=len(rows),
            wins=wins,losses=losses,pushes=pushes,voids=voids,
            hit_rate=wins/decisive if decisive else 0.0,hit_rate_95_ci=ci,roi=roi,
            odds_available_pct=sum(x.quoted_odds is not None for x in rows)/len(rows),
        ))
    return output
