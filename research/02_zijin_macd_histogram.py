"""Backtest a standalone MACD histogram reversal strategy on Zijin Mining.

Rules calculated after each daily close:

* buy when the MACD histogram has been negative for N consecutive sessions and
  has become strictly more negative on every one of those sessions;
* sell when the MACD histogram changes from non-positive to positive;
* execute every signal at the next trading session's open, all in or all out.

The default MACD parameters are 12, 26 and 9, and N defaults to 3. Costs include
0.03% commission (minimum CNY 5), 0.05% sell stamp tax, 0.1% slippage and
100-share board lots. This is research code, not investment advice.
"""

from __future__ import annotations

import argparse
import json
import math
import os
from dataclasses import asdict, dataclass
from pathlib import Path

os.environ.setdefault("MPLCONFIGDIR", str(Path("reports/mplconfig").resolve()))

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import rqdatac


ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Config:
    symbol: str = "601899.XSHG"
    start_date: str = "2024-01-01"
    end_date: str = "2026-08-15"
    initial_cash: float = 100_000.0
    fast_period: int = 12
    slow_period: int = 26
    signal_period: int = 9
    expanding_days: int = 3
    commission_rate: float = 0.0003
    minimum_commission: float = 5.0
    stamp_tax_rate: float = 0.0005
    slippage_rate: float = 0.001
    round_lot: int = 100


def commission(value: float, config: Config) -> float:
    return max(config.minimum_commission, value * config.commission_rate)


def affordable_shares(cash: float, execution_price: float, config: Config) -> int:
    quantity = math.floor(cash / execution_price / config.round_lot) * config.round_lot
    while quantity > 0:
        gross = quantity * execution_price
        if gross + commission(gross, config) <= cash:
            return quantity
        quantity -= config.round_lot
    return 0


def estimated_liquidation(shares: int, close: float, config: Config) -> float:
    if shares <= 0:
        return 0.0
    price = close * (1 - config.slippage_rate)
    gross = shares * price
    return gross - commission(gross, config) - gross * config.stamp_tax_rate


def fetch_market(config: Config) -> pd.DataFrame:
    warmup = (
        pd.Timestamp(config.start_date)
        - pd.DateOffset(days=max(240, config.slow_period * 8))
    ).strftime("%Y-%m-%d")
    rqdatac.init()
    prices = rqdatac.get_price(
        config.symbol,
        start_date=warmup,
        end_date=config.end_date,
        frequency="1d",
        fields=["open", "high", "low", "close", "volume"],
        adjust_type="pre",
        skip_suspended=False,
        expect_df=True,
    )
    if prices is None or prices.empty:
        raise RuntimeError("RQData returned no daily price data.")
    data = prices.reset_index()
    if "order_book_id" in data.columns:
        data = data[data["order_book_id"] == config.symbol]
    date_column = "date" if "date" in data.columns else "datetime"
    data = data.rename(columns={date_column: "date"})
    data["date"] = pd.to_datetime(data["date"]).dt.normalize()
    return data.sort_values("date").drop_duplicates("date").reset_index(drop=True)


def add_macd(market: pd.DataFrame, config: Config) -> pd.DataFrame:
    data = market.copy()
    data["ema_fast"] = data["close"].ewm(span=config.fast_period, adjust=False).mean()
    data["ema_slow"] = data["close"].ewm(span=config.slow_period, adjust=False).mean()
    data["dif"] = data["ema_fast"] - data["ema_slow"]
    data["dea"] = data["dif"].ewm(span=config.signal_period, adjust=False).mean()
    # Chinese charting software commonly displays 2 * (DIF - DEA).
    data["macd_histogram"] = 2 * (data["dif"] - data["dea"])

    expanding = pd.Series(True, index=data.index)
    for offset in range(config.expanding_days):
        expanding &= data["macd_histogram"].shift(offset) < 0
    for offset in range(config.expanding_days - 1):
        expanding &= (
            data["macd_histogram"].shift(offset)
            < data["macd_histogram"].shift(offset + 1)
        )
    data["buy_signal"] = expanding.fillna(False)
    data["sell_signal"] = (
        (data["macd_histogram"] > 0)
        & (data["macd_histogram"].shift(1) <= 0)
    ).fillna(False)
    return data


