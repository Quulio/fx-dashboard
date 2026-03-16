"""
Bank of Finland / ECB Euro Reference Rate — FX Conversion Dashboard
====================================================================
Uses official ECB euro reference rates (the same rates published daily
by the Bank of Finland / Suomen Pankki at ~17:00 Finnish time on
TARGET operating days).

Data source:  ECB historical exchange rates bulk CSV
              https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip
              (identical to rates shown on suomenpankki.fi)

Rate format:  1 EUR = X units of foreign currency
"""

import os
import io
import zipfile
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests
import streamlit as st

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
DATA_DIR = Path(__file__).parent / "data"
CACHE_CSV = DATA_DIR / "ecb_fx_rates.csv"
SOURCE_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip"

# ---------------------------------------------------------------------------
# Data helpers
# ---------------------------------------------------------------------------

def _download_rates() -> pd.DataFrame:
    """Download the full ECB historical CSV (zip) and return a tidy DataFrame."""
    resp = requests.get(SOURCE_URL, timeout=60)
    resp.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        csv_name = [n for n in zf.namelist() if n.endswith(".csv")][0]
        raw = zf.read(csv_name).decode("utf-8")

    # The CSV is wide: Date, USD, JPY, … with trailing comma
    df_wide = pd.read_csv(io.StringIO(raw), na_values=["N/A", ""])
    # Strip whitespace from column names (ECB file sometimes has trailing spaces)
    df_wide.columns = [c.strip() for c in df_wide.columns]
    # Drop any unnamed trailing column produced by the trailing comma
    df_wide = df_wide.loc[:, ~df_wide.columns.str.startswith("Unnamed")]

    # Melt to tidy format: date | currency | rate
    df_wide["Date"] = pd.to_datetime(df_wide["Date"])
    currency_cols = [c for c in df_wide.columns if c != "Date"]
    df = df_wide.melt(id_vars="Date", value_vars=currency_cols,
                      var_name="currency", value_name="rate")
    df = df.dropna(subset=["rate"])
    df = df.rename(columns={"Date": "date"})
    df["rate"] = pd.to_numeric(df["rate"], errors="coerce")
    df = df.dropna(subset=["rate"])
    df = df.sort_values(["date", "currency"]).reset_index(drop=True)
    return df


def load_rates(force_refresh: bool = False) -> pd.DataFrame:
    """
    Return a tidy DataFrame of ECB reference rates.
    Caches to a local CSV so subsequent runs avoid re-downloading.
    """
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    if not force_refresh and CACHE_CSV.exists():
        df = pd.read_csv(CACHE_CSV, parse_dates=["date"])
        # Refresh if the cache is more than 1 day old
        cache_max_date = df["date"].max().date()
        # Only refresh on weekdays when we might expect new data
        today = date.today()
        if (today - cache_max_date).days <= 1 or today.weekday() >= 5:
            return df

    df = _download_rates()
    df.to_csv(CACHE_CSV, index=False)
    return df


def get_available_currencies(df: pd.DataFrame) -> list[str]:
    """Return sorted list of available ISO currency codes (+ EUR)."""
    codes = sorted(df["currency"].unique().tolist())
    return codes


def lookup_rate(df: pd.DataFrame, currency: str, target_date: date,
                fallback: bool = False) -> tuple[float | None, date | None, bool]:
    """
    Look up the ECB reference rate for *currency* on *target_date*.

    Returns (rate, actual_date, used_fallback).
    rate is expressed as 1 EUR = rate units of *currency*.
    If the date has no quote and fallback=True, the most recent prior
    banking-day rate is returned.
    """
    if currency == "EUR":
        return 1.0, target_date, False

    subset = df[df["currency"] == currency].set_index("date").sort_index()
    if subset.empty:
        return None, None, False

    td = pd.Timestamp(target_date)
    if td in subset.index:
        return float(subset.loc[td, "rate"]), target_date, False

    if fallback:
        prior = subset[subset.index < td]
        if prior.empty:
            return None, None, False
        last = prior.index[-1]
        return float(prior.loc[last, "rate"]), last.date(), True

    return None, None, False


def convert(amount: float,
            from_ccy: str, to_ccy: str,
            df: pd.DataFrame, target_date: date,
            fallback: bool = False) -> dict:
    """
    Convert *amount* from *from_ccy* to *to_ccy* on *target_date*.
    All conversions go via EUR internally.

    Returns a dict with conversion details or an error message.
    """
    # Step 1: from_ccy → EUR
    from_rate, from_date, from_fb = lookup_rate(df, from_ccy, target_date, fallback)
    if from_rate is None:
        return {"error": f"No rate available for {from_ccy} on {target_date}."
                         + (" Try enabling the fallback option." if not fallback else "")}
    eur_amount = amount / from_rate  # from_rate = 1 EUR = X from_ccy

    # Step 2: EUR → to_ccy
    to_rate, to_date, to_fb = lookup_rate(df, to_ccy, target_date, fallback)
    if to_rate is None:
        return {"error": f"No rate available for {to_ccy} on {target_date}."
                         + (" Try enabling the fallback option." if not fallback else "")}
    result_amount = eur_amount * to_rate  # to_rate = 1 EUR = X to_ccy

    return {
        "amount_original": amount,
        "from_ccy": from_ccy,
        "to_ccy": to_ccy,
        "result": result_amount,
        "from_rate": from_rate,
        "from_rate_date": from_date,
        "from_rate_fallback": from_fb,
        "to_rate": to_rate,
        "to_rate_date": to_date,
        "to_rate_fallback": to_fb,
        "eur_amount": eur_amount,
    }


