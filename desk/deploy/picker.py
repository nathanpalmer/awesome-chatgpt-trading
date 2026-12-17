"""Ranking picker for the desk, plus the picker-only baseline it is graded against.

  python picker.py pick  --out /data            rank the S&P 500, append today's picks to picks.csv, print the tickers
  python picker.py score --out /data            forward returns of past picks: all picks vs the ones the desk said GO to

Signals (daily closes, Yahoo Finance, computed after the close; the desk trades next session at the earliest):
  momentum  12-1 month return: close[t-21] / close[t-252] - 1, highest first (Jegadeesh & Titman 1993)
  reversal  1-month return: close[t] / close[t-21] - 1, lowest first (short-term reversal, Jegadeesh 1990, Lehmann 1990)
Filters: last close >= $5, median 60-day dollar volume >= $20M.

Caveat: the universe is today's S&P 500 list. Names that left the index are missing (survivorship bias); this
matters little for picking today, but past picks.csv rows are the only honest baseline (never backfill them).
Not financial advice.
"""
import argparse, csv, io, sys, urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import yfinance as yf

UNIVERSE_URL = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
MIN_PRICE, MIN_DOLLAR_VOL = 5.0, 20e6
HORIZONS = (5, 10, 20)


def universe():
    raw = urllib.request.urlopen(UNIVERSE_URL, timeout=30).read().decode()
    syms = [r["Symbol"].strip().replace(".", "-") for r in csv.DictReader(io.StringIO(raw))]
    if len(syms) < 400:
        sys.exit(f"universe looks wrong: {len(syms)} symbols")
    return sorted(set(syms))


def history(syms, period):
    d = yf.download(syms, period=period, auto_adjust=True, progress=False, threads=True, group_by="column")
    return d["Close"].dropna(how="all"), d["Volume"].dropna(how="all")


def rank(close, vol, top):
    last = close.iloc[-1]
    dvol = (close * vol).iloc[-60:].median()
    ok = last.notna() & (last >= MIN_PRICE) & (dvol >= MIN_DOLLAR_VOL) & close.iloc[-253:].notna().all()
    c = close.loc[:, ok]
    mom = (c.iloc[-22] / c.iloc[-253] - 1).dropna().sort_values(ascending=False)
    rev = (c.iloc[-1] / c.iloc[-22] - 1).dropna().sort_values(ascending=True)
    asof = close.index[-1].date().isoformat()
    rows = []
    for sig, s in (("momentum", mom), ("reversal", rev)):
        for i, (sym, sc) in enumerate(s.head(top).items(), 1):
            rows.append({"date": asof, "signal": sig, "rank": i, "symbol": sym, "score": round(float(sc), 4),
                         "close": round(float(c[sym].iloc[-1]), 4)})
    return rows, int(ok.sum())


def cmd_pick(a):
    syms = universe()
    close, vol = history(syms, "14mo")
    rows, n = rank(close, vol, a.top)
    out = Path(a.out) / "picks.csv"
    new = not out.exists()
    seen = set()
    if not new:
        seen = {(r["date"], r["signal"], r["symbol"]) for r in csv.DictReader(out.open())}
    with out.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        if new:
            w.writeheader()
        for r in rows:
            if (r["date"], r["signal"], r["symbol"]) not in seen:
                w.writerow(r)
    for r in rows:
        print(f"# {r['signal']:9s} #{r['rank']} {r['symbol']:6s} score {r['score']:+.2%}  close {r['close']}", file=sys.stderr)
    print(f"# universe {len(syms)}, passed filters {n}, as of {rows[0]['date']}", file=sys.stderr)
    print(" ".join(dict.fromkeys(r["symbol"] for r in rows)))  # stdout: the tickers, for the desk loop


def cmd_score(a):
    out = Path(a.out)
    picks = pd.read_csv(out / "picks.csv", parse_dates=["date"])
    j = out / "reports" / "journal.csv"
    desk = pd.read_csv(j) if j.exists() else pd.DataFrame(columns=["time_utc", "symbol", "final", "decision"])
    desk["day"] = pd.to_datetime(desk["time_utc"], utc=True, errors="coerce").dt.tz_localize(None).dt.normalize()
    syms = sorted(set(picks["symbol"]) | {"SPY"})
    close, _ = history(syms, "2y")
    rows = []
    for p in picks.itertuples():
        s = close[p.symbol].dropna()
        after = s[s.index > p.date]
        d = desk[(desk["symbol"] == p.symbol) & (desk["day"] >= p.date)].sort_values("day").head(1)
        final = d["final"].iloc[0] if len(d) else "not run"
        side = -1 if len(d) and "short" in str(d["decision"].iloc[0]).lower() else 1
        spy = close["SPY"].dropna()
        spy0 = spy[spy.index <= p.date].iloc[-1]
        spy_after = spy[spy.index > p.date]
        row = {"date": p.date.date(), "signal": p.signal, "symbol": p.symbol, "desk": final}
        for h in HORIZONS:
            if len(after) >= h:
                row[f"r{h}"] = after.iloc[h - 1] / p.close - 1
                row[f"x{h}"] = row[f"r{h}"] - (spy_after.iloc[h - 1] / spy0 - 1)
                row[f"desk_r{h}"] = side * row[f"r{h}"] if str(final).startswith("GO") else 0.0
        rows.append(row)
    df = pd.DataFrame(rows)
    pd.set_option("display.width", 200)
    print(df.to_string(index=False, float_format=lambda v: f"{v:+.2%}"))
    for h in HORIZONS:
        if f"r{h}" not in df or df[f"r{h}"].notna().sum() == 0:
            print(f"\n{h}-day: no picks old enough yet")
            continue
        g = df.dropna(subset=[f"r{h}"]).groupby("signal")
        summ = pd.DataFrame({"picks": g.size(), "picker_mean": g[f"r{h}"].mean(), "picker_vs_SPY": g[f"x{h}"].mean(),
                             "desk_GO": g["desk"].apply(lambda s: s.astype(str).str.startswith("GO").sum()),
                             "desk_mean_per_pick": g[f"desk_r{h}"].mean()})
        print(f"\n{h}-day forward returns (picker = hold every pick; desk = only GO picks, flat otherwise):")
        print(summ.to_string(float_format=lambda v: f"{v:+.2%}"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["pick", "score"])
    ap.add_argument("--out", default=".")
    ap.add_argument("--top", type=int, default=3)
    a = ap.parse_args()
    Path(a.out).mkdir(parents=True, exist_ok=True)
    (cmd_pick if a.cmd == "pick" else cmd_score)(a)


if __name__ == "__main__":
    main()
