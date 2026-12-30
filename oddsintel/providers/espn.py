"""Public ESPN scoreboard feed: real fixtures, results and DraftKings prices. No API key required."""
from __future__ import annotations
import json
from datetime import datetime, timezone
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode

BASE = 'https://site.web.api.espn.com/apis/site/v2/sports'
SPORT_PATH = {'football': 'soccer', 'basketball': 'basketball', 'tennis': 'tennis'}

LEAGUES = {
    'football': {
        'eng.1': 'English Premier League',
        'esp.1': 'Spanish LaLiga',
        'ita.1': 'Italian Serie A',
        'ger.1': 'German Bundesliga',
        'fra.1': 'French Ligue 1',
        'uefa.champions': 'UEFA Champions League',
        'uefa.europa': 'UEFA Europa League',
        'eng.2': 'English Championship',
    },
    'basketball': {
        'nba': 'NBA',
        'wnba': 'WNBA',
    },
    'tennis': {
        'atp': 'ATP Tour',
        'wta': 'WTA Tour',
    },
}

class EspnProviderError(RuntimeError):
    pass


def american_to_decimal(value) -> float | None:
    """Convert an American price ('-130', '+250', 255) to decimal odds."""
    if value in (None, '', 0):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if n > 0:
        return round(1 + n / 100, 4)
    if n < 0:
        return round(1 + 100 / abs(n), 4)
    return None


