"""Tennis Database API adapter; free key supports fixtures/results with a 50-call daily quota."""
from __future__ import annotations
import os, json
from urllib.request import Request, urlopen
from urllib.parse import urlencode
from urllib.error import HTTPError, URLError

BASE='https://api.tennisdatabaseapi.com/v1'
class TennisProviderError(RuntimeError): pass

def get(path, params=None):
    key=os.getenv('TENNIS_DATABASE_API_KEY')
    if not key: raise TennisProviderError('TENNIS_DATABASE_API_KEY is not configured.')
    url=BASE+path+('?' + urlencode(params or {}) if params else '')
    req=Request(url, headers={'Authorization':f'Bearer {key}','Accept':'application/json'})
    try:
        with urlopen(req, timeout=25) as r: return json.loads(r.read().decode())
    except HTTPError as e: raise TennisProviderError(f'Tennis API HTTP {e.code}: {e.read().decode(errors="replace")[:500]}') from e
    except (URLError, TimeoutError, json.JSONDecodeError) as e: raise TennisProviderError(str(e)) from e

def fixtures(): return get('/fixtures', {'per_page':100})
def live(): return get('/live', {'per_page':100})
def yesterday_results(tour='men'): return get('/results/yesterday', {'tour':tour,'per_page':100})
def freshness(): return get('/freshness')