def run_backtest(data: pd.DataFrame, config: Config):
    cash = config.initial_cash
    shares = 0
    entry = None
    pending = None
    trades = []
    daily = []
    signals = []
    start, end = pd.Timestamp(config.start_date), pd.Timestamp(config.end_date)

    for index, row in data.iterrows():
        date = pd.Timestamp(row["date"])
        if not (start <= date <= end):
            continue

        if pending is not None:
            if pending["side"] == "BUY" and shares == 0:
                price = float(row["open"]) * (1 + config.slippage_rate)
                quantity = affordable_shares(cash, price, config)
                if quantity > 0:
                    gross = quantity * price
                    fee = commission(gross, config)
                    total_cost = gross + fee
                    cash -= total_cost
                    shares = quantity
                    entry = {
                        "market_index": index,
                        "trade_date": date,
                        "total_cost": total_cost,
                    }
                    trades.append({
                        "signal_date": pending["signal_date"],
                        "trade_date": date,
                        "side": "BUY",
                        "price": price,
                        "shares": quantity,
                        "gross_value": gross,
                        "commission": fee,
                        "stamp_tax": 0.0,
                        "cash_after": cash,
                        "holding_sessions": 0,
                        "realized_return": np.nan,
                        "signal_histogram": pending["histogram"],
                        "reason": f"{config.expanding_days}_negative_expanding_bars",
                    })
            elif pending["side"] == "SELL" and shares > 0 and entry is not None:
                price = float(row["open"]) * (1 - config.slippage_rate)
                gross = shares * price
                fee = commission(gross, config)
                tax = gross * config.stamp_tax_rate
                proceeds = gross - fee - tax
                cash += proceeds
                trades.append({
                    "signal_date": pending["signal_date"],
                    "trade_date": date,
                    "side": "SELL",
                    "price": price,
                    "shares": shares,
                    "gross_value": gross,
                    "commission": fee,
                    "stamp_tax": tax,
                    "cash_after": cash,
                    "holding_sessions": index - int(entry["market_index"]),
                    "realized_return": proceeds / float(entry["total_cost"]) - 1,
                    "signal_histogram": pending["histogram"],
                    "reason": "histogram_turns_positive",
                })
                shares = 0
                entry = None
            pending = None

        liquidation = estimated_liquidation(shares, float(row["close"]), config)
        position_return = (
            liquidation / float(entry["total_cost"]) - 1
            if entry is not None
            else np.nan
        )
        daily.append({
            "date": date,
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
            "volume": float(row["volume"]),
            "dif": float(row["dif"]),
            "dea": float(row["dea"]),
            "macd_histogram": float(row["macd_histogram"]),
            "buy_signal": bool(row["buy_signal"]),
            "sell_signal": bool(row["sell_signal"]),
            "cash": cash,
            "shares": shares,
            "equity": cash + shares * float(row["close"]),
            "estimated_net_return_if_sold": position_return,
        })

        if shares == 0 and bool(row["buy_signal"]):
            pending = {
                "side": "BUY",
                "signal_date": date,
                "histogram": float(row["macd_histogram"]),
            }
            signals.append({
                "date": date,
                "side": "BUY",
                "histogram": float(row["macd_histogram"]),
                "executed_next_session": True,
            })
        elif shares > 0 and bool(row["sell_signal"]):
            pending = {
                "side": "SELL",
                "signal_date": date,
                "histogram": float(row["macd_histogram"]),
            }
            signals.append({
                "date": date,
                "side": "SELL",
                "histogram": float(row["macd_histogram"]),
                "executed_next_session": True,
            })

    return pd.DataFrame(daily), pd.DataFrame(trades), pd.DataFrame(signals)


def buy_hold_curve(daily: pd.DataFrame, config: Config) -> pd.Series:
    price = float(daily.iloc[0]["open"]) * (1 + config.slippage_rate)
    quantity = affordable_shares(config.initial_cash, price, config)
    gross = quantity * price
    cash = config.initial_cash - gross - commission(gross, config)
    return cash + quantity * daily["close"]


def summarize(daily: pd.DataFrame, trades: pd.DataFrame, config: Config):
    frame = daily.copy()
    frame["buy_hold_equity"] = buy_hold_curve(frame, config)
    returns = frame["equity"].pct_change().dropna()
    drawdown = frame["equity"] / frame["equity"].cummax() - 1
    sells = trades[trades["side"] == "SELL"] if not trades.empty else trades
    realized = sells["realized_return"].dropna() if not sells.empty else pd.Series(dtype=float)
    return {
        "config": asdict(config),
        "latest_market_date": f"{frame.iloc[-1]['date']:%Y-%m-%d}",
        "trading_days": int(len(frame)),
        "final_equity": round(float(frame.iloc[-1]["equity"]), 2),
        "total_return": round(float(frame.iloc[-1]["equity"] / config.initial_cash - 1), 6),
        "buy_hold_return": round(float(frame.iloc[-1]["buy_hold_equity"] / config.initial_cash - 1), 6),
        "maximum_drawdown": round(float(drawdown.min()), 6),
        "annualized_volatility": round(float(returns.std(ddof=1) * np.sqrt(252)), 6),
        "completed_round_trips": int(len(realized)),
        "winning_round_trips": int((realized > 0).sum()),
        "round_trip_win_rate": round(float((realized > 0).mean()), 6) if len(realized) else 0.0,
        "average_round_trip_return": round(float(realized.mean()), 6) if len(realized) else 0.0,
        "exposure_ratio": round(float((frame["shares"] > 0).mean()), 6),
        "ending_position_shares": int(frame.iloc[-1]["shares"]),
        "ending_position_net_return": (
            round(float(frame.iloc[-1]["estimated_net_return_if_sold"]), 6)
            if pd.notna(frame.iloc[-1]["estimated_net_return_if_sold"])
            else None
        ),
        "total_commission": round(float(trades.get("commission", pd.Series(dtype=float)).sum()), 2),
        "total_stamp_tax": round(float(trades.get("stamp_tax", pd.Series(dtype=float)).sum()), 2),
    }


