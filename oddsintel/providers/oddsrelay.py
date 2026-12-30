"""Server-side OddsRelay raw-feed client.

Only downloads and normalises feed records. It does not infer probabilities.
Business/public display requires a suitable commercial order.

The free trial plan has a finite token allowance. ``usage()`` reads the
remaining balance without spending tokens, and every response's ``X-Tokens-*``
headers are captured in ``last_tokens`` so callers can budget syncs.
"""
from __future__ import annotations

import gzip
import json
import os
import re
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

BASE_URL = "https://api.oddsrelay.io"

# OddsRelay says "soccer"; the dashboard calls it "football".
SPORT_KEYS = {"football": "soccer", "basketball": "basketball", "tennis": "tennis"}
_KEY_SPORT = {"soccer": "football", "basketball": "basketball", "tennis": "tennis"}


class OddsRelayError(RuntimeError):
    pass


def configured_key() -> str:
    """Return the configured key, treating placeholder values as missing."""
    key = (os.getenv("ODDSRELAY_KEY") or "").strip()
    if not key or key.upper() in {"EMPTY", "CHANGE_ME", "YOUR_KEY"}:
        return ""
    return key


def sport_from_key(sport_key: str | None, fallback: str | None = None) -> str | None:
    """Map an OddsRelay sport key (e.g. soccer_epl) to our canonical sport."""
    if sport_key:
        prefix = str(sport_key).split("_", 1)[0].lower()
        if prefix in _KEY_SPORT:
            return _KEY_SPORT[prefix]
    if fallback:
        return _KEY_SPORT.get(str(fallback).lower(), str(fallback))
    return None


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return str(value).replace("\ufffd", " ").strip()


def _norm_name(value: Any) -> str:
    text = _clean(value).lower()
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    # A few common provider/scoreboard abbreviations.
    tokens = ["united" if t == "utd" else "manchester" if t == "man" else t for t in text.split()]
    return " ".join(tokens)


