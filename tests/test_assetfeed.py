"""Tests for the optional AssetFeed section. All API replies are mocked."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
import requests
import streamlit as st
from streamlit.testing.v1 import AppTest

from src import assetfeed
from src.assetfeed import AssetFeedError, asset_for, fetch_social

LAST_DAY = date.today() - timedelta(days=2)
DAYS = [(LAST_DAY - timedelta(days=6 - i)).isoformat() for i in range(7)]


class FakeResponse:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self._body = body

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body


def series_reply(values):
    series = [{"date": d, "value": v} for d, v in zip(DAYS, values)]
    return FakeResponse(body={"success": True, "data": {"series": series}, "meta": None})


def coin_reply(symbol):
    name = {"BTC": "Bitcoin", "ETH": "Ethereum"}.get(symbol)
    if name is None:
        return FakeResponse(422, {"success": False})
    return FakeResponse(body={"success": True, "data": {"symbol": symbol, "name": name}, "meta": None})


class FakeApi:
    """Stands in for requests.get and keeps every call."""

    def __init__(self, replies):
        self.replies = replies
        self.calls = []

    def __call__(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params, "headers": headers, "timeout": timeout})
        if url.endswith("get_crypto_details"):
            key = ("details", params["identifier"])
            default = coin_reply(params["identifier"])
        else:
            key = (params["class"], params["identifier"], params["kind"])
            default = FakeResponse(422, {"success": False})
        reply = self.replies.get(key, default)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def api(monkeypatch):
    st.cache_data.clear()

    def install(replies):
        fake = FakeApi(replies)
        monkeypatch.setattr(assetfeed.requests, "get", fake)
        return fake

    return install


MENTIONS = [120, 130, 110, 40, 35, 125, 118]
INDEX = [55, 60, None, 48, 50, 52, 61]


def both(asset_class, identifier, mentions=MENTIONS, index=INDEX):
    return {
        (asset_class, identifier, "mentions"): series_reply(mentions),
        (asset_class, identifier, "index"): series_reply(index),
    }


@pytest.mark.parametrize(
    "ticker, expected",
    [
        ("AAPL", (("stock", "etf"), "AAPL")),
        ("brk-b", (("stock", "etf"), "BRK-B")),
        ("BTC-USD", (("crypto",), "BTC")),
        ("ETH-USD", (("crypto",), "ETH")),
        ("^GSPC", None),
        ("GC=F", None),
        ("EURUSD=X", None),
        ("600519.SS", None),
    ],
)
def test_asset_for_maps_watchlist_symbols(ticker, expected):
    assert asset_for(ticker) == expected


def test_asks_for_seven_days_with_bearer_key(api):
    fake = api(both("crypto", "BTC"))

    fetch_social(["BTC-USD"], "test-key")

    base = "https://api.assetfeed.com/api/v2/"
    assert [c["url"] for c in fake.calls] == [base + "get_crypto_details"] + [base + "get_chart_data"] * 2
    assert [c["params"] for c in fake.calls] == [
        {"identifier": "BTC"},
        {"class": "crypto", "identifier": "BTC", "kind": "mentions", "days": 7},
        {"class": "crypto", "identifier": "BTC", "kind": "index", "days": 7},
    ]
    assert all(c["headers"] == {"Authorization": "Bearer test-key"} for c in fake.calls)
    assert all(c["timeout"] for c in fake.calls)


def test_unknown_coin_has_no_data(api):
    fake = api({})

    [row] = fetch_social(["NOSUCHCOIN-USD"], "test-key")

    assert row.status == "no_data"
    assert [c["params"] for c in fake.calls] == [{"identifier": "NOSUCHCOIN"}]


def test_reads_latest_day_that_arrived(api):
    api(both("crypto", "BTC"))

    [row] = fetch_social(["BTC-USD"], "test-key")

    assert row.status == "ok"
    assert row.day == LAST_DAY.isoformat()
    assert row.mentions == 118
    assert row.mentions_history == MENTIONS
    assert row.sentiment == 61


def test_null_sentiment_days_are_left_out_of_the_average(api):
    api(both("crypto", "BTC", index=[60, None, None, 40, None, 50, None]))

    [row] = fetch_social(["BTC-USD"], "test-key")

    assert row.sentiment is None
    assert row.sentiment_days == 3
    assert row.sentiment_avg == 50


def test_all_null_sentiment_has_no_average(api):
    api(both("crypto", "BTC", index=[None] * 7))

    [row] = fetch_social(["BTC-USD"], "test-key")

    assert (row.sentiment, row.sentiment_avg, row.sentiment_days) == (None, None, 0)


def test_null_mentions_are_not_zero(api):
    api(both("crypto", "BTC", mentions=[5, None, 7, 8, 9, 10, None]))

    [row] = fetch_social(["BTC-USD"], "test-key")

    assert row.mentions is None
    assert row.mentions_history == [5, 7, 8, 9, 10]


def test_etf_is_tried_when_the_stock_class_has_no_data(api):
    fake = api(both("etf", "SPY"))

    [row] = fetch_social(["SPY"], "test-key")

    assert row.status == "ok"
    assert row.mentions == 118
    assert [c["params"]["class"] for c in fake.calls] == ["stock", "etf", "etf"]


def test_mentions_are_kept_when_there_is_no_index(api):
    api({("stock", "AAPL", "mentions"): series_reply(MENTIONS)})

    [row] = fetch_social(["AAPL"], "test-key")

    assert row.status == "ok"
    assert row.mentions == 118
    assert (row.sentiment, row.sentiment_days) == (None, 0)


def test_unsupported_and_unknown_symbols_get_their_own_status(api):
    fake = api({})

    rows = fetch_social(["GC=F", "ZZZZ"], "test-key")

    assert [(r.ticker, r.status) for r in rows] == [("GC=F", "unsupported"), ("ZZZZ", "no_data")]
    assert {c["params"]["identifier"] for c in fake.calls} == {"ZZZZ"}


def test_stops_after_the_symbol_limit(api):
    tickers = [f"AA{chr(65 + i)}" for i in range(assetfeed.MAX_SYMBOLS + 2)]
    replies = {}
    for ticker in tickers:
        replies.update(both("stock", ticker))
    fake = api(replies)

    rows = fetch_social(tickers, "test-key")

    assert [r.status for r in rows] == ["ok"] * assetfeed.MAX_SYMBOLS + ["skipped"] * 2
    assert len(fake.calls) == assetfeed.MAX_SYMBOLS * 2


def refusal(status, code):
    return FakeResponse(status, {"success": False, "error": {"code": code, "message": "refused"}})


@pytest.mark.parametrize(
    "reply, reason",
    [
        (refusal(401, "invalid_api_key"), "auth"),
        (refusal(401, "unauthenticated"), "auth"),
        (refusal(429, "too_many_invalid_keys"), "auth"),
        (refusal(429, "credits_exhausted"), "limit"),
        (refusal(429, "insufficient_credits"), "limit"),
        (refusal(429, "member_limit_reached"), "limit"),
        (refusal(429, "rate_limited"), "busy"),
        (refusal(403, "tier_restricted"), "plan"),
        (FakeResponse(403, {"error": "account_blocked"}), "account"),
        (FakeResponse(500, None), "unavailable"),
        (FakeResponse(200, None), "unavailable"),
        (FakeResponse(200, {"success": True, "data": {}}), "unavailable"),
        (requests.ConnectionError("down"), "unavailable"),
    ],
)
def test_account_and_server_errors_stop_the_run(api, reply, reason):
    fake = api({("stock", "AAPL", "mentions"): reply})

    with pytest.raises(AssetFeedError) as error:
        fetch_social(["AAPL", "MSFT"], "test-key")

    assert error.value.reason == reason
    assert len(fake.calls) == 1
    assert "test-key" not in str(error.value)


def _section_app():
    from src.components.assetfeed_view import render_assetfeed_section
    from src.watchlist import Quote

    render_assetfeed_section(["BTC-USD", "GC=F"], [Quote(ticker="BTC-USD", signal="bull", tech_score=0.3, ok=True)])


def test_section_is_hidden_without_a_key(api, monkeypatch):
    monkeypatch.delenv("ASSETFEED_API_KEY", raising=False)
    fake = api(both("crypto", "BTC"))

    app = AppTest.from_function(_section_app).run()

    assert not app.exception
    assert not app.button and not app.dataframe and not app.subheader and not app.error
    assert fake.calls == []


def test_section_loads_only_on_click_and_shows_the_table(api, monkeypatch):
    monkeypatch.setenv("ASSETFEED_API_KEY", "test-key-table")
    fake = api(both("crypto", "BTC", index=[60, None, 40, 50, None, 50, None]))

    app = AppTest.from_function(_section_app).run()
    assert fake.calls == []

    app.button(key="assetfeed_load").click().run()

    assert not app.exception
    table = app.dataframe[0].value
    assert list(table["Ticker"]) == ["BTC-USD", "GC=F"]
    assert list(table["Day (UTC)"]) == [LAST_DAY.isoformat(), "—"]
    assert list(table["Mentions"]) == ["118", "—"]
    assert list(table["Sentiment (0-100)"]) == ["too few posts", "—"]
    assert list(table["Sentiment average"]) == ["50 (4 of 7 days)", "—"]
    assert table["Tech Signal"][0].endswith("(+0.30)")
    assert any("GC=F" in c.value for c in app.caption)


def test_section_shows_an_error_and_does_not_cache_it(api, monkeypatch):
    monkeypatch.setenv("ASSETFEED_API_KEY", "test-key-error")
    api({("crypto", "BTC", "mentions"): FakeResponse(401, {"success": False})})
    app = AppTest.from_function(_section_app).run()

    app.button(key="assetfeed_load").click().run()

    assert not app.exception
    assert "ASSETFEED_API_KEY" in app.error[0].value
    assert not app.dataframe

    api(both("crypto", "BTC"))
    app.run()

    assert not app.error
    assert list(app.dataframe[0].value["Mentions"])[0] == "118"


def test_days_setting_changes_the_request(api):
    fake = api(both("stock", "AAPL"))

    fetch_social(["AAPL"], "test-key", days=30)

    assert [c["params"]["days"] for c in fake.calls] == [30, 30]


@pytest.mark.parametrize("value, days", [("", 7), (None, 7), ("7", 7), (" 90 ", 90), (365, 365)])
def test_read_days(value, days):
    assert assetfeed.read_days(value) == days


@pytest.mark.parametrize("value", ["10", "0", "-7", "week"])
def test_read_days_rejects_values_the_api_does_not_take(value):
    with pytest.raises(AssetFeedError) as error:
        assetfeed.read_days(value)

    assert error.value.reason == "bad_days"


def test_section_uses_the_days_setting(api, monkeypatch):
    monkeypatch.setenv("ASSETFEED_API_KEY", "test-key-days")
    monkeypatch.setenv("ASSETFEED_DAYS", "14")
    fake = api(both("crypto", "BTC"))
    app = AppTest.from_function(_section_app).run()

    app.button(key="assetfeed_load").click().run()

    assert not app.exception
    assert {c["params"]["days"] for c in fake.calls if "days" in c["params"]} == {14}


@pytest.mark.parametrize(
    "days, reply, text",
    [
        ("7", refusal(429, "credits_exhausted"), "no requests left"),
        ("30", refusal(403, "tier_restricted"), "ASSETFEED_DAYS"),
        ("12", None, "ASSETFEED_DAYS"),
    ],
)
def test_section_explains_a_refusal(api, monkeypatch, days, reply, text):
    monkeypatch.setenv("ASSETFEED_API_KEY", f"test-key-refused-{days}")
    monkeypatch.setenv("ASSETFEED_DAYS", days)
    api({("crypto", "BTC", "mentions"): reply} if reply else {})
    app = AppTest.from_function(_section_app).run()

    app.button(key="assetfeed_load").click().run()

    assert not app.exception
    assert text in app.error[0].value
    assert not app.dataframe
