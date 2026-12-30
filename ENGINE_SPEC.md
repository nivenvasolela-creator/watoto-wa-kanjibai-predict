# WATOTO WA KANJIBAI PREDICT - Mathematical & Engineering Build Specification

## System objective

Estimate calibrated probabilities for clearly defined pre-match markets, compare them with contemporaneous bookmaker prices, and publish only opportunities that pass data, calibration, price and operational controls. Combined-odds slips are a secondary portfolio-construction layer, not the prediction model itself.

## Main entities

- `Fixture`: immutable external IDs, canonical fixture ID, event start, participants, competition, status.
- `FeatureSnapshot`: feature values, `as_of`, provider, data version, null/missingness mask.
- `OddsQuote`: bookmaker, canonical market/outcome/line, raw quote, provider update time and capture time.
- `Forecast`: model/version, probability distribution, forecast timestamp, feature snapshot ID.
- `Candidate`: one chosen outcome + price + model probability + market probability + gate diagnostics.
- `Accumulator`: set of candidate IDs, target odds, combined probability estimate, dependence treatment and publication status.
- `TipsterPick`: source/post ID, publication evidence, capture evidence, selection, quoted odds and settlement.
- `Settlement`: result source, result time, result status and correction history.

## Event time and data leakage controls

All stored timestamps are UTC; display timezone is a view setting (Africa/Dar_es_Salaam for the initial dashboard). A forecast may only join feature rows whose `available_at <= forecast.created_at`. The event's actual kickoff must be later than the forecast. Provider update timestamps and our capture timestamps are both stored. A prediction's immutable identity includes its market line and bookmaker price at publication.

## Feature freshness

Different fields have different update schedules. Lineups may be missing until close to kickoff; injury feeds can lag; odds can move quickly. The feature store stores source age and confidence. Missingness is explicit. The model must either handle it using a trained missing-data strategy or abstain; it must not silently insert zero or average values.

## Publication gate stages

1. Schema validity and canonical event match.
2. Fixture is future and not postponed/cancelled.
3. Market definition and settlement rules known.
4. Required model features available and time-safe.
5. Price complete, de-vig comparable, fresh and book-specific.
6. Model certification for the same sport/market/competition segment.
7. Positive edge/EV after a pre-registered margin for model error.
8. Accumulator exposure/dependence constraints pass.
9. Final quote recheck immediately before publication.
10. Immutable publication record and scheduled settlement task.

## Statistical controls

- Use chronological rolling-origin evaluation with a frozen final holdout.
- Fit all transforms, ratings and hyperparameters only on the training window.
- Refit calibrators on an earlier calibration window, never on the final test set.
- Compare probability forecasts to the de-vigged market baseline on the same events.
- Report Brier, log loss, calibration plots/ECE, ROI, CLV and uncertainty intervals by segment. The starter gate requires lower 95% normal-approximation bounds above zero for flat-stake ROI and log-price CLV, as well as 300 exact-line close-price observations.
- Monitor drift by rolling month/season and suspend segments when calibration degrades.
- Do not pool markets or competitions with materially different probability distributions just to inflate sample size.

## Weekly accumulator design

A target weekly slip is drawn only from eligible fixtures inside the local Monday 00:00 through next Monday 00:00 window (stored in UTC). Every event is distinct. Where the same team/player/competition can create dependence across events, the builder either uses a validated joint model or rejects/flags the combination. Naive products are shown as diagnostics only. If all legs are not settled, the accumulator remains open; a losing leg makes the slip lost; void/push settlement follows the bookmaker's exact rules.

## 0.1 code map

- `oddsintel/models/football.py`: Poisson goal grid and xG-to-rate baseline.
- `oddsintel/models/basketball.py`: pace + ORtg/DRtg score expectation and normal probability.
- `oddsintel/models/tennis.py`: surface-adjusted Elo and simple set-series inversion.
- `oddsintel/mathx.py`: de-vig, EV, Brier, log loss, ECE, Wilson interval, ROI.
- `oddsintel/training.py`: historical rating estimation for football, basketball and tennis.
- `oddsintel/ingest_csv.py`: strict historical data CSV loaders.
- `oddsintel/uncertainty.py`: conservative probability bounds from ensemble/bootstrap outputs.
- `oddsintel/calibration.py`: Platt calibration fit on a separate chronological calibration window.
- `oddsintel/markets.py`: complete-market price comparison and best price lookup.
- `oddsintel/accumulators.py`: constrained weekly/daily target-odds builder; requires a conservative probability lower bound and keeps publication fail-closed.
- `oddsintel/validation.py`: time-safe scorecard and chronological split.
- `oddsintel/ledger.py`: append-only prediction identity and settlement log.
- `oddsintel/tipsters.py`: tipster segment scorecards.
- `oddsintel/providers/`: server-side external data request clients.
- `oddsintel/api.py`: local API.

## Release definition

A public release requires a signed-off provider licence, verified sport/competition coverage, time-safe historical dataset, reproducible backtest, independent calibration review, an operational result-settlement pipeline, immutable predictions, an incident/rollback process and a jurisdiction-specific legal review. 0.1 is not a public release candidate.
