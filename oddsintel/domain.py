"""Shared domain objects for the WATOTO WA KANJIBAI PREDICT research engine."""
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, Literal

Sport = Literal["football", "basketball", "tennis"]
Period = Literal["daily", "weekly"]

@dataclass(frozen=True)
class ProbabilitySet:
    """Named probabilities produced by a sport-specific model."""
    probabilities: dict[str, float]
    model_name: str
    model_version: str
    diagnostics: dict[str, float | str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for key, value in self.probabilities.items():
            if not 0.0 <= value <= 1.0:
                raise ValueError(f"Probability {key}={value} is outside [0, 1].")

@dataclass(frozen=True)
class OddsQuote:
    event_id: str
    sport: Sport
    bookmaker: str
    market: str
    market_line: Optional[float]
    outcome: str
    decimal_odds: float
    captured_at: datetime
    price_updated_at: datetime
    commence_time: datetime
    provider: str
    region: str = "tz"
    raw_market_key: Optional[str] = None

    def __post_init__(self) -> None:
        if self.decimal_odds <= 1.0:
            raise ValueError("Decimal odds must be greater than 1.0.")
        if any(x.tzinfo is None for x in (self.captured_at,self.price_updated_at,self.commence_time)):
            raise ValueError("All timestamps must be timezone-aware.")
        if self.price_updated_at > self.captured_at:
            raise ValueError("Price update cannot be later than local capture time.")

@dataclass(frozen=True)
class SelectionCandidate:
    """A fully specified candidate. It is not publishable by default."""
    event_id: str
    sport: Sport
    competition: str
    home_or_player_a: str
    away_or_player_b: str
    commence_time: datetime
    market: str
    market_line: Optional[float]
    selection: str
    bookmaker: str
    decimal_odds: float
    model_probability: float
    model_probability_lower: Optional[float]
    market_probability: Optional[float]
    model_name: str
    model_version: str
    source_provider: str
    captured_at: datetime
    price_updated_at: datetime
    calibrated_model: bool = False
    data_quality_pass: bool = False
    event_independence_group: Optional[str] = None
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.decimal_odds <= 1.0:
            raise ValueError("Decimal odds must be greater than 1.0.")
        if not 0.0 <= self.model_probability <= 1.0:
            raise ValueError("model_probability must be between 0 and 1.")
        if self.model_probability_lower is not None and not 0.0 <= self.model_probability_lower <= self.model_probability:
            raise ValueError("model_probability_lower must be between 0 and model_probability.")
        if self.market_probability is not None and not 0.0 <= self.market_probability <= 1.0:
            raise ValueError("market_probability must be between 0 and 1.")
        if any(x.tzinfo is None for x in (self.commence_time,self.captured_at,self.price_updated_at)):
            raise ValueError("All timestamps must be timezone-aware.")
        if self.price_updated_at > self.captured_at:
            raise ValueError("Price update cannot be later than local capture time.")

    @property
    def expected_value(self) -> float:
        """Expected profit per 1 unit staked, before any costs: p*odds - 1."""
        return self.model_probability * self.decimal_odds - 1.0

    @property
    def conservative_expected_value(self) -> Optional[float]:
        if self.model_probability_lower is None:
            return None
        return self.model_probability_lower * self.decimal_odds - 1.0

    @property
    def edge(self) -> Optional[float]:
        if self.market_probability is None:
            return None
        return self.model_probability - self.market_probability

    @property
    def conservative_edge(self) -> Optional[float]:
        if self.market_probability is None or self.model_probability_lower is None:
            return None
        return self.model_probability_lower - self.market_probability

@dataclass(frozen=True)
class Accumulator:
    target_odds: float
    actual_odds: float
    period: Period
    start: datetime
    end: datetime
    legs: tuple[SelectionCandidate, ...]
    naive_joint_probability: float
    naive_expected_value: float
    independence_assumption: str = "Leg outcomes treated as independent; not empirically validated."
    publishable: bool = False
    rejection_reasons: tuple[str, ...] = ()

@dataclass(frozen=True)
class ValidationReport:
    sport: str
    market: str
    n: int
    brier_model: float
    brier_market: float
    log_loss_model: float
    expected_calibration_error: float
    hit_rate: float
    roi: Optional[float]
    roi_ci_lower_95: Optional[float]
    clv_mean_log: Optional[float]
    clv_ci_lower_95: Optional[float]
    clv_n: int
    passed: bool
    reasons: tuple[str, ...]

@dataclass(frozen=True)
class TipsterPick:
    source_name: str
    source_url: str
    source_prediction_id: str
    published_at: datetime
    captured_at: datetime
    commence_time: datetime
    sport: Sport
    event_id: str
    market: str
    selection: str
    quoted_odds: Optional[float]
    bookmaker: Optional[str]
    result: Optional[Literal["win", "loss", "push", "void"]] = None
    evidence_url: Optional[str] = None
    market_line: Optional[float] = None

    def __post_init__(self) -> None:
        for value in (self.published_at, self.captured_at, self.commence_time):
            if value.tzinfo is None:
                raise ValueError("Tipster timestamps must be timezone-aware.")
        if self.published_at >= self.commence_time:
            raise ValueError("A prediction published at or after kickoff is not eligible for pre-match tracking.")
        if self.captured_at >= self.commence_time:
            raise ValueError("A prediction first captured at or after kickoff cannot be verified as a pre-match record.")
        if self.quoted_odds is not None and self.quoted_odds <= 1.0:
            raise ValueError("Quoted odds must be greater than 1.0.")