def annual_performance(daily: pd.DataFrame, config: Config) -> pd.DataFrame:
    frame = daily.copy()
    frame["buy_hold_equity"] = buy_hold_curve(frame, config)
    rows = []
    prior_strategy = prior_hold = config.initial_cash
    for year, group in frame.groupby(frame["date"].dt.year):
        strategy_end = float(group.iloc[-1]["equity"])
        hold_end = float(group.iloc[-1]["buy_hold_equity"])
        rows.append({
            "year": int(year),
            "period_end": group.iloc[-1]["date"],
            "strategy_return": strategy_end / prior_strategy - 1,
            "buy_hold_return": hold_end / prior_hold - 1,
            "strategy_end_equity": strategy_end,
            "buy_hold_end_equity": hold_end,
        })
        prior_strategy, prior_hold = strategy_end, hold_end
    return pd.DataFrame(rows)


def save_chart(daily: pd.DataFrame, trades: pd.DataFrame, config: Config, path: Path):
    frame = daily.copy()
    frame["buy_hold_equity"] = buy_hold_curve(frame, config)
    buys = trades[trades["side"] == "BUY"] if not trades.empty else trades
    sells = trades[trades["side"] == "SELL"] if not trades.empty else trades
    colors = np.where(frame["macd_histogram"] < 0, "#2ca02c", "#d62728")

    fig, axes = plt.subplots(3, 1, figsize=(15, 12), sharex=True)
    axes[0].plot(frame["date"], frame["close"], color="black", linewidth=1, label="Close")
    axes[0].scatter(buys["trade_date"], buys["price"], marker="^", color="#1f77b4", s=55, label="Buy")
    axes[0].scatter(sells["trade_date"], sells["price"], marker="v", color="#ff7f0e", s=55, label="Sell")
    axes[0].set_title(f"{config.symbol}: negative expanding MACD histogram")
    axes[0].set_ylabel("Adjusted price")
    axes[0].legend()
    axes[0].grid(alpha=0.25)

    axes[1].bar(frame["date"], frame["macd_histogram"], color=colors, width=1.0)
    axes[1].plot(frame["date"], frame["dif"], linewidth=0.8, label="DIF")
    axes[1].plot(frame["date"], frame["dea"], linewidth=0.8, label="DEA")
    axes[1].axhline(0, color="black", linewidth=0.6)
    axes[1].set_ylabel("MACD")
    axes[1].legend()
    axes[1].grid(alpha=0.2)

    axes[2].plot(frame["date"], frame["equity"] / config.initial_cash, label="Strategy")
    axes[2].plot(frame["date"], frame["buy_hold_equity"] / config.initial_cash,
                 color="black", alpha=0.65, label="Buy & hold")
    axes[2].set_ylabel("Net value")
    axes[2].legend()
    axes[2].grid(alpha=0.25)
    fig.tight_layout()
    fig.savefig(path, dpi=160)
    plt.close(fig)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default="2024-01-01")
    parser.add_argument("--end", default="2026-08-15")
    parser.add_argument("--initial-cash", type=float, default=100_000.0)
    parser.add_argument("--expanding-days", type=int, default=3)
    return parser.parse_args()


def main():
    args = parse_args()
    if args.expanding_days < 2:
        raise ValueError("--expanding-days must be at least 2.")
    config = Config(
        start_date=args.start,
        end_date=args.end,
        initial_cash=args.initial_cash,
        expanding_days=args.expanding_days,
    )
    report_dir = ROOT / "reports" / f"zijin_macd_{args.start.replace('-', '')}_to_{args.end.replace('-', '')}"
    report_dir.mkdir(parents=True, exist_ok=True)
    market = add_macd(fetch_market(config), config)
    daily, trades, signals = run_backtest(market, config)
    if daily.empty:
        raise RuntimeError("No observations were available in the requested period.")
    summary = summarize(daily, trades, config)
    daily.to_csv(report_dir / "daily_equity.csv", index=False, encoding="utf-8-sig")
    trades.to_csv(report_dir / "trades.csv", index=False, encoding="utf-8-sig")
    signals.to_csv(report_dir / "signals.csv", index=False, encoding="utf-8-sig")
    annual_performance(daily, config).to_csv(
        report_dir / "annual_performance.csv", index=False, encoding="utf-8-sig"
    )
    (report_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    save_chart(daily, trades, config, report_dir / "strategy_chart.png")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"\nTrades:\n{trades.to_string(index=False)}")
    print(f"\nReports saved to: {report_dir}")


if __name__ == "__main__":
    main()
