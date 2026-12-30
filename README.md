# WATOTO WA KANJIBAI PREDICT v0.5 — local platform build

Black responsive dashboard with a retractable sidebar, FastAPI research engine, local SQLite database, and odds/fixture connector adapters. No accounts, passwords, member management or admin dashboard.

## Current implementation status

**Working locally:**
- **Live keyless ESPN feed** (`oddsintel/providers/espn.py`): real football, basketball and tennis fixtures, settled final scores and DraftKings moneyline/total prices. Parallel requests make a full multi-sport refresh finish in seconds. No API key needed.
- **OddsRelay Tanzania odds** (`oddsintel/providers/oddsrelay.py`): raw bookmaker prices from `/v2/odds/raw?region=tz&includeLinks=true` using `x-api-key` (your `ODDSRELAY_KEY` in `.env`). Sync via the Data connectors page or `/api/connectors/oddsrelay/odds/sync`.
- Live odds board on the Overview page with de-vigged probabilities, overround, sport filters and one-click "Sync all sports".
- Real results and prices are prepopulated in `data/oddsintel.db`; startup auto-refreshes when the database is empty.
- Existing football, basketball and tennis baseline probability models and research API endpoints.
- Expected-value, de-vigging, quote comparison, prediction validation and accumulator search.
- Accumulator target schedule: 1.5x, 2.5x, 5x daily; 10x, 20x and 100x weekly (Monday 00:00 to next Monday 00:00, Africa/Dar_es_Salaam).
- Dark responsive web dashboard and collapsible/retractable sidebar.
- Optional keyed connectors: OddsRelay (Tanzania bookmaker odds), API-Sports football/basketball and Tennis Database API.
- Manual data synchronisation controls in the Data Connectors page.

**Not yet production-certified:**
- No paid provider credentials are included. Optional keyed feeds only work after you obtain keys and configure `.env`; the ESPN feed needs no key.
- The engine's sport models are transparent baseline models. They are not proven profitable and the public-publishing gate remains disabled.
- The current local DB is SQLite. Production multi-user hosting should migrate to managed PostgreSQL (e.g. Supabase) with RLS, managed backups, secret management, rate limits, HTTPS and monitoring.
- Automated historical ingestion, provider-specific normalisation for all leagues/markets, production training orchestration, calibrated market-segment models, correlation modelling and scheduled refresh workers remain subsequent build milestones.
- No direct bookmaker bet placement or account access is implemented. WATOTO WA KANJIBAI PREDICT is an analytics product, not a bookmaker.

## Windows quick start

1. Install Python 3.11+ (3.12 recommended).
2. Extract this folder to a writable directory, e.g. `D:\WATOTO-WA-KANJIBAI-PREDICT`.
3. Run `setup_windows.bat` once. It creates `.venv`, installs requirements and copies `.env.example` to `.env`.
4. Add any provider API keys you have obtained to `.env`. Do not share or commit `.env`. No password or administrator account is needed.
5. Run `run_windows.bat`.
6. Open `http://127.0.0.1:8010`. The dashboard loads directly.
7. Open Data connectors and run fixture/odds syncs. The API calls consume the providers' quotas/credits.

API documentation: `http://127.0.0.1:8010/docs`.

## Provider keys

- `ODDSRELAY_KEY`: <https://oddsrelay.io/> — odds aggregation. Tanzania coverage lists SportyBet and betPawa for football, basketball and tennis. Tanzania coverage does not list bet365. Public/business display rights require the appropriate commercial plan/contract.
  - Sync: open Data connectors → "OddsRelay raw odds (Tanzania)" → Sync, or call `POST /api/connectors/oddsrelay/odds/sync?region=tz&markets=h2h&include_links=true`.
- `APISPORTS_FOOTBALL_KEY`: <https://www.api-football.com/documentation-v3> — fixtures/results/statistics, subject to league/plan coverage.
- `APISPORTS_BASKETBALL_KEY`: <https://api-sports.io/documentation/basketball/v1> — basketball games and stats, subject to plan coverage.
- `TENNIS_DATABASE_API_KEY`: <https://tennisdatabaseapi.com/documentation> — tennis fixtures/results/rankings/history. Free tier has a 50-call/day allowance and does not include paid live scoring.

Provider API keys must stay on the server. The browser receives only connection status, never secrets.

## Security warning

This build has no login or access control and is intended for localhost use only. Do not expose it to the public internet as-is. Before hosting: use PostgreSQL, HTTPS, secure cookies, a managed secret vault, strict admin MFA, email verification, rate limiting, CSRF protection, audit retention, backups, monitoring, dependency scanning and a security review. Do not use SQLite for a multi-worker public deployment.

## Model integrity

An odds target is not a probability target. Accumulator probability is the joint probability of every leg winning; multiplying marginal probabilities assumes independence. The engine should reject combinations where dependence has not been evaluated. The 100x weekly category is an especially high-variance research tier, not a “safe” pick. A no-pick result is valid and preferable to manufacturing a ticket.

## Additional target tier

The accumulator engine now recognises `100.0` as a weekly target. Break-even probability at 100.0 decimal odds is 1% before costs, but this is not the probability estimate for any particular slip. A 100x ticket may require many legs and can have a very low joint probability. It is an extreme-risk research category and must never be forced into existence.
