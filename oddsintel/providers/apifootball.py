"""API-Sports/API-Football server-side request helper."""
from __future__ import annotations
import json, os
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

class ApiFootballClient:
    BASE_URL = "https://v3.football.api-sports.io"
    def __init__(self, api_key: str | None = None, timeout: int = 25):
        self.api_key = api_key or os.getenv("APISPORTS_FOOTBALL_KEY")
        if not self.api_key:
            raise ValueError("Set APISPORTS_FOOTBALL_KEY in the server environment.")
        self.timeout = timeout
    def get(self, endpoint: str, params: dict[str, str | int] | None = None) -> dict:
        endpoint = endpoint.lstrip("/")
        url = f"{self.BASE_URL}/{endpoint}"
        if params: url += "?" + urlencode(params)
        req = Request(url, headers={"x-apisports-key": self.api_key, "Accept": "application/json"})
        try:
            with urlopen(req, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            raise RuntimeError(f"API-Football HTTP {exc.code}: {exc.read().decode('utf-8',errors='replace')[:1000]}") from exc
        except (URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"API-Football request failed: {exc}") from exc
