# Provider setup checklist

All keys are server-side secrets. Put them in the project's `.env` file only. Never paste them into the frontend, commit them to Git, or send them in chat.

## 1. OddsRelay — bookmaker odds

Create an account and obtain a server API key: https://oddsrelay.io/

Set `ODDSRELAY_KEY=...` in `.env`.

The integration calls the Tanzania raw odds board for football (`soccer`), basketball and tennis, stores bookmaker/outcome/market/price/capture timestamps, and can import historical odds snapshots by UTC date. The provider's current Tanzania coverage table lists SportyBet and betPawa for these three sports. It does not list bet365 on the Tanzania board. The feed supports in-play and historical prices; it does not provide matched exchange products for Tanzania. The historical archive in Tanzania begins 16 November 2026 according to the provider's current documentation.

The provider's published pricing says business use and public display/resale require Enterprise. Do not publish the feed until the correct written commercial licence is in place.

Docs: https://oddsrelay.io/docs/reference
Tanzania coverage: https://oddsrelay.io/coverage/tanzania
Pricing: https://oddsrelay.io/pricing

## 2. API-Sports Football

Create an API key from the API-Football dashboard and set `APISPORTS_FOOTBALL_KEY=...`.

Docs: https://www.api-football.com/documentation-v3

The adapter requests fixtures for a date or live fixtures. Subscription coverage and call limits depend on the plan and competition.

## 3. API-Sports Basketball

Create an API key from API-Sports and set `APISPORTS_BASKETBALL_KEY=...`.

Docs: https://api-sports.io/documentation/basketball/v1

The adapter requests games by date or live state. Check league coverage and quota in the provider dashboard.

## 4. Tennis Database API

Create a key at https://tennisdatabaseapi.com/ and set `TENNIS_DATABASE_API_KEY=...`.

Docs: https://tennisdatabaseapi.com/documentation

The free key is limited to 50 calls/day and covers yesterday through two days ahead; live scores and historical archive access require paid plans. The app's live-sync button therefore requires the provider plan to permit `/v1/live`.

## 5. Why bet365 is not enabled in Tanzania odds sync

The current OddsRelay Tanzania coverage list includes SportyBet and betPawa but not bet365. Do not silently substitute UK bet365 prices for Tanzania prices or present them as locally executable. A separately licensed feed for the actual user jurisdiction is needed before enabling bet365 as a Tanzania book.
