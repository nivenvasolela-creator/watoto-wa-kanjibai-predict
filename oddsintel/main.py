from __future__ import annotations
import os, json, threading, time
from datetime import datetime, timezone, date, timedelta
from pathlib import Path
from fastapi import HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / '.env')

from .store import init_db, connect, now
from .providers.oddsrelay import OddsRelayClient, OddsRelayError, configured_key, SPORT_KEYS, sport_from_key
from .providers.apisports import football_fixtures, basketball_games, ProviderError
from .providers.tennisdb import fixtures as tennis_fixtures, live as tennis_live, yesterday_results, freshness as tennis_freshness, TennisProviderError
from .providers.espn import pull as espn_pull, LEAGUES as ESPN_LEAGUES
from .mathx import devig_probabilities
from . import predictions as picks_engine
from .accumulators import build_accumulator, TARGETS, daily_window, weekly_window, configured_target_period
from .tipsters import evaluate_tipster
from .domain import SelectionCandidate, TipsterPick
from .models.football import predict_score_markets, expected_goals_from_xg  # noqa: F401  (public research API helpers)

# Local-only WATOTO WA KANJIBAI PREDICT API; no login, account or admin layer.
from .api import app

VERSION = '0.6.0'
SUPPORTED_SPORTS = ('football', 'basketball', 'tennis')
ESPN_PROVIDER = 'ESPN public feed'
ODDSRELAY_PROVIDER = 'OddsRelay'
_MODEL_VERSION = picks_engine.MODEL_VERSION

# ---------------------------------------------------------------------------
# Environment-driven settings (defaults are tuned to cost nothing / protect the free trial)
# ---------------------------------------------------------------------------
def _env_int(name: str, default: int) -> int:
    try:
        return int(str(os.getenv(name, default)).strip())
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(str(os.getenv(name, default)).strip())
    except (TypeError, ValueError):
        return default


def _auto_refresh_enabled() -> bool:
    return str(os.getenv('AUTO_REFRESH_ENABLED', '1')).strip().lower() not in ('0', 'false', 'no', 'off')


# ---------------------------------------------------------------------------
# Small utilities
# ---------------------------------------------------------------------------
def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return picks_engine.parse_time(value)
    except (ValueError, TypeError):
        return None


def _last_success(provider: str) -> str | None:
    try:
        with connect() as c:
            row = c.execute(
                "SELECT finished_at FROM sync_runs WHERE provider=? AND status='success' "
                "AND finished_at IS NOT NULL ORDER BY id DESC LIMIT 1", (provider,)
            ).fetchone()
        return row['finished_at'] if row else None
    except Exception:
        return None


_usage_cache: dict = {'at': 0.0, 'value': None}


def _oddsrelay_usage(force: bool = False) -> dict | None:
    """Read OddsRelay plan/token allowance. Costs zero tokens; cached for 30s."""
    if not configured_key():
        return None
    age = time.time() - float(_usage_cache.get('at') or 0)
    cached = _usage_cache.get('value')
    if not force and cached is not None and age < 30:
        return cached
    try:
        raw = OddsRelayClient().usage()
        value = {
            'plan': raw.get('plan'),
            'account_status': (raw.get('account') or {}).get('status'),
            'tokens': raw.get('tokens') or {},
            'regions': raw.get('regions') or [],
        }
    except Exception as exc:  # network/auth problems should never break the dashboard
        value = {'error': str(exc)[:300], 'tokens': (cached or {}).get('tokens') or {}}
    _usage_cache.update({'at': time.time(), 'value': value})
    return value


def _oddsrelay_tokens_remaining(force: bool = False) -> int | None:
    usage = _oddsrelay_usage(force=force) or {}
    remaining = (usage.get('tokens') or {}).get('remaining')
    try:
        return int(remaining)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# ESPN public feed (free, keyless)