# ---------------------------------------------------------------------------
# Streamlit UI
# ---------------------------------------------------------------------------

def main():
    st.set_page_config(page_title="FX Converter — ECB Reference Rates", layout="centered")
    st.title("FX Converter")
    st.caption("Official ECB euro reference rates — published daily by the Bank of Finland / Suomen Pankki")

    # Load data (cached)
    with st.spinner("Loading exchange rate data…"):
        df = load_rates()

    available = get_available_currencies(df)
    all_currencies = ["EUR"] + available  # EUR first, then alphabetical
    min_date = df["date"].min().date()
    max_date = df["date"].max().date()

    # ---- Sidebar inputs ----
    st.sidebar.header("Conversion inputs")

    sel_date = st.sidebar.date_input(
        "Date",
        value=max_date,
        min_value=min_date,
        max_value=max_date,
        help="Select the date for the FX rate lookup.",
    )

    from_ccy = st.sidebar.selectbox(
        "Original currency",
        options=all_currencies,
        index=all_currencies.index("USD") if "USD" in all_currencies else 0,
    )

    amount = st.sidebar.number_input(
        "Amount in original currency",
        min_value=0.0,
        value=1000.00,
        step=0.01,
        format="%.2f",
    )

    to_ccy = st.sidebar.selectbox(
        "Target currency",
        options=all_currencies,
        index=0,  # EUR is default
    )

    fallback = st.sidebar.checkbox(
        "If selected date has no quote, use previous available banking day",
        value=True,
    )

    # ---- Validation ----
    if from_ccy == to_ccy:
        st.info("Original and target currencies are the same. Nothing to convert.")
        return
    if amount <= 0:
        st.warning("Please enter a positive amount.")
        return

    # ---- Conversion ----
    result = convert(amount, from_ccy, to_ccy, df, sel_date, fallback)

    if "error" in result:
        st.error(result["error"])
        return

    # ---- Display results ----
    converted = result["result"]

    st.markdown("---")

    # Headline result
    st.metric(
        label=f"Converted amount ({result['to_ccy']})",
        value=f"{converted:,.4f} {result['to_ccy']}",
    )

    st.markdown("---")

    # Detail table
    col1, col2 = st.columns(2)

    with col1:
        st.markdown("**Original amount**")
        st.code(f"{result['amount_original']:,.2f} {result['from_ccy']}")

        st.markdown("**Date selected**")
        st.code(str(sel_date))

    with col2:
        if result["from_ccy"] != "EUR":
            rate_label = f"1 EUR = {result['from_rate']:.6g} {result['from_ccy']}"
            st.markdown(f"**Rate used ({result['from_ccy']}/EUR)**")
            st.code(rate_label)
            if result["from_rate_fallback"]:
                st.caption(f"⚠ No rate on {sel_date}; used rate from {result['from_rate_date']}")
            else:
                st.caption(f"Rate date: {result['from_rate_date']}")

        if result["to_ccy"] != "EUR":
            rate_label = f"1 EUR = {result['to_rate']:.6g} {result['to_ccy']}"
            st.markdown(f"**Rate used (EUR/{result['to_ccy']})**")
            st.code(rate_label)
            if result["to_rate_fallback"]:
                st.caption(f"⚠ No rate on {sel_date}; used rate from {result['to_rate_date']}")
            else:
                st.caption(f"Rate date: {result['to_rate_date']}")

    # Conversion formula explanation
    st.markdown("---")
    st.markdown("### Conversion formula")

    if result["from_ccy"] == "EUR":
        st.code(
            f"{result['amount_original']:,.2f} EUR  ×  {result['to_rate']:.6g}  =  "
            f"{converted:,.4f} {result['to_ccy']}"
        )
    elif result["to_ccy"] == "EUR":
        st.code(
            f"{result['amount_original']:,.2f} {result['from_ccy']}  ÷  {result['from_rate']:.6g}  =  "
            f"{converted:,.4f} EUR"
        )
    else:
        st.code(
            f"Step 1:  {result['amount_original']:,.2f} {result['from_ccy']}  ÷  {result['from_rate']:.6g}  =  "
            f"{result['eur_amount']:,.4f} EUR\n"
            f"Step 2:  {result['eur_amount']:,.4f} EUR  ×  {result['to_rate']:.6g}  =  "
            f"{converted:,.4f} {result['to_ccy']}"
        )

    st.caption(
        "Rates are ECB euro reference rates as published by the "
        "[Bank of Finland / Suomen Pankki](https://www.suomenpankki.fi/en/statistics/"
        "interest-rates-and-exchange-rates/exchange-rates/). "
        "They are published for information purposes only — "
        "use for transaction settlement is discouraged by the ECB."
    )

    # Data freshness info in sidebar
    st.sidebar.markdown("---")
    st.sidebar.caption(
        f"**Data range:** {min_date} – {max_date}\n\n"
        f"**Currencies available:** {len(available)}\n\n"
        f"**Source:** [ECB euro reference rates]"
        f"(https://www.ecb.europa.eu/stats/policy_and_exchange_rates/"
        f"euro_reference_exchange_rates/html/index.en.html) "
        f"via Bank of Finland"
    )


if __name__ == "__main__":
    main()
