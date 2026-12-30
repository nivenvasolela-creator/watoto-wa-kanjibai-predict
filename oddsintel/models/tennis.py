"""Tennis baseline: Elo match probability with optional surface-specific deltas."""
from __future__ import annotations
from math import isfinite
from ..domain import ProbabilitySet

MODEL_NAME = "Surface-adjusted Elo"
MODEL_VERSION = "0.1.0"

def elo_probability(player_a_elo: float, player_b_elo: float, *, player_a_surface_delta: float = 0.0,
                    player_b_surface_delta: float = 0.0, scale: float = 400.0) -> float:
    vals = (player_a_elo, player_b_elo, player_a_surface_delta, player_b_surface_delta, scale)
    if any(not isfinite(v) for v in vals) or scale <= 0:
        raise ValueError("Elo inputs must be finite and scale positive.")
    difference = (player_a_elo + player_a_surface_delta) - (player_b_elo + player_b_surface_delta)
    exponent = max(-30.0, min(30.0, -difference / scale))
    return 1.0 / (1.0 + 10.0 ** exponent)

def _solve_set_probability(match_probability: float, best_of: int) -> float:
    """Invert iid-set series probability; only a rough model assumption."""
    if best_of not in (3,5):
        raise ValueError("best_of must be 3 or 5")
    wins_needed = best_of // 2 + 1
    def series(p: float) -> float:
        # Sum probabilities of all final score paths where A wins.
        from math import comb
        return sum(comb(wins_needed+k-1, k) * (p**wins_needed) * ((1-p)**k) for k in range(wins_needed))
    lo, hi = 0.0, 1.0
    for _ in range(70):
        mid = (lo+hi)/2
        if series(mid) < match_probability:
            lo = mid
        else:
            hi = mid
    return (lo+hi)/2

def predict_match(player_a_elo: float, player_b_elo: float, *, surface: str = "unknown",
                  player_a_surface_delta: float = 0.0, player_b_surface_delta: float = 0.0,
                  best_of: int = 3) -> ProbabilitySet:
    p_match = elo_probability(player_a_elo, player_b_elo,
                              player_a_surface_delta=player_a_surface_delta,
                              player_b_surface_delta=player_b_surface_delta)
    p_set = _solve_set_probability(p_match, best_of)
    return ProbabilitySet(
        probabilities={"player_a_match_win": p_match, "player_b_match_win": 1-p_match,
                       "player_a_first_set_win": p_set, "player_b_first_set_win": 1-p_set},
        model_name=MODEL_NAME, model_version=MODEL_VERSION,
        diagnostics={"elo_difference": (player_a_elo+player_a_surface_delta)-(player_b_elo+player_b_surface_delta),
                     "surface": surface, "best_of": best_of, "iid_sets_assumption": "approximation; set-strength model required for props"},
    )