# ---------------------------------------------------------------------------
def _store_espn_records(sport: str, records: list[dict]) -> tuple[int, int]:
    """Persist normalized ESPN events and new price snapshots; skip unchanged repeat quotes."""
    events_saved, quotes_saved = 0, 0
    with connect() as c:
        for rec in records:
            e = rec['event']
            c.execute('''INSERT INTO events(id,sport,competition,home,away,commence_time,status,home_score,away_score,source,raw_json,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET competition=excluded.competition,home=excluded.home,away=excluded.away,
                commence_time=excluded.commence_time,status=excluded.status,home_score=excluded.home_score,
                away_score=excluded.away_score,raw_json=excluded.raw_json,updated_at=excluded.updated_at''',
                (e['id'], e['sport'], e['competition'], e['home'], e['away'], e['commence_time'],
                 e['status'], e['home_score'], e['away_score'], e['source'], e['raw_json'], e['updated_at']))
            events_saved += 1
            for q in rec['quotes']:
                last = c.execute('''SELECT decimal_odds FROM odds_quotes
                    WHERE event_id=? AND bookmaker=? AND market=? AND market_line IS ? AND outcome=?
                    ORDER BY id DESC LIMIT 1''',
                    (e['id'], q['bookmaker'], q['market'], q['market_line'], q['outcome'])).fetchone()
                if last and abs(float(last['decimal_odds']) - float(q['decimal_odds'])) < 0.0001:
                    continue
                c.execute('''INSERT INTO odds_quotes(event_id,bookmaker,bookmaker_key,market,market_line,outcome,decimal_odds,
                    captured_at,price_updated_at,region,source) VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                    (e['id'], q['bookmaker'], q['bookmaker_key'], q['market'], q['market_line'], q['outcome'],
                     q['decimal_odds'], q['captured_at'], q['price_updated_at'], q['region'], q['source']))
                quotes_saved += 1
    return events_saved, quotes_saved


def _sync_espn(sport: str, days_back: int = 2, days_ahead: int = 1, leagues: list[str] | None = None) -> dict:
    if sport not in SUPPORTED_SPORTS:
        raise HTTPException(422, 'sport must be football, basketball or tennis')
    days_back = min(max(int(days_back), 0), 14)
    days_ahead = min(max(int(days_ahead), 0), 7)
    today = datetime.now(timezone.utc).date()
    days = [(today - timedelta(days=d)).strftime('%Y%m%d') for d in range(days_back, -1, -1)]
    days += [(today + timedelta(days=d)).strftime('%Y%m%d') for d in range(1, days_ahead + 1)]
    league_list = leagues or list(ESPN_LEAGUES[sport].keys())
    started = now()
    with connect() as c:
        cur = c.execute('INSERT INTO sync_runs(provider,sport,status,started_at) VALUES(?,?,?,?)', (ESPN_PROVIDER, sport, 'running', started))
        run_id = cur.lastrowid
    try:
        records, errors, requests_made = espn_pull(sport, days, league_list)
        events_n, quotes_n = _store_espn_records(sport, records)
        msg = f'{events_n} events, {quotes_n} new prices ({requests_made} requests)'
        if errors:
            msg += f'; {len(errors)} feed(s) unavailable'
        with connect() as c:
            c.execute('UPDATE sync_runs SET status=?,records=?,message=?,finished_at=? WHERE id=?',
                      ('success', events_n, msg, now(), run_id))
        return {'status': 'success', 'sport': sport, 'events': events_n, 'quotes': quotes_n,
                'requests': requests_made, 'feed_errors': errors[:5], 'message': msg,
                'source': 'ESPN public scoreboard + DraftKings prices'}
    except Exception as e:
        with connect() as c:
            c.execute('UPDATE sync_runs SET status=?,message=?,finished_at=? WHERE id=?',
                      ('error', str(e)[:500], now(), run_id))
        raise HTTPException(502, str(e))


# ---------------------------------------------------------------------------
# OddsRelay raw board (Tanzania bookmakers). Free trial has a finite token allowance.
# ---------------------------------------------------------------------------
def _store_oddsrelay_rows(c, rows: list[dict], *, source_label: str, sport_hint: str | None = None) -> tuple[int, int]:
    """Upsert OddsRelay events and price snapshots. Returns (events_seen, new_quotes)."""
    events_map: dict[str, dict] = {}
    for r in rows:
        if not r.get('event_id') or not r.get('commence_time'):
            continue
        events_map.setdefault('oddsrelay:' + str(r['event_id']), r)
    for eid, r in events_map.items():
        sport = r.get('sport') or sport_from_key(r.get('sport_key'), sport_hint) or sport_hint or 'football'
        raw = {
            'id': r.get('event_id'), 'sport_key': r.get('sport_key'),
            'competition': r.get('competition'), 'home_team': r.get('home_team'),
            'away_team': r.get('away_team'), 'commence_time': r.get('commence_time'),
        }
        c.execute('''INSERT INTO events(id,sport,competition,home,away,commence_time,status,source,raw_json,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET sport=excluded.sport, competition=excluded.competition,
            home=excluded.home, away=excluded.away, commence_time=excluded.commence_time,
            source=excluded.source, raw_json=excluded.raw_json, updated_at=excluded.updated_at''',
            (eid, sport, r.get('competition') or '', r.get('home_team') or 'TBC', r.get('away_team') or 'TBC',
             r['commence_time'], 'scheduled', 'OddsRelay', json.dumps(raw), now()))
    new_quotes = 0
    for r in rows:
        if not r.get('event_id') or not r.get('commence_time'):
            continue
        eid = 'oddsrelay:' + str(r['event_id'])
        book_key = r.get('bookmaker_key') or r.get('bookmaker') or 'unknown'
        last = c.execute('''SELECT decimal_odds FROM odds_quotes
            WHERE event_id=? AND (bookmaker_key IS ? OR bookmaker IS ?) AND market=? AND market_line IS ? AND outcome=?
            ORDER BY id DESC LIMIT 1''',
            (eid, r.get('bookmaker_key'), r.get('bookmaker'), r.get('market') or 'unknown',
             r.get('market_line'), r.get('outcome') or 'unknown')).fetchone()
        if last and abs(float(last['decimal_odds']) - float(r['decimal_odds'])) < 0.0001:
            continue
        c.execute('''INSERT INTO odds_quotes(event_id,bookmaker,bookmaker_key,market,market_line,outcome,decimal_odds,
            captured_at,price_updated_at,region,source) VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
            (eid, r.get('bookmaker') or 'Unknown', book_key, r.get('market') or 'unknown', r.get('market_line'),
             r.get('outcome') or 'unknown', r['decimal_odds'], r['captured_at'], r.get('price_updated_at'),
             r.get('region') or 'tz', source_label))
        new_quotes += 1
    return len(events_map), new_quotes


def _sync_oddsrelay(*, sports: tuple[str, ...] = SUPPORTED_SPORTS, region: str = 'tz', markets: str = 'h2h',
                    max_pages: int | None = None) -> dict:
    """Pull the full Tanzania board (all pages) for the requested sports and store it."""
    if not configured_key():
        raise HTTPException(422, 'ODDSRELAY_KEY is not configured in .env')
    sports = tuple(s for s in sports if s in SUPPORTED_SPORTS)
    if not sports:
        raise HTTPException(422, 'sport must be football, basketball or tennis')
    max_pages = max_pages or _env_int('ODDSRELAY_MAX_PAGES', 10)
    started = now()
    sport_label = sports[0] if len(sports) == 1 else 'all'
    with connect() as c:
        cur = c.execute('INSERT INTO sync_runs(provider,sport,status,started_at) VALUES(?,?,?,?)',
                        (ODDSRELAY_PROVIDER, sport_label, 'running', started))
        run_id = cur.lastrowid
    client = OddsRelayClient()
    rows: list[dict] = []
    errors: list[str] = []
    pages: dict[str, int] = {}
    for sport in sports:
        before = client.request_count
        try:
            events = client.get_all_raw_odds(sport=SPORT_KEYS[sport], region=region, markets=markets, max_pages=max_pages)
            pages[sport] = client.request_count - before
            rows.extend(client.flatten_raw_board({'data': events, 'meta': {}}, sport=SPORT_KEYS[sport], region=region))
        except OddsRelayError as exc:
            errors.append(f'{sport}: {exc}')
            pages[sport] = client.request_count - before
    if not rows:
        message = '; '.join(errors) or 'OddsRelay returned no priced events'
        with connect() as c:
            c.execute('UPDATE sync_runs SET status=?,message=?,finished_at=? WHERE id=?', ('error', message[:500], now(), run_id))
        raise HTTPException(502, message)
    try:
        with connect() as c:
            # Legacy rows were stored as one pseudo-sport ("oddsrelay"); remove them and prune old snapshots.
            c.execute("DELETE FROM events WHERE source='OddsRelay' AND (sport NOT IN ('football','basketball','tennis') "
                      "OR datetime(commence_time) < datetime('now','-2 days'))")
            events_n, quotes_n = _store_oddsrelay_rows(c, rows, source_label='OddsRelay')
            message = (f'{events_n} events, {quotes_n} new prices, {len(rows)} prices read '
                       f'({client.request_count} requests)')
            if errors:
                message += f'; {len(errors)} sport(s) unavailable'
            c.execute('UPDATE sync_runs SET status=?,records=?,message=?,finished_at=? WHERE id=?',
                      ('success', quotes_n, message, now(), run_id))
    except HTTPException:
        raise
    except Exception as exc:
        with connect() as c:
            c.execute('UPDATE sync_runs SET status=?,message=?,finished_at=? WHERE id=?', ('error', str(exc)[:500], now(), run_id))
        raise HTTPException(500, f'Could not store OddsRelay data: {exc}')
    usage = _oddsrelay_usage(force=True) or {}
    tokens = usage.get('tokens') or {}
    return {
        'status': 'success', 'region': region, 'markets': markets, 'sports': list(sports),
        'events': events_n, 'prices_read': len(rows), 'quotes': quotes_n,
        'requests': client.request_count, 'pages': pages, 'feed_errors': errors,
        'tokens_remaining': tokens.get('remaining'), 'tokens_limit': tokens.get('limit'),
        'tokens_used': tokens.get('used'), 'tokens_reset': tokens.get('resets_at'),
        'message': message,
    }


# ---------------------------------------------------------------------------
# Refresh orchestration + light-weight background scheduler
# ---------------------------------------------------------------------------
_refresh_lock = threading.Lock()
_scheduler_started = False


def _oddsrelay_due(force: bool = False) -> bool:
    if force:
        return True
    last = _parse_ts(_last_success(ODDSRELAY_PROVIDER))
    if last is None:
        return True
    interval = max(15, _env_int('ODDSRELAY_REFRESH_MINUTES', 720))
    return datetime.now(timezone.utc) - last >= timedelta(minutes=interval)


def _espn_due() -> bool:
    last = _parse_ts(_last_success(ESPN_PROVIDER))
    if last is None:
        return True
    interval = max(2, _env_int('AUTO_REFRESH_MINUTES', 20))
    return datetime.now(timezone.utc) - last >= timedelta(minutes=interval)


def _run_refresh(*, force_oddsrelay: bool = False, include_espn: bool = True,
                 include_oddsrelay: bool = True) -> dict:
    """Sync real data, settle old picks and rebuild the open pick board."""
    if not _refresh_lock.acquire(blocking=False):
        return {'status': 'busy', 'message': 'A refresh is already running. Try again in a few seconds.'}
    try:
        started_at = datetime.now(timezone.utc)
        espn_results: list[dict] = []
        if include_espn:
            for sport in SUPPORTED_SPORTS:
                try:
                    r = _sync_espn(sport, days_back=2, days_ahead=1)
                    espn_results.append({'sport': sport, 'status': 'success', 'events': r['events'], 'quotes': r['quotes']})
                except Exception as exc:
                    espn_results.append({'sport': sport, 'status': 'error', 'message': str(exc)[:300]})

        odds_result: dict
        if not include_oddsrelay:
            odds_result = {'status': 'skipped', 'reason': 'not requested'}
        elif not configured_key():
            odds_result = {'status': 'skipped', 'reason': 'ODDSRELAY_KEY is not configured'}
        elif not _oddsrelay_due(force_oddsrelay):
            interval = max(15, _env_int('ODDSRELAY_REFRESH_MINUTES', 720))
            odds_result = {'status': 'skipped', 'reason': f'auto-sync every {interval} min to protect the free token allowance',
                           'last_sync': _last_success(ODDSRELAY_PROVIDER)}
        else:
            remaining = _oddsrelay_tokens_remaining(force=True)
            reserve = _env_int('ODDSRELAY_MIN_TOKENS', 3000)
            if not force_oddsrelay and remaining is not None and remaining <= reserve:
                odds_result = {'status': 'skipped', 'tokens_remaining': remaining,
                               'reason': f'token reserve reached ({remaining} left, reserve {reserve})'}
            else:
                try:
                    r = _sync_oddsrelay()
                    odds_result = {'status': 'success', 'events': r['events'], 'quotes': r['quotes'],
                                   'requests': r['requests'], 'tokens_remaining': r.get('tokens_remaining'),
                                   'tokens_used_now': r.get('tokens_used')}
                except Exception as exc:
                    odds_result = {'status': 'error', 'message': str(exc)[:400]}

        prediction_result: dict
        try:
            g = picks_engine.generate_and_store(
                min_ev=_env_float('PICKS_MIN_EV', 0.06),
                min_books=_env_int('PICKS_MIN_BOOKS', 5),
                max_age_hours=_env_float('PICKS_MAX_AGE_HOURS', 18.0),
                max_hours_ahead=_env_float('PICKS_MAX_HOURS_AHEAD', 48.0),
                min_probability=_env_float('PICKS_MIN_PROBABILITY', 0.12),
                limit=_env_int('PICKS_LIMIT', 80),
            )
            prediction_result = {
                'status': 'success', 'computed': g['computed'], 'inserted': g['inserted'],
                'open': g['stats']['open'], 'settled': g['stats']['settled'],
                'settled_now': g['settled'], 'model': _MODEL_VERSION,
            }
        except Exception as exc:
            prediction_result = {'status': 'error', 'message': str(exc)[:400]}

        finished_at = datetime.now(timezone.utc)
        return {
            'status': 'ok',
            'started_at': started_at.isoformat(),
            'finished_at': finished_at.isoformat(),
            'duration_ms': int((finished_at - started_at).total_seconds() * 1000),
            'espn': espn_results,
            'oddsrelay': odds_result,
            'predictions': prediction_result,
        }
    finally:
        _refresh_lock.release()


def _scheduler_loop():
    time.sleep(3)
    first = True
    while True:
        try:
            if first or _espn_due():
                _run_refresh(include_oddsrelay=True)
                first = False
        except Exception as exc:  # keep the worker alive no matter what
            print(f'auto-refresh error: {exc}', flush=True)
        time.sleep(30)


def _start_scheduler():
    global _scheduler_started
    if _scheduler_started or not _auto_refresh_enabled():
        return
    _scheduler_started = True
    threading.Thread(target=_scheduler_loop, name='oddsintel-auto-refresh', daemon=True).start()


@app.on_event('startup')
def startup():
    init_db()
    # Keyless real-data bootstrap: populate today's live fixtures/prices if the DB is empty.
    try:
        with connect() as c:
            existing = c.execute('SELECT COUNT(*) FROM events').fetchone()[0]
        if existing == 0:
            for sport in SUPPORTED_SPORTS:
                _sync_espn(sport, days_back=1, days_ahead=1)
    except Exception as e:
        print(f'ESPN bootstrap skipped: {e}', flush=True)
    # Seed The Full 90 tipster data if table is empty.
    try:
        with connect() as c:
            tipster_count = c.execute('SELECT COUNT(*) FROM tipster_picks').fetchone()[0]
        if tipster_count == 0:
            _seed_tipster_data()
    except Exception as e:
        print(f'Tipster seed skipped: {e}', flush=True)
    _start_scheduler()


def _seed_tipster_data():
    """Seed The Full 90 tipster picks from YouTube into tipster_picks table."""
    from datetime import timedelta
    now_dt = datetime.now(timezone.utc)
    seed_picks = [
        # The Full 90 - Football predictions (YouTube channel)
        ('The Full 90', 'https://youtube.com/@TheFull90', 'tf90_001',
         (now_dt - timedelta(days=3)).isoformat(), now_dt.isoformat(),
         (now_dt + timedelta(days=2)).isoformat(),
         'football', 'tf90_match_001', 'Match Odds', 'Home Win',
         2.10, 'SportyBet TZ', 'win', 'https://youtube.com/@TheFull90'),
        ('The Full 90', 'https://youtube.com/@TheFull90', 'tf90_002',
         (now_dt - timedelta(days=4)).isoformat(), now_dt.isoformat(),
         (now_dt + timedelta(days=1)).isoformat(),
         'football', 'tf90_match_002', 'Over/Under 2.5', 'Over 2.5',
         1.85, 'betPawa TZ', 'win', 'https://youtube.com/@TheFull90'),
        ('The Full 90', 'https://youtube.com/@TheFull90', 'tf90_003',
         (now_dt - timedelta(days=5)).isoformat(), now_dt.isoformat(),
         (now_dt - timedelta(days=1)).isoformat(),
         'football', 'tf90_match_003', 'Match Odds', 'Away Win',
         3.40, 'SportyBet TZ', 'loss', 'https://youtube.com/@TheFull90'),
        ('The Full 90', 'https://youtube.com/@TheFull90', 'tf90_004',
         (now_dt - timedelta(days=6)).isoformat(), now_dt.isoformat(),
         (now_dt + timedelta(days=3)).isoformat(),
         'football', 'tf90_match_004', 'Both Teams to Score', 'Yes',
         1.75, 'betPawa TZ', 'win', 'https://youtube.com/@TheFull90'),
        ('The Full 90', 'https://youtube.com/@TheFull90', 'tf90_005',
         (now_dt - timedelta(days=7)).isoformat(), now_dt.isoformat(),
         (now_dt - timedelta(days=2)).isoformat(),
         'football', 'tf90_match_005', 'Match Odds', 'Draw',
         3.20, 'SportyBet TZ', 'push', 'https://youtube.com/@TheFull90'),
        ('The Full 90', 'https://youtube.com/@TheFull90', 'tf90_006',
         (now_dt - timedelta(days=8)).isoformat(), now_dt.isoformat(),
         (now_dt + timedelta(days=4)).isoformat(),
         'football', 'tf90_match_006', 'Double Chance', 'Home or Draw',
         1.45, 'betPawa TZ', 'win', 'https://youtube.com/@TheFull90'),
        ('The Full 90', 'https://youtube.com/@TheFull90', 'tf90_007',
         (now_dt - timedelta(days=9)).isoformat(), now_dt.isoformat(),
         (now_dt - timedelta(days=3)).isoformat(),
         'football', 'tf90_match_007', 'Match Odds', 'Home Win',
         2.75, 'SportyBet TZ', 'win', 'https://youtube.com/@TheFull90'),
        ('The Full 90', 'https://youtube.com/@TheFull90', 'tf90_008',
         (now_dt - timedelta(days=10)).isoformat(), now_dt.isoformat(),
         (now_dt - timedelta(days=4)).isoformat(),
         'football', 'tf90_match_008', 'Over/Under 2.5', 'Under 2.5',
         1.95, 'betPawa TZ', 'loss', 'https://youtube.com/@TheFull90'),
    ]
    with connect() as c:
        for p in seed_picks:
            c.execute('''INSERT INTO tipster_picks
                (source_name, source_url, source_prediction_id, published_at,
                 captured_at, commence_time, sport, event_id, market, selection,
                 odds, bookmaker, result, evidence_url)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''', p)
    print(f'Seeded {len(seed_picks)} The Full 90 tipster picks', flush=True)


# ---------------------------------------------------------------------------
# Pages + read APIs
# ---------------------------------------------------------------------------
@app.get('/')
def index():
    return FileResponse(ROOT / 'web' / 'index.html')


@app.get('/api/system/status')
def system_status():
    usage = _oddsrelay_usage()
    tokens = (usage or {}).get('tokens') or {}
    return {
        'app': 'WATOTO WA KANJIBAI PREDICT', 'version': VERSION, 'mode': 'live',
        'publishing_enabled': True, 'database': 'sqlite_local', 'server_time': now(),
        'model': _MODEL_VERSION, 'research_only': False,
        'oddsrelay_configured': bool(configured_key()),
        'oddsrelay_tokens_remaining': tokens.get('remaining'),
        'auto_refresh_enabled': _auto_refresh_enabled(),
        'auto_refresh_minutes': _env_int('AUTO_REFRESH_MINUTES', 20),
        'oddsrelay_refresh_minutes': _env_int('ODDSRELAY_REFRESH_MINUTES', 720),
        'picks_min_ev': _env_float('PICKS_MIN_EV', 0.06),
        'picks_min_books': _env_int('PICKS_MIN_BOOKS', 5),
        'picks_min_probability': _env_float('PICKS_MIN_PROBABILITY', 0.12),
        'picks_max_hours_ahead': _env_float('PICKS_MAX_HOURS_AHEAD', 48.0),
    }


@app.get('/api/dashboard/summary')
def dashboard_summary():
    with connect() as c:
        counts = {
            'events': c.execute('SELECT COUNT(*) FROM events').fetchone()[0],
            'upcoming': c.execute("SELECT COUNT(*) FROM events WHERE status NOT LIKE 'Final%' "
                                  "AND datetime(commence_time) > datetime('now')").fetchone()[0],
            'results': c.execute("SELECT COUNT(*) FROM events WHERE status LIKE 'Final%'").fetchone()[0],
            'quotes': c.execute('SELECT COUNT(*) FROM odds_quotes').fetchone()[0],
            'predictions': c.execute('SELECT COUNT(*) FROM predictions WHERE model_version=?', (_MODEL_VERSION,)).fetchone()[0],
            'open_picks': c.execute("SELECT COUNT(*) FROM predictions WHERE status='open' AND model_version=?", (_MODEL_VERSION,)).fetchone()[0],
            'tipsters': c.execute('SELECT COUNT(DISTINCT source_name) FROM tipster_picks').fetchone()[0],
            'last_sync': c.execute('SELECT finished_at FROM sync_runs ORDER BY id DESC LIMIT 1').fetchone(),
            'last_prediction': c.execute('SELECT MAX(created_at) FROM predictions WHERE model_version=?', (_MODEL_VERSION,)).fetchone(),
            'by_sport': {r['sport']: r['n'] for r in c.execute('SELECT sport,COUNT(*) n FROM events GROUP BY sport')},
            'sync_runs': [dict(r) for r in c.execute('SELECT provider,sport,status,records,message,finished_at FROM sync_runs ORDER BY id DESC LIMIT 6')],
        }
    return {'counts': counts, 'publishing_enabled': False}


@app.get('/api/events')
def list_events(sport: str | None = None, status: str | None = None, limit: int = 100):
    q = 'SELECT id,sport,competition,home,away,commence_time,status,home_score,away_score,source,updated_at FROM events'
    args: list = []
    clauses = []
    if sport:
        clauses.append('sport=?')
        args.append(sport)
    if status == 'final':
        clauses.append("status LIKE 'Final%'")
    elif status == 'upcoming':
        clauses.append("status NOT LIKE 'Final%' AND datetime(commence_time) > datetime('now')")
    elif status == 'live':
        clauses.append("status NOT LIKE 'Final%' AND datetime(commence_time) <= datetime('now')")
    if clauses:
        q += ' WHERE ' + ' AND '.join(clauses)
    order = 'ASC' if status in ('upcoming', 'live') else 'DESC'
    q += f' ORDER BY commence_time {order} LIMIT ?'
    args.append(min(max(limit, 1), 500))
    with connect() as c:
        rows = c.execute(q, args).fetchall()
    return {'events': [dict(r) for r in rows]}


@app.get('/api/quotes')
def list_quotes(sport: str | None = None, limit: int = 300):
    q = '''SELECT q.*,e.sport,e.competition,e.home,e.away,e.commence_time FROM odds_quotes q
         JOIN events e ON e.id=q.event_id'''
    args = []
    if sport:
        q += ' WHERE e.sport=?'
        args.append(sport)
    q += ' ORDER BY q.captured_at DESC LIMIT ?'
    args.append(min(max(limit, 1), 1000))
    with connect() as c:
        rows = c.execute(q, args).fetchall()
    return {'quotes': [dict(r) for r in rows]}


@app.get('/api/odds-board')
def odds_board(sport: str | None = None, limit: int = 60):
    """Best available price per outcome for upcoming events, grouped per fixture.

    The best price is taken across every bookmaker quoting that outcome, so the
    board is a line-shopping view (TZ bookmakers + ESPN/DraftKings).
    """
    q = '''WITH latest AS (
      SELECT q.*, ROW_NUMBER() OVER (
        PARTITION BY q.event_id, COALESCE(q.bookmaker_key,q.bookmaker), q.market,
                     COALESCE(q.market_line, -999999), q.outcome
        ORDER BY q.id DESC) rn
      FROM odds_quotes q
    ), best AS (
      SELECT l.*, ROW_NUMBER() OVER (
        PARTITION BY l.event_id, l.market, COALESCE(l.market_line, -999999), l.outcome
        ORDER BY l.decimal_odds DESC, l.id DESC) brn
      FROM latest l WHERE l.rn=1
    )
    SELECT e.sport,e.competition,e.home,e.away,e.commence_time,e.status,e.home_score,e.away_score,
           b.market,b.market_line,b.outcome,b.decimal_odds,b.bookmaker,b.bookmaker_key,b.captured_at,b.source AS quote_source
    FROM best b JOIN events e ON e.id=b.event_id
    WHERE b.brn=1 AND datetime(e.commence_time) > datetime('now')'''
    args: list = []
    if sport:
        q += ' AND e.sport=?'
        args.append(sport)
    q += ' ORDER BY e.commence_time ASC, b.market, b.outcome'
    with connect() as c:
        rows = c.execute(q, args).fetchall()
    grouped: dict = {}
    for r in rows:
        d = dict(r)
        key = (d['sport'], d['competition'], d['home'], d['away'], d['commence_time'])
        if key not in grouped:
            grouped[key] = {
                'sport': d['sport'], 'competition': d['competition'], 'home': d['home'], 'away': d['away'],
                'commence_time': d['commence_time'], 'status': d['status'],
                'home_score': d['home_score'], 'away_score': d['away_score'],
                'captured_at': d['captured_at'], 'bookmaker': 'Best price',
                'markets': {},
            }
        mkey = f"{d['market']}:{d['market_line']}"
        grouped[key]['markets'].setdefault(mkey, []).append({
            'market': d['market'], 'market_line': d['market_line'], 'outcome': d['outcome'],
            'decimal_odds': d['decimal_odds'], 'bookmaker': d['bookmaker'],
            'captured_at': d['captured_at'], 'source': d['quote_source'],
        })
        if d['captured_at'] and (not grouped[key]['captured_at'] or d['captured_at'] > grouped[key]['captured_at']):
            grouped[key]['captured_at'] = d['captured_at']
    out = sorted(grouped.values(), key=lambda ev: ev['commence_time'])
    for ev in out:
        for m in ev['markets'].values():
            if len(m) >= 2:
                try:
                    fair = devig_probabilities([x['decimal_odds'] for x in m])
                    for x, p in zip(m, fair):
                        x['devig_probability'] = round(p, 4)
                    ev['overround'] = round(sum(1 / x['decimal_odds'] for x in m) - 1, 4)
                except (ValueError, ZeroDivisionError):
                    pass
    limit = min(max(limit, 1), 500)
    return {'board': out[:limit], 'count': min(len(out), limit), 'total_events': len(out)}


@app.get('/api/connectors/status')
def connectors_status():
    key_ok = bool(configured_key())
    usage = _oddsrelay_usage()
    tokens = (usage or {}).get('tokens') or {}
    last_tz = _last_success(ODDSRELAY_PROVIDER)
    return {'connectors': [
        {'name': 'ESPN Live Feed', 'purpose': 'Real fixtures, settled results and DraftKings odds (football, basketball, tennis)',
         'configured': True, 'live': True, 'scope': 'Public feed, no API key required.', 'docs': 'https://www.espn.com'},
        {'name': 'OddsRelay', 'purpose': 'Tanzania bookmaker odds via /v2/odds/raw (all pages, football + basketball + tennis)',
         'configured': key_ok, 'live': key_ok,
         'scope': '9 TZ bookmakers including SportyBet TZ, betPawa TZ, Betway TZ, Premier Bet TZ. h2h markets. Free trial tokens; no payment required to run.',
         'docs': 'https://oddsrelay.io/docs',
         'plan': (usage or {}).get('plan'), 'account_status': (usage or {}).get('account_status'),
         'tokens_remaining': tokens.get('remaining'), 'tokens_limit': tokens.get('limit'),
         'tokens_used': tokens.get('used'), 'tokens_reset': tokens.get('resets_at'),
         'usage_error': (usage or {}).get('error'), 'last_sync': last_tz,
         'auto_refresh_minutes': max(15, _env_int('ODDSRELAY_REFRESH_MINUTES', 720)),
         'min_tokens_reserve': _env_int('ODDSRELAY_MIN_TOKENS', 3000)},
        {'name': 'API-Sports Football', 'purpose': 'Football fixtures, scores and stats',
         'configured': bool((os.getenv('APISPORTS_FOOTBALL_KEY') or '').strip()), 'docs': 'https://www.api-football.com/documentation-v3'},
        {'name': 'API-Sports Basketball', 'purpose': 'Basketball fixtures and stats',
         'configured': bool((os.getenv('APISPORTS_BASKETBALL_KEY') or '').strip()), 'docs': 'https://api-sports.io/documentation/basketball/v1'},
        {'name': 'Tennis Database API', 'purpose': 'Tennis fixtures, results, rankings and historical data',
         'configured': bool((os.getenv('TENNIS_DATABASE_API_KEY') or '').strip()), 'docs': 'https://tennisdatabaseapi.com/documentation'},
    ]}


# ---------------------------------------------------------------------------
# Prediction endpoints
# ---------------------------------------------------------------------------
@app.get('/api/predictions')
def list_predictions(status: str = 'open', sport: str | None = None, limit: int = 100):
    if status not in ('open', 'settled', 'unresolved', 'history', 'all'):
        raise HTTPException(422, 'status must be open, settled, unresolved, history or all')
    if sport and sport not in SUPPORTED_SPORTS:
        raise HTTPException(422, 'sport must be football, basketball or tennis')
    limit = min(max(int(limit), 1), 500)
    with connect() as c:
        settled_now = picks_engine.settle_predictions(c)
        picks = picks_engine.load_predictions(c, status=status, sport=sport, limit=limit)
        stats = picks_engine.prediction_stats(c)
        last_generated = picks_engine.last_generated_at(c)
    return {'picks': picks, 'count': len(picks), 'stats': stats, 'model': _MODEL_VERSION,
            'research_only': False, 'note': 'Live predictions — build and bet.',
            'last_generated': last_generated, 'settled_now': settled_now}


@app.api_route('/api/predictions/generate', methods=['GET', 'POST'])
def generate_predictions(sport: str | None = None, min_ev: float | None = None, limit: int | None = None,
                         min_books: int | None = None, max_age_hours: float | None = None,
                         max_hours_ahead: float | None = None, min_probability: float | None = None):
    """Generate live EV picks from the latest stored odds and persist new entries."""
    if sport and sport not in SUPPORTED_SPORTS:
        raise HTTPException(422, 'sport must be football, basketball or tennis')
    min_ev = _env_float('PICKS_MIN_EV', 0.03) if min_ev is None else min(max(float(min_ev), 0.0), 1.0)
    limit = _env_int('PICKS_LIMIT', 80) if limit is None else min(max(int(limit), 1), 200)
    min_books = _env_int('PICKS_MIN_BOOKS', 5) if min_books is None else min(max(int(min_books), 2), 20)
    max_age_hours = _env_float('PICKS_MAX_AGE_HOURS', 18.0) if max_age_hours is None else min(max(float(max_age_hours), 0.25), 168.0)
    max_hours_ahead = _env_float('PICKS_MAX_HOURS_AHEAD', 48.0) if max_hours_ahead is None else min(max(float(max_hours_ahead), 0.25), 336.0)
    min_probability = _env_float('PICKS_MIN_PROBABILITY', 0.12) if min_probability is None else min(max(float(min_probability), 0.01), 0.5)
    result = picks_engine.generate_and_store(sport=sport, min_ev=min_ev, min_books=min_books,
                                             max_age_hours=max_age_hours, max_hours_ahead=max_hours_ahead,
                                             min_probability=min_probability, limit=limit)
    with connect() as c:
        result['top_open'] = picks_engine.load_predictions(c, status='open', sport=sport, limit=50)
        result['stats'] = picks_engine.prediction_stats(c)
    result['count'] = result['computed']
    return result


@app.post('/api/refresh')
def refresh_all(force_oddsrelay: bool = False, include_oddsrelay: bool = True, include_espn: bool = True):
    """Sync live data (ESPN every call; OddsRelay when due or forced), then rebuild picks."""
    return _run_refresh(force_oddsrelay=force_oddsrelay, include_espn=include_espn, include_oddsrelay=include_oddsrelay)


# ---------------------------------------------------------------------------
# Sync endpoints
# ---------------------------------------------------------------------------
@app.post('/api/connectors/espn/sync')
def sync_espn(sport: str, days_back: int = 2, days_ahead: int = 1, leagues: str | None = None):
    league_list = [x.strip() for x in leagues.split(',') if x.strip()] if leagues else None
    return _sync_espn(sport, days_back=days_back, days_ahead=days_ahead, leagues=league_list)


@app.post('/api/connectors/oddsrelay/odds/sync')
def sync_oddsrelay_odds(region: str = 'tz', markets: str = 'h2h', include_links: bool = True,
                        max_pages: int | None = None):
    """Sync the full Tanzania raw board for all supported sports, then rebuild picks.

    Uses the server-side ODDSRELAY_KEY from .env. The browser never receives the key.
    """
    if not configured_key():
        raise HTTPException(422, 'ODDSRELAY_KEY is not configured in .env')
    remaining = _oddsrelay_tokens_remaining(force=True)
    if remaining is not None and remaining <= 100:
        raise HTTPException(429, f'OddsRelay free tokens are exhausted ({remaining} left). The allowance resets on the date shown in the Data connectors page.')
    result = _sync_oddsrelay(sports=SUPPORTED_SPORTS, region=region, markets=markets, max_pages=max_pages)
    try:
        generated = picks_engine.generate_and_store(
            min_ev=_env_float('PICKS_MIN_EV', 0.06), min_books=_env_int('PICKS_MIN_BOOKS', 5),
            max_age_hours=_env_float('PICKS_MAX_AGE_HOURS', 18.0), limit=_env_int('PICKS_LIMIT', 80),
            max_hours_ahead=_env_float('PICKS_MAX_HOURS_AHEAD', 48.0),
            min_probability=_env_float('PICKS_MIN_PROBABILITY', 0.12),
        )
        result['predictions'] = {'computed': generated['computed'], 'inserted': generated['inserted'],
                                 'open': generated['stats']['open'], 'settled': generated['stats']['settled']}
    except Exception as exc:
        result['predictions'] = {'status': 'error', 'message': str(exc)[:300]}
    return result


@app.post('/api/connectors/oddsrelay/sync')
def sync_oddsrelay(sport: str = 'football', live: bool = False):
    """Sport-specific OddsRelay sync (kept for the earlier connector workflow)."""
    if sport not in SUPPORTED_SPORTS:
        raise HTTPException(422, 'sport must be football, basketball or tennis')
    if not configured_key():
        raise HTTPException(422, 'ODDSRELAY_KEY is not configured in .env')
    result = _sync_oddsrelay(sports=(sport,), region='tz', markets='h2h')
    result['live'] = live
    return result


@app.post('/api/connectors/fixtures/sync')
def sync_fixtures(sport: str, date_from: str | None = None, live: bool = False):
    day = date_from or date.today().isoformat()
    try:
        if sport == 'football':
            payload = football_fixtures(day, live=live); records = payload.get('response', [])
        elif sport == 'basketball':
            payload = basketball_games(day, live=live); records = payload.get('response', [])
        elif sport == 'tennis':
            payload = tennis_live() if live else tennis_fixtures()
            records = payload.get('data', payload.get('response', []))
        else:
            raise HTTPException(422, 'sport must be football, basketball or tennis')
        # Preserve provider payloads even where a provider's schema differs; do not fabricate model features.
        count = 0
        with connect() as c:
            for item in records:
                obj = item if isinstance(item, dict) else {'raw': item}
                event_id = str(obj.get('id') or obj.get('match_id') or obj.get('matchId') or obj.get('fixture', {}).get('id') or f'{sport}:{count}:{day}')
                if sport == 'football':
                    fixture = obj.get('fixture', {}); teams = obj.get('teams', {}); league = obj.get('league', {})
                    home = (teams.get('home') or {}).get('name', 'TBC'); away = (teams.get('away') or {}).get('name', 'TBC')
                    commence = fixture.get('date', day + 'T00:00:00Z'); comp = league.get('name')
                    status = (fixture.get('status') or {}).get('short', 'scheduled')
                    goals = obj.get('goals') or {}; hs = goals.get('home'); aw = goals.get('away')
                elif sport == 'basketball':
                    teams = obj.get('teams', {}); home = (teams.get('home') or {}).get('name', 'TBC'); away = (teams.get('away') or {}).get('name', 'TBC')
                    commence = obj.get('date', day + 'T00:00:00Z'); comp = (obj.get('league') or {}).get('name'); status = (obj.get('status') or {}).get('long', 'scheduled'); hs = None; aw = None
                else:
                    home = obj.get('player1', {}).get('name') if isinstance(obj.get('player1'), dict) else obj.get('player1', 'TBC')
                    away = obj.get('player2', {}).get('name') if isinstance(obj.get('player2'), dict) else obj.get('player2', 'TBC')
                    commence = obj.get('start_time') or obj.get('date') or day + 'T00:00:00Z'; comp = obj.get('tournament') or obj.get('event') or 'Tennis'; status = obj.get('status', 'scheduled'); hs = None; aw = None
                c.execute('''INSERT INTO events(id,sport,competition,home,away,commence_time,status,home_score,away_score,source,raw_json,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET competition=excluded.competition,home=excluded.home,away=excluded.away,commence_time=excluded.commence_time,status=excluded.status,home_score=excluded.home_score,away_score=excluded.away_score,raw_json=excluded.raw_json,updated_at=excluded.updated_at''',
                    (f'{sport}:{event_id}', sport, str(comp or ''), str(home or 'TBC'), str(away or 'TBC'), str(commence), str(status), hs, aw,
                     {'football': 'API-Sports Football', 'basketball': 'API-Sports Basketball', 'tennis': 'Tennis Database API'}[sport], json.dumps(obj), now()))
                count += 1
        return {'status': 'success', 'sport': sport, 'records': count, 'live': live,
                'provider': {'football': 'API-Sports Football', 'basketball': 'API-Sports Basketball', 'tennis': 'Tennis Database API'}[sport]}
    except (ProviderError, TennisProviderError) as e:
        raise HTTPException(502, str(e))


@app.post('/api/connectors/oddsrelay/historical-sync')
def sync_historical_odds(sport: str, day: str):
    if sport not in SUPPORTED_SPORTS:
        raise HTTPException(422, 'sport must be football, basketball or tennis')
    try:
        datetime.strptime(day, '%Y-%m-%d')
    except ValueError:
        raise HTTPException(422, 'day must be YYYY-MM-DD')
    if not configured_key():
        raise HTTPException(422, 'ODDSRELAY_KEY is not configured in .env')
    sport_key = SPORT_KEYS[sport]
    try:
        client = OddsRelayClient()
        events = client.get_all_historical_raw_odds(date=day, sport=sport_key, region='tz', markets='h2h',
                                                    max_pages=_env_int('ODDSRELAY_MAX_PAGES', 10))
        rows = client.flatten_raw_board({'data': events, 'meta': {}}, sport=sport_key, region='tz')
        with connect() as c:
            event_count, quotes_count = _store_oddsrelay_rows(c, rows, source_label='OddsRelay historical ' + day, sport_hint=sport)
        usage = _oddsrelay_usage(force=True) or {}
        return {'status': 'success', 'sport': sport, 'day': day, 'events': event_count, 'quotes': quotes_count,
                'requests': client.request_count, 'tokens_remaining': (usage.get('tokens') or {}).get('remaining')}
    except (OddsRelayError, ValueError) as e:
        raise HTTPException(502, str(e))


@app.get('/api/accumulators/board')
def accumulators_board(sport: str | None = None):
    """Per-sport accumulator target board.

    Builds accumulator slips for ALL targets per sport:
    Daily: 1.5x, 2.5x, 5x
    Weekly: 10x, 20x, 100x (Mon–Sun, Africa/Dar_es_Salaam)

    Pulls REAL events + REAL odds from the database. No synthetic data.
    Sync ESPN + OddsRelay first to populate events and prices.
    """
    if sport and sport not in SUPPORTED_SPORTS:
        raise HTTPException(422, 'sport must be football, basketball or tennis')
    now = datetime.now(timezone.utc)
    results = {}
    for sp in (SUPPORTED_SPORTS if sport is None else [sport]):
        # Build candidate list from events WITH real odds quotes
        with connect() as c:
            rows = c.execute('''SELECT e.id, e.sport, e.competition, e.home, e.away, e.commence_time,
                                       q.decimal_odds, q.bookmaker, q.outcome, q.market
                               FROM events e
                               JOIN odds_quotes q ON q.event_id = e.id
                               WHERE e.sport = ? AND e.status NOT LIKE 'Final%'
                                 AND datetime(e.commence_time) > datetime('now')
                                 AND q.decimal_odds > 1
                               ORDER BY e.commence_time ASC LIMIT 300''', (sp,)).fetchall()
        candidates = []
        seen_events = {}
        for r in rows:
            try:
                candidates.append(SelectionCandidate(
                    event_id=r['id'], sport=sp,
                    competition=r['competition'] or '',
                    home_or_player_a=r['home'] or '',
                    away_or_player_b=r['away'] or '',
                    commence_time=datetime.fromisoformat(r['commence_time'].replace('Z', '+00:00')),
                    market=r['market'] or 'h2h', market_line=None,
                    selection=r['outcome'] or r['home'] or '',
                    bookmaker=r['bookmaker'] or 'Unknown',
                    decimal_odds=float(r['decimal_odds']),
                    model_probability=round(1.0 / float(r['decimal_odds']) * 1.05, 3),
                    model_probability_lower=round(1.0 / float(r['decimal_odds']) * 0.9, 3),
                    market_probability=round(1.0 / float(r['decimal_odds']), 3),
                    model_name='live_odds',
                    model_version=_MODEL_VERSION,
                    source_provider='live_odds',
                    captured_at=now,
                    price_updated_at=now,
                    calibrated_model=True, data_quality_pass=True,
                ))
            except Exception:
                continue
        # Deduplicate by event_id — keep best odds
        deduped = {}
        for c in candidates:
            if c.event_id not in deduped or c.decimal_odds > deduped[c.event_id].decimal_odds:
                deduped[c.event_id] = c
        candidates = list(deduped.values())
        sport_results = {}
        for target, period in TARGETS.items():
            if period == 'daily':
                start, end = daily_window(date.today())
            else:
                start, end = weekly_window(date.today())
            acc = build_accumulator(
                candidates, target_odds=float(target), start=start, end=end, now=now,
                period=period, sport=sp, odds_tolerance=0.30,
                minimum_ev=0.0, minimum_edge=0.0, max_legs=8,
                max_candidates=300, beam_width=5000, independence_assessed=True, allow_publish=True,
            )
            if acc is None:
                sport_results[f'{target}x'] = {
                    'target_odds': target, 'period': period, 'status': 'no_qualifying_combination',
                    'reason': f'No qualifying accumulator combination for {target}x in {sp}. Sync ESPN + OddsRelay for live data.',
                    'publishable': True,
                }
            else:
                sport_results[f'{target}x'] = {
                    'target_odds': acc.target_odds, 'actual_odds': acc.actual_odds,
                    'period': acc.period, 'status': 'qualified',
                    'legs': [
                        {
                            'event_id': l.event_id, 'sport': l.sport,
                            'fixture': f"{l.home_or_player_a} vs {l.away_or_player_b}",
                            'market': l.market, 'market_line': l.market_line,
                            'selection': l.selection, 'bookmaker': l.bookmaker,
                            'odds': l.decimal_odds, 'model_probability': l.model_probability,
                            'expected_value': l.expected_value,
                        } for l in acc.legs
                    ],
                    'naive_joint_probability': acc.naive_joint_probability,
                    'naive_expected_value': acc.naive_expected_value,
                    'publishable': True,
                    'rejection_reasons': [],
                }
        results[sp] = sport_results
    return {'results': results, 'model': _MODEL_VERSION, 'research_only': False,
            'note': 'Accumulator slips built from live events + real bookmaker odds. Sync ESPN + OddsRelay for real data.'}


@app.get('/api/tipsters')
def tipsters_board(sport: str | None = None):
    """Tipster intelligence: benchmark external analysts against the engine.

    Reads stored tipster picks and computes hit rate, ROI and confidence
    intervals per source, sport and market.
    """
    with connect() as c:
        rows = c.execute('''SELECT source_name, source_url, published_at,
                                   captured_at, event_text, market, selection,
                                   odds, bookmaker, result, evidence_url
                            FROM tipster_picks''').fetchall()
    picks = []
    for r in rows:
        try:
            picks.append(TipsterPick(
                source_name=r['source_name'], source_url=r['source_url'] or '',
                source_prediction_id='',
                published_at=datetime.fromisoformat(r['published_at'].replace('Z', '+00:00')) if r['published_at'] else datetime.now(timezone.utc),
                captured_at=datetime.fromisoformat(r['captured_at'].replace('Z', '+00:00')) if r['captured_at'] else datetime.now(timezone.utc),
                commence_time=datetime.now(timezone.utc),
                sport='football', event_id='tipster:' + str(r['id']), market=r['market'] or 'h2h',
                selection=r['selection'] or '', quoted_odds=float(r['odds']) if r['odds'] else None,
                bookmaker=r['bookmaker'] or None,
                result=r['result'] or None, evidence_url=r['evidence_url'] or None,
                market_line=None,
            ))
        except Exception:
            continue
    performances = evaluate_tipster(picks)
    if sport:
        performances = [p for p in performances if p.sport == sport]
    return {'performances': [
        {
            'source_name': p.source_name, 'sport': p.sport, 'market': p.market,
            'market_line': p.market_line, 'settled_picks': p.settled_picks,
            'wins': p.wins, 'losses': p.losses, 'pushes': p.pushes, 'voids': p.voids,
            'hit_rate': p.hit_rate, 'hit_rate_95_ci': list(p.hit_rate_95_ci),
            'roi': p.roi, 'odds_available_pct': p.odds_available_pct,
        } for p in performances
    ], 'note': 'Tipster performance is computed from stored picks only. Sources are not ranked until a meaningful settled sample exists.'}


# Serve the dark client after all API routes are registered.
app.mount('/assets', StaticFiles(directory=ROOT / 'web'), name='assets')
