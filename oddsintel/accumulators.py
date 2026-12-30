"""Target-odds accumulator construction with explicit publication gates.

The builder never invents legs to hit a target. It only considers candidates
whose inputs have already passed data-quality and model-validation gates.
"""
from __future__ import annotations
from datetime import datetime, timedelta
from math import prod
from typing import Iterable, Literal
from datetime import date, time
from zoneinfo import ZoneInfo
from .domain import SelectionCandidate, Accumulator

TARGETS = {1.5: "daily", 2.5: "daily", 5.0: "daily", 10.0: "weekly", 20.0: "weekly", 100.0: "weekly"}

def daily_window(day: date, timezone_name: str = "Africa/Dar_es_Salaam") -> tuple[datetime, datetime]:
    """Return a local calendar-day window as aware datetimes."""
    tz = ZoneInfo(timezone_name)
    start = datetime.combine(day, time.min, tzinfo=tz)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=tz)
    return start, end

def weekly_window(day: date, timezone_name: str = "Africa/Dar_es_Salaam") -> tuple[datetime, datetime]:
    """Return Monday 00:00 to next Monday 00:00 in the chosen timezone."""
    monday = day - timedelta(days=day.weekday())
    return daily_window(monday, timezone_name)[0], daily_window(monday + timedelta(days=6), timezone_name)[1]

def _validate_window(target_odds: float, start: datetime, end: datetime, period: str) -> None:
    if target_odds not in TARGETS:
        raise ValueError("Supported target odds are 1.5, 2.5, 5, 10, 20 and 100.")
    expected = TARGETS[target_odds]
    if period != expected:
        raise ValueError(f"Target {target_odds} is configured for {expected} slips.")
    if start.utcoffset() != end.utcoffset():
        # The current initial deployment uses Africa/Dar_es_Salaam (no DST).
        # Avoid silently constructing a variable-duration UTC window elsewhere.
        raise ValueError("Window start/end must have matching UTC offsets; build timezone-aware local calendar windows.")
    local_start = start
    local_end = end
    if period == "weekly":
        if local_start.weekday() != 0 or local_start.time().replace(tzinfo=None) != time.min:
            raise ValueError("Weekly accumulator window must start Monday at 00:00 local time.")
        if local_end.weekday() != 0 or local_end.time().replace(tzinfo=None) != time.min or (local_end.date()-local_start.date()).days != 7:
            raise ValueError("Weekly accumulator window must end the following Monday at 00:00 local time.")
    else:
        if local_end.date() - local_start.date() != timedelta(days=1) or local_start.time().replace(tzinfo=None) != time.min or local_end.time().replace(tzinfo=None) != time.min:
            raise ValueError("Daily accumulator window must be one local calendar day, midnight to midnight.")

def _candidate_reasons(c: SelectionCandidate, now: datetime, *, max_odds_age: timedelta,
                       minimum_ev: float, minimum_edge: float) -> list[str]:
    reasons: list[str] = []
    if not c.calibrated_model:
        reasons.append("model_not_certified")
    if not c.data_quality_pass:
        reasons.append("data_quality_failed")
    if c.commence_time <= now:
        reasons.append("event_started_or_finished")
    if now - c.price_updated_at > max_odds_age:
        reasons.append("bookmaker_price_stale")
    if c.captured_at > now or c.price_updated_at > now:
        reasons.append("quote_timestamp_in_future")
    if c.price_updated_at > c.captured_at:
        reasons.append("price_update_after_capture")
    if c.captured_at > c.commence_time or c.price_updated_at > c.commence_time:
        reasons.append("quote_after_kickoff")
    if c.model_probability_lower is None:
        reasons.append("conservative_probability_bound_missing")
    elif c.conservative_expected_value is None or c.conservative_expected_value < minimum_ev:
        reasons.append("conservative_expected_value_below_threshold")
    if c.market_probability is None:
        reasons.append("market_probability_missing")
    elif c.conservative_edge is None or c.conservative_edge < minimum_edge:
        reasons.append("conservative_model_edge_below_threshold")
    return reasons

