"""Probability, market-margin, and validation mathematics."""
from __future__ import annotations
import math
from collections.abc import Sequence

EPS = 1e-12

def clamp_probability(p: float) -> float:
    return min(1.0 - EPS, max(EPS, float(p)))

def implied_probability(decimal_odds: float) -> float:
    if decimal_odds <= 1.0:
        raise ValueError("Decimal odds must be > 1.")
    return 1.0 / decimal_odds

def devig_probabilities(decimal_odds: Sequence[float]) -> list[float]:
    """Proportional de-vig: normalise 1/odds across a complete market."""
    raw = [implied_probability(o) for o in decimal_odds]
    total = sum(raw)
    if total <= 0:
        raise ValueError("Market has no implied probability mass.")
    return [p / total for p in raw]

def overround(decimal_odds: Sequence[float]) -> float:
    return sum(implied_probability(o) for o in decimal_odds) - 1.0

def expected_value(probability: float, decimal_odds: float) -> float:
    if not 0 <= probability <= 1 or decimal_odds <= 1:
        raise ValueError("Invalid probability or decimal odds.")
    return probability * decimal_odds - 1.0

def poisson_pmf(k: int, lam: float) -> float:
    if k < 0 or lam < 0:
        return 0.0
    if lam == 0:
        return 1.0 if k == 0 else 0.0
    return math.exp(-lam + k * math.log(lam) - math.lgamma(k + 1))

def normal_cdf(x: float, mean: float = 0.0, sd: float = 1.0) -> float:
    if sd <= 0:
        raise ValueError("Standard deviation must be positive.")
    z = (x - mean) / (sd * math.sqrt(2.0))
    return 0.5 * (1.0 + math.erf(z))

def brier_score(probabilities: Sequence[float], outcomes: Sequence[int]) -> float:
    if len(probabilities) != len(outcomes) or not probabilities:
        raise ValueError("Need equal non-empty probability and outcome sequences.")
    return sum((p - y) ** 2 for p, y in zip(probabilities, outcomes)) / len(probabilities)

def log_loss(probabilities: Sequence[float], outcomes: Sequence[int]) -> float:
    if len(probabilities) != len(outcomes) or not probabilities:
        raise ValueError("Need equal non-empty probability and outcome sequences.")
    return -sum(y * math.log(clamp_probability(p)) + (1-y) * math.log(1-clamp_probability(p)) for p, y in zip(probabilities, outcomes)) / len(probabilities)

def expected_calibration_error(probabilities: Sequence[float], outcomes: Sequence[int], bins: int = 10) -> float:
    """Weighted absolute gap between forecast probability and observed frequency."""
    if len(probabilities) != len(outcomes) or not probabilities or bins < 1:
        raise ValueError("Invalid calibration inputs.")
    n = len(probabilities)
    total = 0.0
    for i in range(bins):
        lo, hi = i / bins, (i + 1) / bins
        idx = [j for j, p in enumerate(probabilities) if lo <= p < hi or (i == bins - 1 and p == 1.0)]
        if idx:
            avg_p = sum(probabilities[j] for j in idx) / len(idx)
            avg_y = sum(outcomes[j] for j in idx) / len(idx)
            total += len(idx) / n * abs(avg_p - avg_y)
    return total

def wilson_interval(wins: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for a binomial rate."""
    if n <= 0 or wins < 0 or wins > n:
        raise ValueError("Require 0 <= wins <= n and n > 0.")
    p = wins / n
    den = 1 + z*z/n
    center = (p + z*z/(2*n)) / den
    margin = z * math.sqrt((p*(1-p)/n) + z*z/(4*n*n)) / den
    return max(0.0, center-margin), min(1.0, center+margin)

def roi_from_flat_stakes(odds: Sequence[float], outcomes: Sequence[str]) -> float:
    """Net return / total stakes for 1-unit stakes; pushes/voids return stake."""
    if len(odds) != len(outcomes) or not odds:
        raise ValueError("Need equal non-empty odds and outcomes.")
    profit = 0.0
    stakes = 0.0
    for price, result in zip(odds, outcomes):
        if price <= 1:
            raise ValueError("Odds must be > 1.")
        if result == "win":
            profit += price - 1.0
            stakes += 1.0
        elif result == "loss":
            profit -= 1.0
            stakes += 1.0
        elif result in ("push", "void"):
            continue
        else:
            raise ValueError(f"Unknown result: {result}")
    if stakes == 0:
        raise ValueError("No settled non-void stakes.")
    return profit / stakes
