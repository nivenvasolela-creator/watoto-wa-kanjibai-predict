"""Local development API. Do not expose publicly without authentication/rate limits."""
from __future__ import annotations
from datetime import datetime
from typing import Optional, Literal
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from .models.football import predict_score_markets, expected_goals_from_xg
from .models.basketball import TeamRating, predict_game
from .models.tennis import predict_match
from .mathx import devig_probabilities, expected_value
from .domain import SelectionCandidate
from .accumulators import build_accumulator
from .domain import OddsQuote
from .markets import compare_market_quotes, best_available_prices

app = FastAPI(title="WATOTO WA KANJIBAI PREDICT", version="0.6.0", description="Local sports research engine; outputs are not certified betting recommendations.")

class FootballRequest(BaseModel):
    home_xg_for: float = Field(gt=0)
    home_xg_against: float = Field(gt=0)
    away_xg_for: float = Field(gt=0)
    away_xg_against: float = Field(gt=0)
    home_advantage: float = Field(default=1.06, gt=0)
    rho: float = Field(default=0.0, ge=-0.2, le=0.2)

class RatingRequest(BaseModel):
    offensive_rating: float = Field(gt=0)
    defensive_rating: float = Field(gt=0)
    pace: float = Field(gt=0)

class BasketballRequest(BaseModel):
    home: RatingRequest
    away: RatingRequest
    league_average_rating: float = Field(default=115, gt=0)
    home_advantage_points: float = 1.5
    margin_sd: float = Field(default=12, gt=0)
    total_sd: float = Field(default=18, gt=0)
    total_line: Optional[float] = None

class TennisRequest(BaseModel):
    player_a_elo: float
    player_b_elo: float
    surface: str = "unknown"
    player_a_surface_delta: float = 0
    player_b_surface_delta: float = 0
    best_of: Literal[3,5] = 3

class CandidateRequest(BaseModel):
    event_id: str
    sport: Literal["football","basketball","tennis"]
    competition: str
    home_or_player_a: str
    away_or_player_b: str
    commence_time: datetime
    market: str
    market_line: Optional[float]
    selection: str
    bookmaker: str
    decimal_odds: float = Field(gt=1)
    model_probability: float = Field(ge=0, le=1)
    model_probability_lower: Optional[float] = Field(default=None, ge=0, le=1)
    market_probability: Optional[float] = Field(default=None, ge=0, le=1)
    model_name: str
    model_version: str
    source_provider: str
    captured_at: datetime
    price_updated_at: datetime
    calibrated_model: bool = False
    data_quality_pass: bool = False
    event_independence_group: Optional[str] = None
    notes: list[str] = Field(default_factory=list)

class QuoteRequest(BaseModel):
    event_id: str
    sport: Literal["football","basketball","tennis"]
    bookmaker: str
    market: str
    market_line: Optional[float]
    outcome: str
    decimal_odds: float = Field(gt=1)
    captured_at: datetime
    price_updated_at: datetime
    commence_time: datetime
    provider: str = "manual-import"
    region: str = "tz"
    raw_market_key: Optional[str] = None


class ValueRequest(BaseModel):
    market_odds: list[float] = Field(min_length=2)
    selected_outcome_index: int = Field(ge=0)
    selected_odds: float = Field(gt=1)
    model_probability: float = Field(ge=0, le=1)

    @property
    def market_probability(self) -> float:
        if self.selected_outcome_index >= len(self.market_odds):
            raise ValueError("selected_outcome_index is outside market_odds")
        return devig_probabilities(self.market_odds)[self.selected_outcome_index]

class AccumulatorRequest(BaseModel):
    target_odds: float = Field(gt=1)
    start: datetime
    end: datetime
    now: datetime
    period: Optional[Literal["daily","weekly"]] = None
    sport: Optional[Literal["football","basketball","tennis"]] = None
    odds_tolerance: float = 0.04
    minimum_ev: float = 0.01
    minimum_edge: float = 0.01
    max_legs: int = 8
    independence_assessed: bool = False
    allow_publish: bool = False
    candidates: list[CandidateRequest]

@app.get("/health")
def health():
    return {"status":"ok", "app":"WATOTO WA KANJIBAI PREDICT", "version":"0.6.0", "mode":"research_only", "live_publication_enabled":False}

@app.post("/analyse/football")
def analyse_football(req: FootballRequest):
    try:
        lam_h, lam_a = expected_goals_from_xg(req.home_xg_for, req.home_xg_against, req.away_xg_for, req.away_xg_against, home_advantage=req.home_advantage)
        result = predict_score_markets(lam_h, lam_a, rho=req.rho)
        return {"model":result.model_name,"version":result.model_version,"expected_goals":{"home":lam_h,"away":lam_a},"probabilities":result.probabilities,"diagnostics":result.diagnostics,"publishable":False}
    except ValueError as exc:
        raise HTTPException(422,str(exc))

