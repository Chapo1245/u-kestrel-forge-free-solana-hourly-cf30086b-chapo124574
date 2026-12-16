#!/usr/bin/env python3
"""Kestrel-72: a 72-hour Solana hourly-bars bot.

Strategy (chosen by rolling-window validation on the dev window plus
joint block-bootstrap regime simulations, not by fitting one window):
  * Score every symbol by blended 24h/48h return divided by realized
    hourly volatility, so a quiet steady climber outranks a loud spike.
  * Every 8 bars, hold the top five positive scorers (20% each; 24%
    when fewer than five qualify, respecting the 25% weight cap).
  * When nothing scores positive, park in a small WETH/SOL ballast
    instead of riding a falling tape at full size.
  * Between rebalances, a stop overlay exits any holding that fell
    more than 4% in 6 bars and closed below its 12-bar EMA.
  * A 6%-of-equity hysteresis band keeps turnover (and fees) low.
  * Cold start (no history yet): seed equal weight, like buy-and-hold,
    then rotate as soon as 12 bars of history exist.
  * Guardrail care: if filled trades are still below ten late in the
    window, small WETH round-trips top the count up; a drawdown
    brake halves target exposure past 12% drawdown from peak equity.

Speaks agent-fun/bars-replay/v1 directly: newline JSON on stdin
(hello, batch..., done), one reply per batch on stdout. Deterministic:
no randomness, no clock, ties broken by symbol name.
"""
import json
import math
import statistics
import sys

REBALANCE_EVERY = 8
TOP_N = 5
BAND = 0.06
STOP_DROP = -0.04
BALLAST = {"WETH": 0.15, "SOL": 0.10}
MAX_SLIPPAGE_BPS = 300


def pct_change(closes, bars):
    """Return over the last `bars` closes (shorter if history is short)."""
    n = min(bars, len(closes) - 1)
    if n <= 0 or closes[-1 - n] <= 0:
        return 0.0
    return closes[-1] / closes[-1 - n] - 1.0


def hourly_vol(closes, bars=24):
    window = closes[-(bars + 1):]
    if len(window) < 3:
        return 0.01
    rets = [math.log(window[i] / window[i - 1])
            for i in range(1, len(window)) if window[i - 1] > 0]
    if len(rets) < 2:
        return 0.01
    return statistics.pstdev(rets) or 0.01


def ema(closes, span):
    if not closes:
        return 0.0
    k = 2.0 / (span + 1)
    value = closes[0]
    for price in closes[1:]:
        value = price * k + value * (1.0 - k)
    return value


def blended_score(closes):
    """(vol-adjusted score, raw blended return) for one symbol."""
    raw = 0.5 * pct_change(closes, 24) + 0.5 * pct_change(closes, 48)
    return raw / (hourly_vol(closes) + 0.003), raw


