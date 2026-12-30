"""API-Sports fixtures/results adapters. Keys stay server-side."""
from __future__ import annotations
import os, json
from urllib.request import Request, urlopen
from urllib.parse import urlencode
from urllib.error import HTTPError, URLError

class ProviderError(RuntimeError): pass

def get_json(url, key, timeout=25):
    req = Request(url, headers={'x-apisports-key': key, 'Accept': 'application/json'})
    try:
        with urlopen(req, timeout=timeout) as r: return json.loads(r.read().decode())
    except HTTPError as e: raise ProviderError(f'API-Sports HTTP {e.code}: {e.read().decode(errors="replace")[:500]}') from e
    except (URLError, TimeoutError, json.JSONDecodeError) as e: raise ProviderError(str(e)) from e

def football_fixtures(date: str|None=None, live: bool=False):
    key=os.getenv('APISPORTS_FOOTBALL_KEY')
    if not key: raise ProviderError('APISPORTS_FOOTBALL_KEY is not configured.')
    params={'timezone':'Africa/Dar_es_Salaam'}
    if live: params['live']='all'
    elif date: params['date']=date
    return get_json('https://v3.football.api-sports.io/fixtures?'+urlencode(params), key)

def basketball_games(date: str|None=None, live: bool=False):
    key=os.getenv('APISPORTS_BASKETBALL_KEY')
    if not key: raise ProviderError('APISPORTS_BASKETBALL_KEY is not configured.')
    params={'live':'all'} if live else {'date':date or ''}
    return get_json('https://v1.basketball.api-sports.io/games?'+urlencode(params), key)