def _name_similarity(a: Any, b: Any) -> float:
    na, nb = _norm_name(a), _norm_name(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if na in nb or nb in na:
        return 0.92
    ta, tb = set(na.split()), set(nb.split())
    jaccard = len(ta & tb) / max(1, len(ta | tb))
    ratio = SequenceMatcher(None, na, nb).ratio()
    return max(jaccard, ratio)


def _infer_side(name: str, home: str, away: str, market: str) -> str | None:
    """Infer home/away/draw or over/under when the feed omits ``side``."""
    text = _clean(name).lower()
    if market.startswith("h2h") or market in {"moneyline", "match_winner"}:
        if text in {"draw", "tie"}:
            return "draw"
        sh, sa = _name_similarity(name, home), _name_similarity(name, away)
        if sh >= 0.72 and sh >= sa:
            return "home"
        if sa >= 0.72 and sa > sh:
            return "away"
    if market in {"over_under", "totals", "over_under_lay"}:
        if text.startswith("over"):
            return "over"
        if text.startswith("under"):
            return "under"
    return None


def _format_line(point: Any) -> str:
    if point is None:
        return ""
    try:
        number = float(point)
        return str(int(number)) if number.is_integer() else f"{number:g}"
    except (TypeError, ValueError):
        return str(point)


class OddsRelayClient:
    def __init__(self, api_key: str | None = None, base_url: str = BASE_URL, timeout: int = 25):
        self.api_key = (api_key or configured_key() or "").strip()
        if not self.api_key:
            raise ValueError("Set ODDSRELAY_KEY in the server environment.")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.last_tokens: dict[str, Any] = {}
        self.request_count = 0

    # ------------------------------------------------------------------ HTTP
    def _request_json(self, url: str) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "x-api-key": self.api_key,
            "Accept-Encoding": "gzip",
            "Accept": "application/json",
        }
        req = Request(url, headers=headers)
        self.request_count += 1
        try:
            with urlopen(req, timeout=self.timeout) as response:
                self._capture_headers(response.headers)
                raw = response.read()
                if response.headers.get("Content-Encoding", "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8"))
        except HTTPError as exc:
            self._capture_headers(exc.headers)
            body = exc.read().decode("utf-8", errors="replace")[:1500]
            try:
                payload = json.loads(body)
                code = (payload.get("error") or {}).get("code")
                message = (payload.get("error") or {}).get("message") or body
                if payload.get("cost") is not None:
                    message = f"{message} (cost {payload.get('cost')}, remaining {payload.get('remaining')})"
                raise OddsRelayError(f"OddsRelay HTTP {exc.code}: {code + ' - ' if code else ''}{message}") from exc
            except json.JSONDecodeError:
                raise OddsRelayError(f"OddsRelay HTTP {exc.code}: {body}") from exc
        except (URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise OddsRelayError(f"OddsRelay request failed: {exc}") from exc

    def _capture_headers(self, headers) -> None:
        if headers is None:
            return
        mapping = {
            "X-Tokens-Cost": "cost", "X-Tokens-Used": "used",
            "X-Tokens-Remaining": "remaining", "X-Tokens-Limit": "limit",
            "X-Tokens-Reset": "reset",
        }
        captured = {}
        for header, key in mapping.items():
            value = headers.get(header)
            if value is None:
                continue
            captured[key] = value if key == "reset" else (int(value) if str(value).lstrip("-").isdigit() else value)
        if captured:
            self.last_tokens = captured

    # ---------------------------------------------------------------- routes
    def get_raw_odds(self, *, sport: str | None = None, region: str = "tz", markets: str = "h2h",
                     bookmakers: str | None = None, commence_from: str | None = None,
                     commence_to: str | None = None, quote: bool = False,
                     cursor: str | None = None, in_play: bool | None = None,
                     include_read_times: bool = True, include_links: bool = False) -> dict[str, Any]:
        """Fetch one page of raw odds.

        Matches: curl --compressed -H 'Authorization: Bearer $KEY' \\
          'https://api.oddsrelay.io/v2/odds/raw?region=tz&includeLinks=true'
        """
        params: dict[str, str] = {"region": region, "markets": markets}
        if sport:
            params["sports"] = sport
        if bookmakers:
            params["bookmakers"] = bookmakers
        if commence_from:
            params["commenceTimeFrom"] = commence_from
        if commence_to:
            params["commenceTimeTo"] = commence_to
        if quote:
            params["quote"] = "true"
        if cursor:
            params["cursor"] = cursor
        if in_play is not None:
            params["inPlay"] = "true" if in_play else "false"
        if include_read_times:
            params["includeReadTimes"] = "true"
        if include_links:
            params["includeLinks"] = "true"
        url = f"{self.base_url}/v2/odds/raw?{urlencode(params)}"
        return self._request_json(url)

    def get_all_raw_odds(self, *, sport: str, region: str = "tz", markets: str = "h2h",
                         bookmakers: str | None = None, commence_from: str | None = None,
                         commence_to: str | None = None, max_pages: int = 20,
                         in_play: bool | None = None) -> list[dict[str, Any]]:
        """Fetch every page of the raw board. Cursor lifetime is short; process promptly."""
        all_events: dict[str, dict[str, Any]] = {}
        cursor = None
        seen_cursors: set[str] = set()
        for _ in range(max(1, int(max_pages))):
            page = self.get_raw_odds(sport=sport, region=region, markets=markets,
                                     bookmakers=bookmakers, commence_from=commence_from,
                                     commence_to=commence_to, cursor=cursor, in_play=in_play)
            for event in page.get("data", []):
                if event.get("id"):
                    all_events[event["id"]] = event
            cursor = (page.get("meta") or {}).get("next_cursor")
            if not cursor or cursor in seen_cursors:
                break
            seen_cursors.add(cursor)
        return list(all_events.values())

    def get_historical_raw_odds(self, *, date: str, sport: str, region: str = "tz", markets: str = "h2h",
                                bookmakers: str | None = None, cursor: str | None = None) -> dict[str, Any]:
        """Fetch one historical snapshot for a UTC date; provider quota may apply."""
        params: dict[str, str] = {"date": date, "sports": sport, "region": region, "markets": markets,
                                  "bookmakersOnly": "true"}
        if bookmakers:
            params["bookmakers"] = bookmakers
        if cursor:
            params["cursor"] = cursor
        return self._request_json(f"{self.base_url}/v2/historical/odds/raw?{urlencode(params)}")

    def get_all_historical_raw_odds(self, *, date: str, sport: str, region: str = "tz", markets: str = "h2h",
                                    bookmakers: str | None = None, max_pages: int = 20) -> list[dict[str, Any]]:
        """Fetch every historical page for a date."""
        events: dict[str, dict[str, Any]] = {}
        cursor = None
        seen: set[str] = set()
        for _ in range(max(1, int(max_pages))):
            page = self.get_historical_raw_odds(date=date, sport=sport, region=region, markets=markets,
                                                bookmakers=bookmakers, cursor=cursor)
            for event in page.get("data", []):
                if event.get("id"):
                    events[event["id"]] = event
            cursor = (page.get("meta") or {}).get("next_cursor")
            if not cursor or cursor in seen:
                break
            seen.add(cursor)
        return list(events.values())

    def usage(self) -> dict[str, Any]:
        """Token allowance and plan. Costs no tokens."""
        return self._request_json(f"{self.base_url}/v2/usage")

    # ----------------------------------------------------------- normalising
    @staticmethod
    def flatten_raw_board(payload: dict[str, Any], *, sport: str, region: str = "tz") -> list[dict[str, Any]]:
        """Flatten documented raw-board JSON into one row per outcome price.

        Outcomes are canonicalised per event so different bookmaker spellings
        ("Finland", "Finland U20") line up: h2h outcomes become the event's
        home team, ``Draw`` or the away team; over/under outcomes become
        ``Over <line>`` / ``Under <line>``. ``outcome_side`` keeps the machine
        readable side (home/away/draw/over/under).
        """
        rows: list[dict[str, Any]] = []
        provider_processed_at = (payload.get("meta") or {}).get("processed_at")
        captured_at = datetime.now(timezone.utc).isoformat()
        for event in payload.get("data", []):
            home = _clean(event.get("home_team")) or "Home"
            away = _clean(event.get("away_team")) or "Away"
            event_sport = sport_from_key(event.get("sport_key"), sport) or sport
            for bookmaker in event.get("bookmakers", []):
                for market in bookmaker.get("markets", []):
                    market_key = str(market.get("key") or "unknown").lower()
                    for outcome in market.get("outcomes", []):
                        price = outcome.get("price")
                        if price is None:
                            continue
                        try:
                            decimal_odds = float(price)
                        except (TypeError, ValueError):
                            continue
                        if decimal_odds <= 1.0:
                            continue
                        side = str(outcome.get("side") or "").strip().lower() or None
                        point = outcome.get("point", market.get("line"))
                        if market_key == "h2h":
                            if side not in {"home", "away", "draw"}:
                                side = _infer_side(outcome.get("name") or "", home, away, market_key)
                            if side == "draw":
                                label = "Draw"
                            elif side == "home":
                                label = home
                            elif side == "away":
                                label = away
                            else:
                                continue  # cannot map this outcome safely
                        elif market_key in {"over_under", "totals"}:
                            if side not in {"over", "under"}:
                                side = _infer_side(outcome.get("name") or "", home, away, market_key)
                            if side not in {"over", "under"}:
                                continue
                            label = f"{'Over' if side == 'over' else 'Under'} {_format_line(point)}".strip()
                        else:
                            # Other markets: keep the provider label and side if given.
                            label = _clean(outcome.get("name")) or "Outcome"
                        rows.append({
                            "event_id": event.get("id"),
                            "sport": event_sport,
                            "sport_key": event.get("sport_key", sport),
                            "competition": event.get("sport_title"),
                            "commence_time": event.get("commence_time"),
                            "home_team": event.get("home_team"),
                            "away_team": event.get("away_team"),
                            "bookmaker_key": bookmaker.get("key"),
                            "bookmaker": bookmaker.get("title"),
                            "bookmaker_updated_at": bookmaker.get("last_update"),
                            "market": market_key,
                            "market_line": point,
                            "market_updated_at": market.get("last_update") or bookmaker.get("last_update"),
                            "provider_processed_at": provider_processed_at,
                            "outcome": label,
                            "outcome_side": side,
                            "decimal_odds": decimal_odds,
                            "captured_at": captured_at,
                            "price_updated_at": market.get("last_update") or bookmaker.get("last_update"),
                            "region": region,
                        })
        return rows