@app.post("/analyse/basketball")
def analyse_basketball(req: BasketballRequest):
    result = predict_game(TeamRating(**req.home.model_dump()), TeamRating(**req.away.model_dump()), league_average_rating=req.league_average_rating, home_advantage_points=req.home_advantage_points, margin_sd=req.margin_sd, total_sd=req.total_sd, total_line=req.total_line)
    return {"model":result.model_name,"version":result.model_version,"probabilities":result.probabilities,"diagnostics":result.diagnostics,"publishable":False}

@app.post("/analyse/tennis")
def analyse_tennis(req: TennisRequest):
    result = predict_match(req.player_a_elo, req.player_b_elo, surface=req.surface, player_a_surface_delta=req.player_a_surface_delta, player_b_surface_delta=req.player_b_surface_delta, best_of=req.best_of)
    return {"model":result.model_name,"version":result.model_version,"probabilities":result.probabilities,"diagnostics":result.diagnostics,"publishable":False}

@app.post("/odds/compare")
def odds_compare(payload: list[QuoteRequest]):
    try:
        quotes=[OddsQuote(**q.model_dump()) for q in payload]
        priced=compare_market_quotes(quotes)
        best=best_available_prices(quotes)
        return {"complete_bookmaker_markets":[p.__dict__ for p in priced],
                "best_prices":[{"event_id":q.event_id,"market":q.market,"market_line":q.market_line,"outcome":q.outcome,"bookmaker":q.bookmaker,"odds":q.decimal_odds,"captured_at":q.captured_at.isoformat()} for q in best.values()],
                "publishable":False}
    except ValueError as exc:
        raise HTTPException(422,str(exc))

@app.post("/value")
def value_check(req: ValueRequest):
    try:
        if any(float(o) <= 1 for o in req.market_odds):
            raise ValueError("All decimal market odds must be greater than 1")
        if req.selected_outcome_index >= len(req.market_odds):
            raise ValueError("selected_outcome_index is outside market_odds")
        fair = devig_probabilities(req.market_odds)
        selected_market_probability = fair[req.selected_outcome_index]
        return {
            "raw_implied_probabilities": [1 / o for o in req.market_odds],
            "devigged_market_probabilities": fair,
            "market_overround": sum(1 / o for o in req.market_odds) - 1,
            "selected_model_probability": req.model_probability,
            "selected_market_probability": selected_market_probability,
            "selected_expected_value": expected_value(req.model_probability, req.selected_odds),
            "selected_market_edge": req.model_probability - selected_market_probability,
            "publishable": False,
        }
    except (ValueError, TypeError, ZeroDivisionError) as exc:
        raise HTTPException(422, f"Invalid value request: {exc}")

@app.post("/accumulators/build")
def make_accumulator(req: AccumulatorRequest):
    try:
        candidates = [SelectionCandidate(**c.model_dump()) for c in req.candidates]
        result = build_accumulator(candidates,target_odds=req.target_odds,start=req.start,end=req.end,now=req.now,period=req.period,sport=req.sport,odds_tolerance=req.odds_tolerance,minimum_ev=req.minimum_ev,minimum_edge=req.minimum_edge,max_legs=req.max_legs,independence_assessed=req.independence_assessed,allow_publish=req.allow_publish)
        if result is None:
            return {"status":"no_qualifying_accumulator","reason":"No combination met the model, data, odds freshness, EV, edge and target-price filters.","publishable":False}
        return {"status":"candidate_only","target_odds":result.target_odds,"actual_odds":result.actual_odds,"period":result.period,"naive_joint_probability":result.naive_joint_probability,"naive_expected_value":result.naive_expected_value,"independence_assumption":result.independence_assumption,"publishable":result.publishable,"rejection_reasons":result.rejection_reasons,"legs":[{"event_id":c.event_id,"sport":c.sport,"fixture":f"{c.home_or_player_a} vs {c.away_or_player_b}","market":c.market,"market_line":c.market_line,"selection":c.selection,"bookmaker":c.bookmaker,"odds":c.decimal_odds,"model_probability":c.model_probability,"model_probability_lower":c.model_probability_lower,"point_expected_value":c.expected_value,"conservative_expected_value":c.conservative_expected_value} for c in result.legs]}
    except ValueError as exc:
        raise HTTPException(422,str(exc))