def build_accumulator(candidates: Iterable[SelectionCandidate], *, target_odds: float,
                      start: datetime, end: datetime, now: datetime,
                      period: Literal["daily", "weekly"] | None = None,
                      sport: str | None = None, odds_tolerance: float = 0.04,
                      minimum_ev: float = 0.01, minimum_edge: float = 0.01,
                      max_odds_age: timedelta = timedelta(minutes=15),
                      max_legs: int = 8, allow_multiple_legs_per_event: bool = False,
                      min_individual_probability: float = 0.0,
                      max_candidates: int = 60, beam_width: int = 2500, independence_assessed: bool = False, allow_publish: bool = False) -> Accumulator | None:
    """Find a high-quality combination near a target price.

    `start`, `end`, and `now` must be timezone-aware. For weekly targets pass
    the whole Monday-Sunday window in the desired publication timezone.
    Expected joint probability is a naive product; correlation is not estimated.
    """
    if any(x.tzinfo is None for x in (start, end, now)) or end <= start:
        raise ValueError("Use an increasing timezone-aware start/end window and aware now.")
    if target_odds <= 1 or not 0 < odds_tolerance < 0.5 or max_legs < 1:
        raise ValueError("Invalid target, tolerance or leg limit.")
    expected_period = TARGETS.get(float(target_odds))
    if expected_period is None:
        raise ValueError("Supported target odds are 1.5, 2.5, 5, 10, 20 and 100.")
    period = period or expected_period
    _validate_window(float(target_odds), start, end, period)

    source = list(candidates)
    valid: list[SelectionCandidate] = []
    for c in source:
        if c.commence_time < start or c.commence_time >= end:
            continue
        if sport and c.sport != sport:
            continue
        if c.model_probability < min_individual_probability:
            continue
        if _candidate_reasons(c, now, max_odds_age=max_odds_age,
                              minimum_ev=minimum_ev, minimum_edge=minimum_edge):
            continue
        valid.append(c)
    # Prefer higher EV and fresher quotes; cap search so runtime stays predictable.
    valid.sort(key=lambda c: (c.conservative_expected_value or -1.0, c.conservative_edge or -1.0, c.captured_at.timestamp()), reverse=True)
    valid = valid[:max_candidates]
    if not valid:
        return None

    lower, upper = target_odds * (1-odds_tolerance), target_odds * (1+odds_tolerance)
    # Bounded beam search avoids combinatorial explosion when a full week has
    # hundreds of eligible candidates. States hold (legs, odds product, p product).
    states: list[tuple[tuple[SelectionCandidate,...], float, float]] = [(tuple(), 1.0, 1.0)]
    best: tuple[float, float, tuple[SelectionCandidate,...]] | None = None
    for candidate in valid:
        expanded = list(states)
        for legs, price_so_far, probability_so_far in states:
            if len(legs) >= max_legs:
                continue
            if not allow_multiple_legs_per_event and any(x.event_id == candidate.event_id for x in legs):
                continue
            new_price = price_so_far * candidate.decimal_odds
            if new_price > upper:
                continue
            new_legs = legs + (candidate,)
            new_probability = probability_so_far * candidate.model_probability_lower
            expanded.append((new_legs, new_price, new_probability))
            if lower <= new_price <= upper:
                ev = new_probability * new_price - 1.0
                closeness = abs(new_price - target_odds) / target_odds
                score = ev - closeness * 0.10 - len(new_legs) * 1e-5
                if best is None or score > best[0]:
                    best = (score, ev, new_legs)
        # Keep the states that are most promising for the target. Preserve shorter
        # partial slips and high probability mass to avoid an EV-only beam collapse.
        def state_score(st):
            legs, price, probability = st
            closeness = abs(price - target_odds) / target_odds if price > 1 else 1.0
            return (probability * price - 1.0) - 0.10 * closeness - len(legs) * 1e-5
        unique = {}
        for st in expanded:
            legs, price, probability = st
            if not legs:
                key = ()
            else:
                key = tuple(sorted(c.event_id for c in legs))
            if key not in unique or state_score(st) > state_score(unique[key]):
                unique[key] = st
        states = sorted(unique.values(), key=state_score, reverse=True)[:beam_width]
    if best is None:
        return None

    combo = best[2]
    actual_odds = prod(c.decimal_odds for c in combo)
    joint_p = prod(c.model_probability_lower for c in combo)
    reasons: list[str] = []
    if any(not c.calibrated_model for c in combo):
        reasons.append("one_or_more_models_not_certified")
    if any(not c.data_quality_pass for c in combo):
        reasons.append("one_or_more_inputs_failed_quality_checks")
    if not independence_assessed:
        reasons.append("cross_leg_dependence_not_assessed")
    if not allow_publish:
        reasons.append("publication_not_enabled")
    publishable = allow_publish and independence_assessed and all(c.calibrated_model and c.data_quality_pass for c in combo)
    return Accumulator(
        target_odds=target_odds, actual_odds=actual_odds, period=period,
        start=start, end=end, legs=tuple(combo), naive_joint_probability=joint_p,
        naive_expected_value=joint_p * actual_odds - 1.0,
        independence_assumption="Product of leg probabilities assumes independent outcomes; shared-team, competition, weather and market dependencies are not modelled.",
        publishable=publishable, rejection_reasons=tuple(reasons),
    )

def configured_target_period(target_odds: float) -> str:
    try:
        return TARGETS[float(target_odds)]
    except KeyError as exc:
        raise ValueError("Supported target odds are 1.5, 2.5, 5, 10, 20 and 100.") from exc
