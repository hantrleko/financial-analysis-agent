"""
Watchlist section with daily post mentions and sentiment from AssetFeed.
Rendered only when ASSETFEED_API_KEY is set.
"""

from __future__ import annotations

import pandas as pd
import streamlit as st

from src.assetfeed import DAYS_ENV, KEY_ENV, MAX_SYMBOLS, AssetFeedError, SocialRow, fetch_social, read_days
from src.i18n import sig_label, t
from src.utils import get_api_key
from src.watchlist import Quote

_LOADED = "assetfeed_loaded"


# The data is daily, so one load a day is enough and keeps the number of requests low.
@st.cache_data(ttl=24 * 3600, show_spinner=False)
def _cached_social(tickers: tuple[str, ...], days: int, _api_key: str) -> list[SocialRow]:
    # Errors are raised, so they are never cached. The key is not part of the cache key.
    return fetch_social(list(tickers), _api_key, days)


def _latest_sentiment(row: SocialRow) -> str:
    if row.status != "ok":
        return "—"
    return t("assetfeed_too_few") if row.sentiment is None else f"{row.sentiment:.0f}"


def _average_sentiment(row: SocialRow) -> str:
    if row.sentiment_avg is None:
        return "—"
    return t("assetfeed_average", value=f"{row.sentiment_avg:.0f}", count=row.sentiment_days, total=row.days)


def render_assetfeed_section(tickers: list[str], quotes: list[Quote]) -> None:
    api_key = get_api_key(KEY_ENV)
    if not api_key:
        return

    st.markdown("---")
    st.subheader(t("assetfeed_title"))
    st.caption(t("assetfeed_caption"))

    if st.button(t("assetfeed_load"), key="assetfeed_load"):
        st.session_state[_LOADED] = True
    if not st.session_state.get(_LOADED):
        return

    try:
        rows = _cached_social(tuple(tickers), read_days(get_api_key(DAYS_ENV)), api_key)
    except AssetFeedError as error:
        st.error(t(f"assetfeed_error_{error.reason}"))
        return

    signals = {q.ticker: f"{sig_label(q.signal)} ({q.tech_score:+.2f})" for q in quotes if q.ok}
    table = pd.DataFrame(
        [
            {
                t("watchlist_col_ticker"): row.ticker,
                t("assetfeed_col_day"): row.day or "—",
                t("assetfeed_col_mentions"): "—" if row.mentions is None else f"{row.mentions:,}",
                t("assetfeed_col_history"): row.mentions_history,
                t("assetfeed_col_sentiment"): _latest_sentiment(row),
                t("assetfeed_col_average"): _average_sentiment(row),
                t("watchlist_col_signal"): signals.get(row.ticker, "—"),
            }
            for row in rows
        ]
    )
    st.dataframe(
        table,
        hide_index=True,
        use_container_width=True,
        column_config={t("assetfeed_col_history"): st.column_config.BarChartColumn(y_min=0)},
    )

    for status, message in (
        ("unsupported", "assetfeed_unsupported"),
        ("no_data", "assetfeed_no_data"),
        ("skipped", "assetfeed_skipped"),
    ):
        names = ", ".join(row.ticker for row in rows if row.status == status)
        if names:
            st.caption(t(message, tickers=names, limit=MAX_SYMBOLS))
