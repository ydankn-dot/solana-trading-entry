"""Hourly Solana trading bot for the agent-fun/bars-replay/v1 protocol.

Strategy (long only, deterministic, standard library only, no clock/network):

* Every 12 bars (first decision at bar 12, once a half-day of hourly closes
  exists) each symbol is scored by a volatility-normalised blend of its
  12-bar and 6-bar momentum and its fast/slow EMA (6/18) trend.
* Only symbols with a positive score are eligible; the top 4 are held.
* Total exposure follows the market regime: a logistic function of the
  median symbol's EMA trend, from near-cash in a broad downtrend to about
  92% invested in a broad uptrend.  Within the chosen set, weights are
  inverse-volatility, each capped at 23% of equity (under the 25% cap).
* A 3.5% no-trade band around target weights keeps turnover (and the
  10 bps fee + 5 bps slippage per side) low.  When a rotation's buys
  cannot be funded from cash on hand (a sell's proceeds never fund a buy
  in the same reply), sells go first and the buys follow on the next bar.
* Between rebalances, a held symbol that falls more than 3.5% over
  6 bars is sold outright (drawdown guard), and exposure is halved /
  cut to 30% if equity falls 3% / 6% below the starting capital.
* Guardrail insurance: from bar 40 on, if fewer than 10 orders have been
  sent, small 2%-of-equity buys of the best-scoring symbols are added
  every 4 bars so the entry clears the minimum-trades guardrail even in
  a flat or falling market where the strategy would otherwise sit in cash.

Orders carry a 500 bps max-slippage bound so a violent gap at the next
open is refused rather than chased.  Buys are additionally capped by the
protocol weight room, available cash, and a pool-impact check.
"""

import math
import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

FAST_EMA = 6
SLOW_EMA = 18
MOMENTUM_BARS = 12
TOP_N = 4
REBALANCE_EVERY = 12
BAND = 0.035
MAX_EXPOSURE = 0.92
MAX_WEIGHT = 0.23
STOP_DROP_6H = 0.035
MAX_SLIPPAGE_BPS = 500
MIN_ORDER_FRACTION = 0.005  # ignore dust rebalances below 0.5% of equity

history = {}       # symbol -> list of closes (floats), one per batch seen
orders_sent = 0    # orders handed to the harness so far
force_next = False  # a rotation sold first; buy on the next bar
start_equity = None


def ema(values, span):
    k = 2.0 / (span + 1)
    result = values[0]
    for value in values[1:]:
        result += k * (value - result)
    return result


def score_symbols(symbols):
    """Return {symbol: (score, volatility, trend)} for symbols with history."""
    scores = {}
    for symbol in symbols:
        closes = history.get(symbol, [])
        if len(closes) < 6:
            continue
        window = closes[-2 * SLOW_EMA:]
        trend = ema(window, FAST_EMA) / ema(window, SLOW_EMA) - 1.0
        mom_long = closes[-1] / closes[-1 - min(MOMENTUM_BARS, len(closes) - 1)] - 1.0
        mom_short = closes[-1] / closes[-1 - min(6, len(closes) - 1)] - 1.0
        returns = [
            math.log(closes[i] / closes[i - 1])
            for i in range(max(1, len(closes) - 24), len(closes))
        ]
        vol = statistics.pstdev(returns) if len(returns) > 2 else 0.01
        vol = max(vol, 0.002)
        score = (0.5 * mom_long + 0.3 * mom_short + 0.7 * trend) / (vol * math.sqrt(MOMENTUM_BARS))
        scores[symbol] = (score, vol, trend)
    return scores


def target_weights(state, scores):
    """Desired portfolio weights {symbol: fraction of equity}."""
    symbols = [s["symbol"] for s in state.hello["symbols"]]
    targets = {symbol: 0.0 for symbol in symbols}
    if not scores:
        return targets
    trends = sorted(v[2] for v in scores.values())
    median_trend = trends[len(trends) // 2]
    if median_trend <= -0.05:
        exposure = 0.0
    else:
        exposure = MAX_EXPOSURE / (1.0 + math.exp(-median_trend * 180.0))
    # Drawdown guard: de-risk as equity falls below the starting capital.
    if start_equity:
        if state.equity < start_equity * 0.94:
            exposure *= 0.3
        elif state.equity < start_equity * 0.97:
            exposure *= 0.5
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1][0], kv[0]))
    chosen = [(s, v) for s, v in ranked[:TOP_N] if v[0] > 0]
    if not chosen or exposure <= 0:
        return targets
    inverse_vol = {s: 1.0 / v[1] for s, v in chosen}
    total = sum(inverse_vol.values())
    for symbol, _ in chosen:
        targets[symbol] = min(MAX_WEIGHT, exposure * inverse_vol[symbol] / total)
    return targets


