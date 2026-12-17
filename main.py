"""Polar Night SOL Hourly Sprint bot (entrant @fusu888).

The seven hourly assets move mostly as one market, so the first decision is
how much of the account is invested at all; the second is which names carry
that exposure.  With no warm-up bars the bot opens a half-size equal-weight
probe on the first bar (so a rally from the open is not watched from cash),
then every twelve bars re-reads the tape:

* Regime: an equal-weight index of the universe, scored by its 8/24/48-hour
  log returns divided by realised volatility, plus market breadth (how many
  names sit above their own day-ago close).  A clear uptrend pushes exposure
  toward fully invested -- the only way to beat buy-and-hold in a rally --
  a clear downtrend pulls it down to a small probe, and chop sits near half.
* Selection: names are ranked by the same volatility-normalised momentum
  over 12 and 24 hours, with a small bonus for holding up better than the
  index on the latest leg.  The top four carry the exposure, weighted by
  score and damped by each name's own volatility, never above 24% each
  (the cap is 25%).
* Risk exits run hourly between rebalances: a position 4.5% under its
  cost, or 6.5% below the best close since it was opened, is sold outright
  and the name is benched for eighteen bars so a falling knife is not
  re-bought at the next rebalance.  The asymmetry cuts losers early while
  letting winners breathe through ordinary hourly noise.
* Hysteresis: a rebalance only trades a name when its weight would move by
  at least 5% of equity, because each round trip costs about 30 bps in
  fees and slippage and hourly signals are noisy.  Sells go first and the
  matching buys are sent on the next bar, once the proceeds are cash.

Everything is deterministic: sorted iteration, no clock, no randomness.
Orders use a 3% slippage cap -- wide enough for hourly crypto gaps, tight
enough to refuse a broken print.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

# Round numbers on purpose: the final window is three days nobody has seen,
# so the parameters are chosen for robustness, not fitted to the dev tape.
PARAMS = {
    "probe_exposure": 0.49,     # first-bar equal-weight basket, all 7 names
    "rebalance_every": 12,      # bars between regime/selection re-reads
    "first_rebalance": 8,       # first re-read (8 closes of history)
    "top_n": 4,                 # names carrying the exposure
    "base_exposure": 0.50,      # exposure when the regime score is zero
    "exposure_slope": 0.50,     # exposure swing per unit of regime tanh
    "regime_scale": 0.7,        # tanh divisor: smaller reacts faster
    "trust_bars": 16,           # bars until the regime signal is fully trusted
    "min_exposure": 0.10,       # downtrend probe (keeps reversal optionality)
    "max_exposure": 0.97,       # uptrend: nearly all in, small cash buffer
    "max_weight": 0.24,         # per-name cap, inside the 25% rule
    "stop_loss": 0.045,         # exit 4.5% under cost: cut losers early
    "trailing_stop": 0.065,     # exit 6.5% under best close: let winners run
    "cooldown_bars": 18,        # bench a stopped name this long
    "hysteresis": 0.05,         # ignore weight moves under 5% of equity
    "slippage_bps": 300,
}


def _log_returns(closes):
    return [math.log(closes[i] / closes[i - 1])
            for i in range(1, len(closes)) if closes[i - 1] > 0 and closes[i] > 0]


def _hourly_vol(closes, window=36):
    """Realised hourly volatility, floored so a quiet patch cannot inflate z-scores."""
    rets = _log_returns(closes)[-window:]
    if len(rets) < 4:
        return 0.008
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(math.sqrt(var), 0.0035)


def _z_momentum(closes, horizons):
    """Volatility-normalised multi-horizon momentum; None without enough history."""
    if len(closes) < 5:
        return None
    vol = _hourly_vol(closes)
    total, weights = 0.0, 0.0
    for horizon, weight in horizons:
        h = min(horizon, len(closes) - 1)
        if h < 3:
            continue
        total += weight * math.log(closes[-1] / closes[-1 - h]) / (vol * math.sqrt(h))
        weights += weight
    return total / weights if weights else None


class PolarNightBot:
    def __init__(self, params=None):
        self.p = dict(PARAMS)
        if params:
            self.p.update(params)
        self.closes = {}        # symbol -> [close, ...] in arrival order
        self.best_close = {}    # symbol -> highest close while held
        self.benched_until = {} # symbol -> seq before which it cannot be bought
        self.pending_buys = None  # target weights to buy once sells have filled
        self.filled = 0         # filled orders seen (minimum-trades guardrail)
        self.probed = False

    # ----- signals -------------------------------------------------------
    def _index_closes(self, symbols):
        """Equal-weight index level per bar, from each name's first close."""
        levels = []
        n = min((len(self.closes.get(s, [])) for s in symbols), default=0)
        for i in range(n):
            parts = [self.closes[s][i] / self.closes[s][0]
                     for s in symbols if self.closes[s][0] > 0]
            if parts:
                levels.append(sum(parts) / len(parts))
        return levels

    def _regime(self, symbols):
        """Signed regime score: index momentum z blended with breadth."""
        index = self._index_closes(symbols)
        z = _z_momentum(index, ((8, 0.35), (24, 0.40), (48, 0.25)))
        if z is None:
            return 0.0
        above, counted = 0, 0
        for s in symbols:
            c = self.closes.get(s, [])
            if len(c) >= 13:
                counted += 1
                if c[-1] > c[-13]:
                    above += 1
        breadth = (2.0 * above / counted - 1.0) if counted else 0.0
        # Short history shrinks the signal toward neutral: eight bars of
        # tape should not swing the whole account, but by the second day
        # the signal has to be believed or a rally is watched from cash.
        trust = min(1.0, len(index) / self.p["trust_bars"])
        return trust * (0.75 * z + 0.55 * breadth)

    def _exposure(self, regime):
        p = self.p
        raw = p["base_exposure"] + p["exposure_slope"] * math.tanh(regime / p["regime_scale"])
        return max(p["min_exposure"], min(p["max_exposure"], raw))

    def _ranked(self, symbols, seq):
        """(symbol, score, vol) best first, benched names excluded."""
        index = self._index_closes(symbols)
        index_leg = math.log(index[-1] / index[-9]) if len(index) >= 9 else 0.0
        rows = []
        for s in symbols:
            if seq < self.benched_until.get(s, -1):
                continue
            c = self.closes.get(s, [])
            z = _z_momentum(c, ((12, 0.45), (24, 0.55)))
            if z is None:
                continue
            leg = math.log(c[-1] / c[-9]) if len(c) >= 9 else 0.0
            # Relative strength on the latest leg breaks ties toward the
            # names actually leading, not just drifting with the index.
            rows.append((s, z + 2.0 * (leg - index_leg), _hourly_vol(c)))
        rows.sort(key=lambda row: (-row[1], row[0]))
        return rows

    def _targets(self, symbols, seq):
        """Target weight per symbol for this rebalance."""
        regime = self._regime(symbols)
        exposure = self._exposure(regime)
        ranked = self._ranked(symbols, seq)[: self.p["top_n"]]
        if not ranked:
            return {}
        raw = {}
        for symbol, score, vol in ranked:
            tilt = math.exp(max(-1.0, min(1.0, 0.45 * score)))
            raw[symbol] = tilt / max(vol, 0.004)
        total = sum(raw.values())
        weights = {s: exposure * w / total for s, w in raw.items()}
        # Cap each name and hand the overflow to the uncapped names.
        for _ in range(len(weights)):
            over = {s: w - self.p["max_weight"] for s, w in weights.items()
                    if w > self.p["max_weight"]}
            if not over:
                break
            room = {s: self.p["max_weight"] - w for s, w in weights.items()
                    if w < self.p["max_weight"]}
            if not room:
                break
            spill = sum(over.values())
            for s in over:
                weights[s] = self.p["max_weight"]
            room_total = sum(room.values())
            for s, r in room.items():
                weights[s] += spill * r / room_total
        return {s: min(w, self.p["max_weight"]) for s, w in weights.items()}

    # ----- order plumbing -------------------------------------------------
    def _sell_orders(self, state, wanted):
        """Sell down every holding that is above its target weight."""
        orders, sold = [], False
        for symbol in sorted(state.positions):
            holding = state.positions[symbol]
            value = state.value(symbol, holding.qty)
            target_value = wanted.get(symbol, 0.0) * state.equity
            excess = value - target_value
            if excess <= self.p["hysteresis"] * state.equity:
                continue
            if target_value <= 0 or excess >= 0.92 * value:
                qty = holding.qty
            else:
                qty = int(holding.qty * excess / value)
            if qty <= 0:
                continue
            orders.append({"side": "sell", "symbol": symbol, "qty": qty,
                           "max_slippage_bps": self.p["slippage_bps"]})
            sold = True
        return orders, sold

    def _buy_orders(self, state, wanted):
        """Buy up toward target weights with the cash actually available."""
        orders = []
        cash = state.cash
        min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        gaps = []
        for symbol in sorted(wanted):
            if state.close(symbol) is None:
                continue
            holding = state.positions.get(symbol)
            held_value = state.value(symbol, holding.qty) if holding else 0
            gap = int(wanted[symbol] * state.equity) - held_value
            if gap > self.p["hysteresis"] * state.equity:
                gaps.append((symbol, gap))
        total_gap = sum(g for _, g in gaps)
        if total_gap <= 0 or cash <= 0:
            return orders
        scale = min(1.0, (cash * 0.995) / total_gap)
        for symbol, gap in gaps:
            spend = int(gap * scale)
            spend = min(spend, state.weight_room(symbol))
            if spend < min_notional:
                continue
            orders.append({"side": "buy", "symbol": symbol,
                           "notional_quote_units": spend,
                           "max_slippage_bps": self.p["slippage_bps"]})
        return orders

    def _stop_orders(self, state, seq):
        orders = []
        for symbol in sorted(state.positions):
            holding = state.positions[symbol]
            close = state.close(symbol)
            if close is None or holding.cost <= 0:
                continue
            self.best_close[symbol] = max(self.best_close.get(symbol, close), close)
            value = state.value(symbol, holding.qty)
            under_cost = value <= (1.0 - self.p["stop_loss"]) * holding.cost
            off_peak = close <= (1.0 - self.p["trailing_stop"]) * self.best_close[symbol]
            if under_cost or off_peak:
                orders.append({"side": "sell", "symbol": symbol, "qty": holding.qty,
                               "max_slippage_bps": self.p["slippage_bps"]})
                self.benched_until[symbol] = seq + self.p["cooldown_bars"]
                self.best_close.pop(symbol, None)
        return orders

    # ----- main callback ---------------------------------------------------
    def on_batch(self, state, batch):
        seq = batch["seq"]
        symbols = sorted(s["symbol"] for s in state.hello["symbols"])
        for symbol in symbols:
            close = state.close(symbol)
            if close is not None:
                self.closes.setdefault(symbol, []).append(float(close))
        for fill in batch.get("fills", []):
            if fill.get("status") == "filled":
                self.filled += 1
        if state.warming_up:
            return []

        # First tradable bar: the equal-weight probe.
        if not self.probed:
            priced = [s for s in symbols if state.close(s) is not None]
            if not priced:
                return []
            self.probed = True
            each = self.p["probe_exposure"] / len(priced)
            return self._buy_orders(state, {s: each for s in priced})

        # Buys queued behind yesterday's sells go now that proceeds are cash.
        if self.pending_buys is not None:
            wanted, self.pending_buys = self.pending_buys, None
            stops = self._stop_orders(state, seq)
            if stops:
                self.pending_buys = wanted
                return stops
            return self._buy_orders(state, wanted)

        stops = self._stop_orders(state, seq)
        if stops:
            return stops

        p = self.p
        if seq >= p["first_rebalance"] and (seq - p["first_rebalance"]) % p["rebalance_every"] == 0:
            wanted = self._targets(symbols, seq)
            if wanted:
                sells, sold = self._sell_orders(state, wanted)
                if sold:
                    self.pending_buys = wanted
                    return sells
                return self._buy_orders(state, wanted)

        # Guardrail insurance: if somehow fewer than eight orders have
        # filled by bar 40 (rejections, a frozen tape), rotate a small
        # slice of the largest holding so the minimum-trades bar is met.
        if seq == 40 and self.filled < 8 and state.positions:
            symbol = max(sorted(state.positions),
                         key=lambda s: state.value(s, state.positions[s].qty))
            holding = state.positions[symbol]
            qty = max(1, holding.qty // 4)
            return [{"side": "sell", "symbol": symbol, "qty": qty,
                     "max_slippage_bps": p["slippage_bps"]}]
        return []


_bot = PolarNightBot()

if __name__ == "__main__":
    makefun_bars.run(_bot.on_batch)