def _get_json(url: str, timeout: int = 15) -> dict:
    req = Request(url, headers={'User-Agent': 'Mozilla/5.0', 'Accept': 'application/json'})
    try:
        with urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except HTTPError as e:
        raise EspnProviderError(f'ESPN HTTP {e.code}') from e
    except (URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
        raise EspnProviderError(str(e)) from e


def fetch_scoreboard(sport: str, day: str, league: str) -> dict:
    """Fetch one league/date scoreboard. day must be YYYYMMDD."""
    if sport not in SPORT_PATH:
        raise EspnProviderError(f'Unsupported sport: {sport}')
    url = f'{BASE}/{SPORT_PATH[sport]}/{league}/scoreboard?' + urlencode({'dates': day})
    return _get_json(url)


def _team_name(comp: dict) -> str:
    return (
        (comp.get('team') or {}).get('displayName')
        or (comp.get('athlete') or {}).get('displayName')
        or comp.get('name')
        or 'TBC'
    )


def _status_name(status: dict | None) -> str:
    st = (status or {}).get('type') or {}
    name = st.get('name') or 'STATUS_SCHEDULED'
    if st.get('completed') or name == 'STATUS_FINAL':
        return 'Final'
    if name == 'STATUS_IN_PROGRESS':
        return 'Live'
    if name.startswith('STATUS_'):
        return name[7:].replace('_', ' ').title()
    return name


def _price(node) -> str | int | float | None:
    """Unwrap ESPN nested price structures: {close:{odds:'+400'}}, {odds:255}, or scalar."""
    if isinstance(node, dict):
        if 'odds' in node:
            return node['odds']
        for key in ('close', 'current', 'open'):
            if key in node:
                return _price(node[key])
        return None
    return node


def _parse_odds(comp: dict, home: str, away: str, captured: str, league_name: str) -> list[dict]:
    """Extract moneyline (h2h) and total quotes from ESPN/DraftKings odds block."""
    quotes = []
    block = comp.get('odds') or []
    if not isinstance(block, list) or not block:
        return quotes
    o = block[0] or {}
    bookmaker = ((o.get('provider') or {}).get('displayName')
                 or (o.get('provider') or {}).get('name') or 'DraftKings')
    ml = o.get('moneyline') or {}
    draw_ml = _price(((o.get('drawOdds') or {}).get('moneyLine')))
    lines = [
        ('home', home, _price(ml.get('home'))),
        ('away', away, _price(ml.get('away'))),
        ('draw', 'Draw', _price(ml.get('draw')) or draw_ml),
    ]
    for outcome, label, price in lines:
        dec = american_to_decimal(price)
        if dec and dec > 1.0:
            quotes.append({
                'bookmaker': bookmaker, 'bookmaker_key': 'draftkings', 'market': 'h2h',
                'market_line': None, 'outcome': label, 'decimal_odds': dec,
                'captured_at': captured, 'price_updated_at': captured,
                'region': 'us', 'source': f'ESPN/DraftKings ({league_name})',
            })
    total = o.get('total') or {}
    line = o.get('overUnder')
    for side in ('over', 'under'):
        dec = american_to_decimal(_price(total.get(side)))
        if dec and dec > 1.0:
            quotes.append({
                'bookmaker': bookmaker, 'bookmaker_key': 'draftkings', 'market': 'totals',
                'market_line': float(line) if line is not None else None,
                'outcome': side.capitalize(), 'decimal_odds': dec,
                'captured_at': captured, 'price_updated_at': captured,
                'region': 'us', 'source': f'ESPN/DraftKings ({league_name})',
            })
    return quotes


def _normalize_competition(item: dict, sport: str, competition: str, event_date: str, captured: str) -> dict | None:
    competitors = item.get('competitors') or []
    home = next((c for c in competitors if c.get('homeAway') == 'home'), None)
    away = next((c for c in competitors if c.get('homeAway') == 'away'), None)
    if not home and len(competitors) >= 2:
        home, away = competitors[0], competitors[1]
    if not home or not away:
        return None
    home_name, away_name = _team_name(home), _team_name(away)
    if 'TBC' in (home_name, away_name):
        return None
    status = _status_name(item.get('status'))
    if status == 'Scheduled':
        home_score = away_score = None
    else:
        home_score = home.get('score')
        away_score = away.get('score')
        try:
            home_score = int(home_score) if home_score not in (None, '') else None
            away_score = int(away_score) if away_score not in (None, '') else None
        except (TypeError, ValueError):
            home_score = away_score = None
    if sport == 'tennis' and status == 'Final':
        # Tennis uses winner flags instead of numeric set scores in this endpoint.
        winner = next((c for c in competitors if c.get('winner')), None)
        wname = _team_name(winner) if winner else ''
        status = f'Final · {wname}'
        home_score = away_score = None
    eid = f"espn:{sport}:{item.get('id') or item.get('uid') or (competition + home_name + away_name + event_date)}"
    return {
        'event': {
            'id': eid, 'sport': sport, 'competition': competition,
            'home': home_name, 'away': away_name,
            'commence_time': item.get('date') or item.get('startDate') or event_date,
            'status': status, 'home_score': home_score, 'away_score': away_score,
            'source': 'ESPN', 'raw_json': json.dumps(item),
            'updated_at': captured,
        },
        'quotes': _parse_odds(item, home_name, away_name, captured, competition),
    }


def parse_scoreboard(payload: dict, sport: str) -> list[dict]:
    """Return normalized event + quote records from an ESPN scoreboard payload."""
    captured = datetime.now(timezone.utc).isoformat()
    event_date = (payload.get('day') or datetime.now(timezone.utc).strftime('%Y-%m-%d'))
    league_name = ((payload.get('leagues') or [{}])[0].get('name')
                   or payload.get('name') or sport.title())
    out = []
    for ev in payload.get('events') or []:
        if sport == 'tennis' and ev.get('groupings'):
            for g in ev['groupings']:
                gname = (g.get('grouping') or {}).get('displayName') or league_name
                comp_name = f"{ev.get('name', league_name)} · {gname}"
                for c in g.get('competitions') or []:
                    rec = _normalize_competition(c, sport, comp_name, event_date, captured)
                    if rec:
                        out.append(rec)
        else:
            for c in ev.get('competitions') or []:
                rec = _normalize_competition(c, sport, league_name, event_date, captured)
                if rec:
                    out.append(rec)
    return out


def pull(sport: str, days: str | list[str], leagues: list[str] | None = None, workers: int = 10):
    """Pull multiple dates/leagues concurrently, tolerating individual 4xx/empty responses."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    if isinstance(days, str):
        days = [days]
    league_list = leagues or list(LEAGUES.get(sport, {}).keys())
    jobs = [(day, league) for day in days for league in league_list]
    records, errors = [], []

    def _one(job):
        day, league = job
        try:
            return day, league, fetch_scoreboard(sport, day, league)
        except EspnProviderError as e:
            raise EspnProviderError(f'{league} {day}: {e}') from e

    with ThreadPoolExecutor(max_workers=min(max(workers, 1), 16)) as pool:
        futures = [pool.submit(_one, job) for job in jobs]
        for fut in as_completed(futures):
            try:
                d, l, payload = fut.result()
                records.extend(parse_scoreboard(payload, sport))
            except EspnProviderError as e:
                errors.append(str(e))
            except Exception as e:
                errors.append(str(e))
    return records, errors, len(jobs)