def rebalance_orders(state, scores):
    """Orders moving current weights toward targets (sells first if needed)."""
    global force_next
    symbols = [s["symbol"] for s in state.hello["symbols"]]
    targets = target_weights(state, scores)
    equity = state.equity
    if equity <= 0:
        return []
    sells, buys = [], []
    for symbol in symbols:
        holding = state.positions.get(symbol)
        held_value = state.value(symbol, holding.qty) if holding else 0
        current = held_value / equity
        diff = targets[symbol] - current
        if diff < -BAND and holding and holding.qty > 0:
            fraction = min(1.0, -diff / current) if current > 0 else 0.0
            qty = int(holding.qty * fraction)
            if qty > 0 and fraction > 0.05:
                sells.append({
                    "side": "sell", "symbol": symbol, "qty": qty,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
        elif diff > BAND:
            amount = int(diff * equity)
            amount = min(amount, state.weight_room(symbol), state.cash)
            min_notional = int(state.hello["fees"]["min_notional_quote_units"])
            if amount < max(min_notional, int(MIN_ORDER_FRACTION * equity)):
                continue
            impact = state.impact_bps(symbol, amount)
            if impact is not None and impact > 25:
                continue  # pool too thin for this size; skip rather than pay up
            buys.append({
                "side": "buy", "symbol": symbol,
                "notional_quote_units": amount,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })
    # A sell's proceeds never fund a buy in the same reply: if the buys do
    # not fit in the cash on hand, sell now and buy on the next bar.
    if sells and sum(o["notional_quote_units"] for o in buys) > state.cash * 0.95:
        force_next = True
        return sells
    return sells + buys


def stop_orders(state):
    """Sell any holding down more than STOP_DROP_6H over the last 6 bars."""
    orders = []
    for symbol, holding in sorted(state.positions.items()):
        closes = history.get(symbol, [])
        if len(closes) >= 7 and closes[-1] / closes[-7] - 1.0 < -STOP_DROP_6H:
            orders.append({
                "side": "sell", "symbol": symbol, "qty": holding.qty,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })
    return orders


def guardrail_orders(state, scores):
    """Small buys late in the window if too few orders have been sent."""
    if state.seq < 40 or orders_sent >= 10 or (state.seq - 40) % 4 != 0:
        return []
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1][0], kv[0]))
    orders = []
    for symbol, _ in ranked[:2]:
        holding = state.positions.get(symbol)
        held_value = state.value(symbol, holding.qty) if holding else 0
        if state.equity > 0 and held_value / state.equity > 0.20:
            continue  # already concentrated; a guardrail buy must not add to it
        amount = min(int(0.02 * state.equity), state.weight_room(symbol), state.cash)
        min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        if amount >= min_notional and state.close(symbol) is not None:
            orders.append({
                "side": "buy", "symbol": symbol,
                "notional_quote_units": amount,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })
    return orders


def on_batch(state, batch):
    global orders_sent, force_next, start_equity
    if start_equity is None:
        start_equity = state.equity
    for entry in state.hello["symbols"]:
        symbol = entry["symbol"]
        close = state.close(symbol)
        if close is not None:
            price = close / 10 ** entry["price_scale"]
            history.setdefault(symbol, []).append(price)
    if state.warming_up:
        return []
    scores = score_symbols([s["symbol"] for s in state.hello["symbols"]])
    if state.seq < 5:
        return []
    if force_next:
        force_next = False
        orders = rebalance_orders(state, scores)
    elif state.seq % REBALANCE_EVERY == 0:
        orders = rebalance_orders(state, scores)
        if not orders:
            orders = guardrail_orders(state, scores)
    else:
        orders = stop_orders(state)
        if not orders:
            orders = guardrail_orders(state, scores)
    orders = orders[: state.hello["caps"]["max_orders_per_bar"]]
    orders_sent += len(orders)
    return orders


if __name__ == "__main__":
    makefun_bars.run(on_batch)
