"""Basketball baseline using pace-adjusted offensive/defensive ratings."""
from __future__ import annotations
from dataclasses import dataclass
from math import isfinite
from ..domain import ProbabilitySet
from ..mathx import normal_cdf

MODEL_NAME = "Pace-adjusted Ratings Normal"
MODEL_VERSION = "0.1.0"

@dataclass(frozen=True)
class TeamRating:
    offensive_rating: float  # points scored per 100 possessions
    defensive_rating: float  # points conceded per 100 possessions
    pace: float  # possessions per game

    def __post_init__(self) -> None:
        if any(not isfinite(x) or x <= 0 for x in (self.offensive_rating, self.defensive_rating, self.pace)):
            raise ValueError("Ratings and pace must be finite and positive.")

def predict_game(home: TeamRating, away: TeamRating, *, league_average_rating: float = 115.0,
                 home_advantage_points: float = 1.5, margin_sd: float = 12.0,
                 total_sd: float = 18.0, total_line: float | None = None) -> ProbabilitySet:
    """Estimate expected score using opponent-adjusted ratings.

    SD parameters are explicit because they must be fitted from historical
    residuals by league/season. Defaults are illustrative starting values only.
    """
    if league_average_rating <= 0 or margin_sd <= 0 or total_sd <= 0:
        raise ValueError("League average and standard deviations must be positive.")
    possessions = (home.pace + away.pace) / 2.0
    home_rating = league_average_rating + (home.offensive_rating-league_average_rating) + (away.defensive_rating-league_average_rating)
    away_rating = league_average_rating + (away.offensive_rating-league_average_rating) + (home.defensive_rating-league_average_rating)
    home_points = possessions * home_rating / 100.0 + home_advantage_points / 2.0
    away_points = possessions * away_rating / 100.0 - home_advantage_points / 2.0
    margin = home_points - away_points
    total = home_points + away_points
    p_home = 1.0 - normal_cdf(0.0, mean=margin, sd=margin_sd)  # P(home margin > 0)
    p_away = 1.0 - p_home
    probs = {"home_win": p_home, "away_win": p_away}
    if total_line is not None:
        p_over = 1.0 - normal_cdf(total_line, mean=total, sd=total_sd)
        probs["over_total"] = p_over
        probs["under_total"] = 1.0 - p_over
    return ProbabilitySet(
        probabilities=probs, model_name=MODEL_NAME, model_version=MODEL_VERSION,
        diagnostics={"expected_possessions": possessions, "expected_home_points": home_points,
                     "expected_away_points": away_points, "expected_margin": margin,
                     "expected_total": total, "margin_sd": margin_sd, "total_sd": total_sd},
    )
