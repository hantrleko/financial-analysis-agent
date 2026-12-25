"""
Optional daily post mentions and sentiment for watchlist symbols, from AssetFeed.

API reference: https://assetfeed.com/market-data/api?utm_source=github&utm_medium=pr&utm_campaign=integrations&utm_content=financial-analysis-agent
Only used when ASSETFEED_API_KEY is set. No streamlit dependency.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

import requests

logger = logging.getLogger(__name__)

API_URL = "https://api.assetfeed.com/api/v2/"
KEY_ENV = "ASSETFEED_API_KEY"
DAYS_ENV = "ASSETFEED_DAYS"
DEFAULT_DAYS = 7
# The periods get_chart_data accepts. How many of them a key may ask for depends on the account.
ALLOWED_DAYS = (3, 7, 14, 30, 90, 180, 365)
MAX_SYMBOLS = 10
TIMEOUT = 15

_US_TICKER = re.compile(r"^[A-Z]{1,5}(-[A-Z])?$")
# Yahoo writes coins as BTC-USD.
_COIN = re.compile(r"^([A-Z0-9]{2,10})-USD$")


class AssetFeedError(Exception):
    """A failure that would repeat for every symbol. reason names the assetfeed_error_* message."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"AssetFeed request failed: {reason}")
        self.reason = reason


@dataclass
class SocialRow:
    ticker: str
    status: str  # ok, no_data, unsupported or skipped
    day: str | None = None
    mentions: int | None = None
    mentions_history: list[int] = field(default_factory=list)
    sentiment: float | None = None
    sentiment_avg: float | None = None
    sentiment_days: int = 0
    days: int = 0


def read_days(value: object) -> int:
    """Turn the ASSETFEED_DAYS setting into a period the API accepts. Empty means 7."""
    text = str(value or "").strip()
    if not text:
        return DEFAULT_DAYS
    if text.isdigit() and int(text) in ALLOWED_DAYS:
        return int(text)
    raise AssetFeedError("bad_days")


def _refusal_reason(response: requests.Response) -> str:
    """Name the refusal from the status and the error code in the reply body."""
    try:
        error = response.json()["error"]
        code = error["code"] if isinstance(error, dict) else error
    except (ValueError, KeyError, TypeError):
        code = None
    if response.status_code == 401 or code == "too_many_invalid_keys":
        return "auth"
    if response.status_code == 429:
        return "busy" if code == "rate_limited" else "limit"
    return "plan" if code == "tier_restricted" else "account"


def asset_for(ticker: str) -> tuple[tuple[str, ...], str] | None:
    """Map a watchlist symbol to (classes to try, ticker or coin symbol)."""
    ticker = ticker.strip().upper()
    coin = _COIN.match(ticker)
    if coin:
        return ("crypto",), coin.group(1)
    if _US_TICKER.match(ticker):
        return ("stock", "etf"), ticker
    return None


def _get(api_key: str, endpoint: str, params: dict) -> dict | None:
    """Return the reply's data object, or None when the API has nothing for this asset."""
    try:
        response = requests.get(
            API_URL + endpoint,
            params=params,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=TIMEOUT,
        )
        if response.status_code in (401, 403, 429):
            raise AssetFeedError(_refusal_reason(response))
        if response.status_code in (400, 404, 422):
            return None
        if response.status_code != 200:
            raise AssetFeedError("unavailable")
        return response.json()["data"]
    except (requests.RequestException, ValueError, KeyError, TypeError) as error:
        logger.warning("AssetFeed %s failed: %s", endpoint, type(error).__name__)
        raise AssetFeedError("unavailable") from error


def _coin_symbol(api_key: str, symbol: str) -> str | None:
    """Return the coin's symbol as AssetFeed lists it, or None when it has no such coin."""
    data = _get(api_key, "get_crypto_details", {"identifier": symbol})
    if data is None:
        return None
    try:
        return str(data["symbol"])
    except (KeyError, TypeError) as error:
        raise AssetFeedError("unavailable") from error


def _fetch_series(api_key: str, asset_class: str, identifier: str, kind: str, days: int) -> list[tuple[str, float | None]] | None:
    """Return [(day, value), ...] oldest first, or None when there is no data."""
    params = {"class": asset_class, "identifier": identifier, "kind": kind, "days": days}
    data = _get(api_key, "get_chart_data", params)
    if data is None:
        return None
    try:
        return sorted((str(point["date"]), point["value"]) for point in data["series"])
    except (KeyError, TypeError) as error:
        raise AssetFeedError("unavailable") from error


def _fetch_row(api_key: str, ticker: str, classes: tuple[str, ...], identifier: str, days: int) -> SocialRow:
    if classes == ("crypto",):
        identifier = _coin_symbol(api_key, identifier)
        if identifier is None:
            return SocialRow(ticker, "no_data")

    for asset_class in classes:
        mentions = _fetch_series(api_key, asset_class, identifier, "mentions", days)
        if mentions:
            break
    else:
        return SocialRow(ticker, "no_data")

    index = _fetch_series(api_key, asset_class, identifier, "index", days) or []
    day, latest = mentions[-1]
    # A null value is a day with too few posts to tell, not a zero.
    scores = [value for _, value in index if value is not None]
    return SocialRow(
        ticker,
        "ok",
        day=day,
        mentions=latest,
        mentions_history=[value for _, value in mentions if value is not None],
        sentiment=dict(index).get(day),
        sentiment_avg=sum(scores) / len(scores) if scores else None,
        sentiment_days=len(scores),
        days=len(index),
    )


def fetch_social(tickers: list[str], api_key: str, days: int = DEFAULT_DAYS) -> list[SocialRow]:
    """One row per ticker. Asks for the last `days` days and reports the latest day that arrived."""
    rows: list[SocialRow] = []
    requested = 0
    for ticker in tickers:
        asset = asset_for(ticker)
        if asset is None:
            rows.append(SocialRow(ticker, "unsupported"))
        elif requested >= MAX_SYMBOLS:
            rows.append(SocialRow(ticker, "skipped"))
        else:
            requested += 1
            rows.append(_fetch_row(api_key, ticker, *asset, days))
    return rows
