"""Chronological evaluation and fail-closed model certification."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime
from math import log, sqrt
from typing import Sequence
from .domain import ValidationReport
from .mathx import brier_score, log_loss, expected_calibration_error, roi_from_flat_stakes

@dataclass(frozen=True)
class SettledPrediction:
    predicted_at: datetime
    event_start: datetime
    probability: float
    market_probability: float
    outcome: int
    decimal_odds: float
    sport: str
    market: str
    closing_odds: float | None = None

    def __post_init__(self):
        if self.predicted_at.tzinfo is None or self.event_start.tzinfo is None:
            raise ValueError("Prediction timestamps must be timezone-aware.")
        if self.predicted_at >= self.event_start:
            raise ValueError("Prediction must be timestamped before event start; leakage rejected.")
        if not 0 <= self.probability <= 1 or not 0 <= self.market_probability <= 1:
            raise ValueError("Probabilities must be in [0, 1].")
        if self.outcome not in (0,1) or self.decimal_odds <= 1:
            raise ValueError("Invalid outcome or odds.")
        if self.closing_odds is not None and self.closing_odds <= 1:
            raise ValueError("closing_odds must be > 1 when provided.")

def _mean_ci_lower(values: list[float], z: float = 1.96) -> float | None:
    if len(values) < 2:
        return None
    mean=sum(values)/len(values)
    variance=sum((x-mean)**2 for x in values)/(len(values)-1)
    standard_error=sqrt(variance/len(values))
    return mean-z*standard_error

def evaluate_predictions(records: Sequence[SettledPrediction], *, min_n: int = 300,
                         max_ece: float = 0.05, bins: int = 10,
                         require_positive_roi_ci: bool = True,
                         require_positive_clv: bool = True) -> ValidationReport:
    """Evaluate a single sport/market segment.

    The default gate is intentionally strict: adequate sample, calibration,
    better Brier score than market, positive ROI lower 95% normal-approximation
    bound, and positive CLV lower bound based on the same exact market/line.
    CLV must not be computed from a different line or an unmatched market.
    """
    if not records:
        raise ValueError("No settled prediction records supplied.")
    sport_set = {r.sport for r in records}
    market_set = {r.market for r in records}
    if len(sport_set) != 1 or len(market_set) != 1:
        raise ValueError("Evaluate one sport/market segment at a time; avoid pooled misleading metrics.")
    p = [r.probability for r in records]
    m = [r.market_probability for r in records]
    y = [r.outcome for r in records]
    outcomes = ["win" if r.outcome == 1 else "loss" for r in records]
    odds = [r.decimal_odds for r in records]
    returns = [(r.decimal_odds-1.0) if r.outcome == 1 else -1.0 for r in records]
    brier_m = brier_score(p,y)
    brier_market = brier_score(m,y)
    ece = expected_calibration_error(p,y,bins=bins)
    roi = roi_from_flat_stakes(odds,outcomes)
    roi_ci_lower = _mean_ci_lower(returns)
    clv_values = [log(r.decimal_odds/r.closing_odds) for r in records if r.closing_odds is not None]
    clv_mean = sum(clv_values)/len(clv_values) if clv_values else None
    clv_ci_lower = _mean_ci_lower(clv_values)
    reasons = []
    if len(records) < min_n:
        reasons.append(f"insufficient_sample:{len(records)}<{min_n}")
    if ece > max_ece:
        reasons.append(f"calibration_error_too_high:{ece:.4f}>{max_ece:.4f}")
    if brier_m >= brier_market:
        reasons.append("model_does_not_beat_de_vigged_market_brier_baseline")
    if require_positive_roi_ci and (roi_ci_lower is None or roi_ci_lower <= 0):
        reasons.append("positive_roi_not_established_at_approx_95pct_lower_bound")
    if require_positive_clv:
        if len(clv_values) < min_n:
            reasons.append(f"insufficient_clv_sample:{len(clv_values)}<{min_n}")
        elif clv_ci_lower is None or clv_ci_lower <= 0:
            reasons.append("positive_clv_not_established_at_approx_95pct_lower_bound")
    passed = not reasons
    return ValidationReport(
        sport=next(iter(sport_set)), market=next(iter(market_set)), n=len(records),
        brier_model=brier_m, brier_market=brier_market, log_loss_model=log_loss(p,y),
        expected_calibration_error=ece, hit_rate=sum(y)/len(y), roi=roi,
        roi_ci_lower_95=roi_ci_lower, clv_mean_log=clv_mean,
        clv_ci_lower_95=clv_ci_lower, clv_n=len(clv_values),
        passed=passed, reasons=tuple(reasons),
    )

def chronological_split(rows: Sequence[dict], *, timestamp_key: str = "predicted_at", train_fraction: float = 0.70) -> tuple[list[dict],list[dict]]:
    """A time-ordered split; never random-shuffle time series sports data."""
    if not 0.5 <= train_fraction < 1.0:
        raise ValueError("train_fraction must be >=0.5 and <1")
    ordered = sorted(rows, key=lambda x: x[timestamp_key])
    if len(ordered) < 2:
        raise ValueError("At least two rows needed for a chronological split.")
    cut = max(1, min(len(ordered)-1, int(len(ordered)*train_fraction)))
    return ordered[:cut], ordered[cut:]
