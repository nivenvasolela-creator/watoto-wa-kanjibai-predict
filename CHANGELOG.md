# Changelog

## v0.6 — live pick board (just shipped)

- Live OddsRelay integration fully finished and running on all pages. The "Sync Tanzania odds" button now pulls every page of the Tanzania raw board (`h2h`, football + basketball + tennis, 9 bookmakers incl. SportyBet TZ, betPawa TZ, Betway TZ, Premier Bet TZ), stores all prices, then auto-builds research picks.
- OddsRelay events are canonised to football/basketball/tennis (not a phantom "oddsrelay" sport) so they show under the sport filters everywhere.
- New `oddsintel/predictions.py` market-consensus engine: model probability = median de-vigged price across bookmakers quoting the same market; a pick fires only when the best available price beats consensus by the EV margin. Picks are persisted with the entry price/bookmaker and graded (win/loss/push/void) against final ESPN results.
- New UI: a single insanely minimalist work page — open picks board (fixture, starts, market, pick, price, fair odds, edge, EV, books, confidence, Kelly stake), one "Build picks now" button, one "Refresh data" button, settled tab. No dashboard chrome, no navigation noise.
- Auto-refresh: ESPN every 20 min; OddsRelay every 12 h guarded by a free-trial token reserve (3000 tokens) so the key never runs dry.
- New settings via `.env`: `PICKS_MIN_EV`, `PICKS_MIN_BOOKS`, `PICKS_MIN_PROBABILITY`, `PICKS_MAX_HOURS_AHEAD`, `PICKS_LIMIT`, `ODDSRELAY_MAX_PAGES`, `ODDSRELAY_REFRESH_MINUTES`, `ODDSRELAY_MIN_TOKENS`.
- UI served at `http://127.0.0.1:8010`; API docs at `/docs`. Research only — publishing remains disabled.

## v0.5 — real live data & redesigned UI

- Keyless ESPN public scoreboard connector with concurrent fetching, real fixtures, settled results and DraftKings moneyline/total prices.
- `/api/connectors/espn/sync` and `/api/odds-board` (latest price per outcome, de-vigged probabilities and overround).
- Dark dashboard: live odds board cards, settled-results panel, KPI strip, sync activity ledger, searchable fixtures table, tabbed odds markets, connector status hero.

## v0.4 — WATOTO WA KANJIBAI PREDICT

- Renamed the app to WATOTO WA KANJIBAI PREDICT across the browser UI, API metadata, CLI and docs.
- Removed all remaining login, authentication and admin styling from the frontend.

## v0.3 — simplified local build

- Removed account registration, sign-in, passwords, admin/member management, approval/suspension/deletion flows and audit UI.
- Dashboard now opens directly on localhost.

## v0.2.0

- Dark responsive owner/member dashboard with retractable sidebar.
- Local account system, pending registration, owner approval/suspension/deletion and audit trail.
- OddsRelay raw odds sync, API-Sports adapters, Tennis Database API adapter.
- Weekly 100x accumulator target. Publication remains disabled pending real historical data, calibration, backtests, correlation review and licensing.
