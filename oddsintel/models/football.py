"""Transparent football baseline: independent Poisson score model.

Expected goals are supplied as pre-match estimates by the feature pipeline. This
module deliberately does not pretend that xG inputs can be inferred from names.
"""
from __future__ import annotations
from math import isfinite
from ..domain import ProbabilitySet
from ..mathx import poisson_pmf

MODEL_NAME = "Independent Poisson Goals"
MODEL_VERSION = "0.1.0"

def _dc_tau(home_goals: int, away_goals: int, lam_home: float, lam_away: float, rho: float) -> float:
    # Dixon-Coles low-score correction. It must be estimated on the training set;
    # rho=0 is the safe default until that estimation has been done.
    if home_goals == 0 and away_goals == 0:
        return 1.0 - lam_home * lam_away * rho
    if home_goals == 0 and away_goals == 1:
        return 1.0 + lam_home * rho
    if home_goals == 1 and away_goals == 0:
        return 1.0 + lam_away * rho
    if home_goals == 1 and away_goals == 1:
        return 1.0 - rho
    return 1.0

def predict_score_markets(lam_home: float, lam_away: float, *, max_goals: int = 12, rho: float = 0.0) -> ProbabilitySet:
    if not (isfinite(lam_home) and isfinite(lam_away)) or lam_home <= 0 or lam_away <= 0:
        raise ValueError("Expected goals must be finite and positive.")
    if not -0.2 <= rho <= 0.2:
        raise ValueError("rho outside conservative supported bounds; estimate it from training data.")
    grid: list[tuple[int,int,float]] = []
    for h in range(max_goals + 1):
        for a in range(max_goals + 1):
            p = poisson_pmf(h, lam_home) * poisson_pmf(a, lam_away) * _dc_tau(h, a, lam_home, lam_away, rho)
            if p < 0:
                raise ValueError("Dixon-Coles correction produced a negative cell probability.")
            grid.append((h,a,p))
    mass = sum(cell[2] for cell in grid)
    if mass <= 0:
        raise ValueError("Score grid has no probability mass.")
    grid = [(h,a,p/mass) for h,a,p in grid]
    home = sum(p for h,a,p in grid if h>a)
    draw = sum(p for h,a,p in grid if h==a)
    away = sum(p for h,a,p in grid if h<a)
    btts = sum(p for h,a,p in grid if h>0 and a>0)
    over15 = sum(p for h,a,p in grid if h+a>=2)
    over25 = sum(p for h,a,p in grid if h+a>=3)
    over35 = sum(p for h,a,p in grid if h+a>=4)
    return ProbabilitySet(
        probabilities={
            "home_win": home, "draw": draw, "away_win": away,
            "btts_yes": btts, "btts_no": 1-btts,
            "over_1_5": over15, "under_1_5": 1-over15,
            "over_2_5": over25, "under_2_5": 1-over25,
            "over_3_5": over35, "under_3_5": 1-over35,
        },
        model_name=MODEL_NAME, model_version=MODEL_VERSION,
        diagnostics={"lambda_home": lam_home, "lambda_away": lam_away, "rho": rho, "grid_max_goals": max_goals},
    )

def expected_goals_from_xg(home_xg_for: float, home_xg_against: float, away_xg_for: float, away_xg_against: float, *, home_advantage: float = 1.06) -> tuple[float,float]:
    """Geometric blend of team's attack and opponent defence rates.

    Inputs must be pre-match, time-correct, competition-adjusted xG per 90 values.
    Home advantage is a multiplicative factor estimated per competition/season.
    """
    vals = (home_xg_for, home_xg_against, away_xg_for, away_xg_against, home_advantage)
    if any(not isfinite(v) or v <= 0 for v in vals):
        raise ValueError("All xG rates and home_advantage must be finite and positive.")
    home = (home_xg_for * away_xg_against) ** 0.5 * home_advantage
    away = (away_xg_for * home_xg_against) ** 0.5
    return home, away