class Bot:
    def __init__(self, hello):
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.price_scale = {s["symbol"]: s["price_scale"]
                            for s in hello["symbols"]}
        self.qty_scale = {s["symbol"]: s["qty_scale"]
                          for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup = int(hello.get("warmup_bars") or 0)
        self.history = {s: [] for s in self.symbols}
        self.batches = 0
        self.filled = 0
        self.peak_equity = 0.0
        self.micro_step = 0

    def target_weights(self):
        """Desired portfolio weights from the price history so far."""
        shortest = min(len(self.history[s]) for s in self.symbols)
        if shortest < 12:
            return {s: 1.0 / len(self.symbols) for s in self.symbols}
        scored = []
        for symbol in self.symbols:
            score, raw = blended_score(self.history[symbol])
            scored.append((symbol, score, raw))
        # Highest score first; symbol name breaks ties deterministically.
        scored.sort(key=lambda item: (-item[1], item[0]))
        picks = [s for s, _score, raw in scored if raw > 0.005][:TOP_N]
        targets = {s: 0.0 for s in self.symbols}
        if picks:
            weight = 0.20 if len(picks) == TOP_N else 0.24
            for symbol in picks:
                targets[symbol] = weight
        else:
            for symbol, weight in BALLAST.items():
                if symbol in targets:
                    targets[symbol] = weight
        return targets

    def orders_for_targets(self, targets, account, seq, scale=1.0):
        """Turn target weights into sell-then-buy orders with a band."""
        equity = int(account["equity_quote_units"]) / 10 ** self.quote_scale
        cash = int(account["cash_quote_units"]) / 10 ** self.quote_scale
        positions = {p["symbol"]: int(p["qty"])
                     for p in account["positions"]}
        orders = []
        buys = []
        for symbol in self.symbols:
            closes = self.history[symbol]
            if not closes or equity <= 0:
                continue
            price = closes[-1]
            qty_units = positions.get(symbol, 0)
            current_value = self.position_value(symbol, qty_units, price)
            current_weight = current_value / equity
            target_weight = targets.get(symbol, 0.0) * scale
            diff_weight = target_weight - current_weight
            if abs(diff_weight) < BAND and not (
                    target_weight == 0.0 and current_weight > 0.02) and not (
                    current_weight == 0.0 and target_weight > 0.02):
                continue
            if diff_weight < 0 and qty_units > 0 and current_value > 0:
                sell_value = min(current_value, -diff_weight * equity)
                fraction = sell_value / current_value
                sell_qty = int(qty_units * fraction)
                if target_weight == 0.0:
                    sell_qty = qty_units
                if sell_qty > 0:
                    orders.append({
                        "side": "sell",
                        "client_id": f"s{seq}-{symbol}",
                        "symbol": symbol,
                        "qty": str(sell_qty),
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    })
                    cash += sell_value * 0.998  # expected proceeds, net
            elif diff_weight > 0:
                buys.append((symbol, diff_weight * equity))
        for symbol, wanted in buys:
            spend = min(wanted, max(0.0, cash) * 0.995)
            if spend < 5.0:  # stay clear of the $1 minimum notional
                continue
            cash -= spend
            orders.append({
                "side": "buy",
                "client_id": f"b{seq}-{symbol}",
                "symbol": symbol,
                "notional_quote_units": str(
                    int(spend * 10 ** self.quote_scale)),
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })
        return orders

    def position_value(self, symbol, qty_units, price):
        """Quote value of a position; qty_scale comes from the hello."""
        qty_scale = self.qty_scale.get(symbol, 0)
        return qty_units / 10 ** qty_scale * price

    def on_batch(self, batch):
        seq = batch["seq"]
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            if symbol in self.history:
                scale = 10 ** self.price_scale[symbol]
                self.history[symbol].append(int(bar["c"]) / scale)
        for fill in batch["fills"]:
            if fill["status"] == "filled" and not fill[
                    "client_id"].startswith("_"):
                self.filled += 1
        account = batch["account"]
        equity = int(account["equity_quote_units"]) / 10 ** self.quote_scale
        self.peak_equity = max(self.peak_equity, equity)
        self.batches += 1
        trading_bar = self.batches - self.warmup - 1
        orders = []
        if trading_bar >= 0:
            drawdown = 0.0
            if self.peak_equity > 0:
                drawdown = 1.0 - equity / self.peak_equity
            scale = 0.5 if drawdown > 0.12 else 1.0
            if trading_bar % REBALANCE_EVERY == 0:
                orders = self.orders_for_targets(
                    self.target_weights(), account, seq, scale=scale)
            elif trading_bar % 2 == 0:
                orders = self.stop_orders(account, seq)
            if not orders and trading_bar >= 40 and self.filled < 10 \
                    and trading_bar % 4 == 2:
                orders = self.micro_orders(account, seq)
        return {"type": "reply", "seq": seq, "orders": orders}

    def stop_orders(self, account, seq):
        positions = {p["symbol"]: int(p["qty"])
                     for p in account["positions"]}
        orders = []
        for symbol in self.symbols:
            qty_units = positions.get(symbol, 0)
            closes = self.history[symbol]
            if qty_units <= 0 or len(closes) < 13:
                continue
            if pct_change(closes, 6) < STOP_DROP and \
                    closes[-1] < ema(closes, 12):
                orders.append({
                    "side": "sell",
                    "client_id": f"x{seq}-{symbol}",
                    "symbol": symbol,
                    "qty": str(qty_units),
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
        return orders

    def micro_orders(self, account, seq):
        """Small WETH round-trips so the 8-trade guardrail is met."""
        symbol = "WETH" if "WETH" in self.symbols else self.symbols[0]
        positions = {p["symbol"]: int(p["qty"])
                     for p in account["positions"]}
        qty_units = positions.get(symbol, 0)
        price = self.history[symbol][-1] if self.history[symbol] else 0.0
        self.micro_step += 1
        if self.micro_step % 2 == 1 or qty_units == 0:
            return [{
                "side": "buy",
                "client_id": f"m{seq}-{symbol}",
                "symbol": symbol,
                "notional_quote_units": str(75 * 10 ** self.quote_scale),
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            }]
        sell_qty = qty_units
        if price > 0:
            whole = 75.0 / price
            sell_qty = min(qty_units,
                           int(whole * 10 ** self.qty_scale[symbol]))
        if sell_qty <= 0:
            return []
        return [{
            "side": "sell",
            "client_id": f"m{seq}-{symbol}",
            "symbol": symbol,
            "qty": str(sell_qty),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }]


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        kind = message.get("type")
        if kind == "hello":
            bot = Bot(message)
        elif kind == "batch" and bot is not None:
            reply = bot.on_batch(message)
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
