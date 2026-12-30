"""Model-ensemble uncertainty helpers."""
from __future__ import annotations
from math import sqrt
from collections.abc import Sequence

def quantile(values: Sequence[float], q: float) -> float:
    if not values or not 0 <= q <= 1:
        raise ValueError("Provide values and a quantile q in [0,1].")
    if any(not 0 <= float(x) <= 1 for x in values):
        raise ValueError("All probability samples must be in [0,1].")
    ordered=sorted(float(x) for x in values)
    position=(len(ordered)-1)*q
    low=int(position); high=min(low+1,len(ordered)-1)
    fraction=position-low
    return ordered[low]*(1-fraction)+ordered[high]*fraction

def conservative_probability_bound(bootstrap_probabilities: Sequence[float], *, lower_quantile: float = 0.05) -> float:
    """Lower empirical quantile across refitted/bootstrapped model probabilities.

    For a selection, use the same as-of-time feature snapshot and refit the model
    across historical bootstrap samples or posterior draws. Calibrate each draw
    using a calibration set separate from the final holdout before calling this.
    """
    if len(bootstrap_probabilities)<100:
        raise ValueError("At least 100 bootstrap/posterior probability draws are required.")
    return quantile(bootstrap_probabilities,lower_quantile)

def sample_standard_deviation(values: Sequence[float]) -> float:
    if len(values)<2:
        raise ValueError("At least two draws are required.")
    mean=sum(values)/len(values)
    return sqrt(sum((x-mean)**2 for x in values)/(len(values)-1))
