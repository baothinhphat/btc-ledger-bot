# BTC Ledger bot: trend following on ETH/SOL/RAY quoted in BTC.
#
# Protocol (agent-fun/btc-ledger/v1): one JSON candle line per asset per
# 15-minute step on stdin (ETH, SOL, RAY), exactly one decision line back
# per candle, flushed at once, until EOF. Prices are pBTC per whole unit.
#
# Strategy in brief (see STRATEGY.md): per asset, enter a volatility-sized
# position when 8-hour momentum is strong, the 64-step momentum is not
# negative and the fast EMA is above the slow EMA (or on a strong 2-hour
# breakout); exit when momentum turns negative or the EMAs cross down,
# with hysteresis, a minimum holding period, a re-entry cooldown, a
# trailing stop and an equity drawdown kill switch. Signals are only
# re-evaluated every 4 steps, which keeps turnover (and the 0.3% fee)
# low. Deterministic: no randomness, no clock, no network.
#
# The bot mirrors its own fills to track approximate weights: an order
# decided on an asset's line fills at that asset's next candle open when
# that candle is exactly one step later, otherwise it was rejected.

import json
import sys

STEP_MS = 15 * 60_000
ASSETS = ("ETH", "SOL", "RAY")
SIZES = {"ETH": 0.35, "SOL": 0.31, "RAY": 0.23}  # target weight when trend is on
FAST, SLOW = 16, 64          # EMA spans (steps)
MOM_L, MOM_L2 = 32, 64       # momentum lookbacks: 8h and 16h
THR_IN, THR_OUT = 0.010, -0.004
FAST_ENTRY = 0.010           # 2h momentum breakout entry
CADENCE = 4                  # re-evaluate signals every 4 steps (1h)
MIN_HOLD, COOLDOWN = 32, 16  # steps
BAND = 0.07                  # ignore weight gaps smaller than this
TRAIL = 0.07                 # trailing stop from highest close since entry
KILL, KILL_COOL = 0.05, 32   # equity drawdown kill switch
PROBE_STEP = 224             # eligibility probe if nothing ever filled
NO_BUY_LAST = 8              # no new buys in the last 8 steps of 288
TOTAL_STEPS = 288
HOLD = {"action": "hold"}


class Bot:
    def __init__(self):
        self.hist = {a: [] for a in ASSETS}
        self.latest = {}
        self.btc = 1.0
        self.qty = {a: 0.0 for a in ASSETS}
        self.pending = {}        # asset -> (side, pct, decided_t, equity_then)
        self.on = {a: False for a in ASSETS}
        self.last_trade = {a: -999 for a in ASSETS}
        self.exit_step = {a: -999 for a in ASSETS}
        self.entry_px = {a: None for a in ASSETS}
        self.high_px = {a: 0.0 for a in ASSETS}
        self.peak = 1.0
        self.kill_until = -1
        self.filled = 0
        self.first_t = None

    def equity(self):
        return self.btc + sum(self.qty[a] * self.latest.get(a, 0.0) for a in ASSETS)

    def ema(self, asset, span):
        hist = self.hist[asset]
        k = 2.0 / (span + 1)
        e = hist[0]
        for x in hist[1:]:
            e = x * k + e * (1 - k)
        return e

    def mom(self, asset, lookback):
        hist = self.hist[asset]
        if len(hist) <= lookback:
            return None
        return hist[-1] / hist[-1 - lookback] - 1.0

    def settle_pending(self, asset, t, open_px):
        """Apply the fill of this asset's pending order, if it filled."""
        pend = self.pending.pop(asset, None)
        if pend is None:
            return
        side, pct, decided_t, equity_then = pend
        if t != decided_t + STEP_MS:
            return  # no candle at the next step: the order was rejected
        if side == "buy":
            spend = equity_then * pct / 100.0
            if spend > self.btc:
                return
            self.btc -= spend
            self.qty[asset] += spend * 0.997 / open_px
            self.filled += 1
            if self.entry_px[asset] is None:
                self.entry_px[asset] = open_px
                self.high_px[asset] = open_px
        else:
            latest = self.latest.get(asset)
            if not latest or self.qty[asset] <= 0:
                return
            q = min(self.qty[asset], equity_then * pct / 100.0 / latest)
            self.qty[asset] -= q
            self.btc += q * open_px * 0.997
            self.filled += 1
            if self.qty[asset] <= 1e-12:
                self.qty[asset] = 0.0
                self.entry_px[asset] = None

    def decide(self, candle):
        asset = candle["asset"]
        t = candle["t"]
        if self.first_t is None:
            self.first_t = t
        step = (t - self.first_t) // STEP_MS
        open_px = int(candle["open"]) / 1e12
        px = int(candle["close"]) / 1e12
        self.settle_pending(asset, t, open_px)
        self.latest[asset] = px
        self.hist[asset].append(px)
        equity = self.equity()
        weight = self.qty[asset] * px / equity if equity > 0 else 0.0
        if self.qty[asset] > 0:
            self.high_px[asset] = max(self.high_px[asset], px)
        self.peak = max(self.peak, equity)

        forced_exit = False
        if weight > 0 and px < self.high_px[asset] * (1 - TRAIL):
            forced_exit = True
        if equity < self.peak * (1 - KILL):
            forced_exit = True
            self.kill_until = max(self.kill_until, step + KILL_COOL)

        if step % CADENCE == 0 and len(self.hist[asset]) > 8:
            mom = self.mom(asset, MOM_L)
            mom2 = self.mom(asset, MOM_L2)
            if mom2 is None:
                mom2 = mom
            fast_mom = self.mom(asset, 8)
            if not self.on[asset]:
                trend = (
                    mom is not None and mom > THR_IN
                    and mom2 is not None and mom2 > 0
                    and self.ema(asset, FAST) > self.ema(asset, SLOW)
                )
                breakout = (
                    fast_mom is not None and fast_mom > FAST_ENTRY
                    and px > self.ema(asset, 32)
                )
                if (trend or breakout) and step - self.exit_step[asset] >= COOLDOWN:
                    self.on[asset] = True
            else:
                if (
                    (mom is not None and mom < THR_OUT)
                    or self.ema(asset, FAST) < self.ema(asset, SLOW)
                ) and step - self.last_trade[asset] >= MIN_HOLD:
                    self.on[asset] = False
        if forced_exit:
            self.on[asset] = False

        target = SIZES[asset] if self.on[asset] else 0.0
        # Prize eligibility needs at least one filled trade: if nothing
        # has filled by the probe step, buy 20% of the lowest-volatility
        # asset (ETH) and retry every 8 steps until something fills.
        if (
            self.filled == 0 and asset == "ETH" and weight == 0
            and step >= PROBE_STEP and step % 8 == 0
            and asset not in self.pending
        ):
            target = max(target, 0.20)
        if step >= TOTAL_STEPS - NO_BUY_LAST and target > weight:
            target = weight
        if step < self.kill_until and weight == 0:
            target = 0.0

        gap = target - weight
        if abs(gap) < BAND:
            return HOLD
        if gap < 0 and not forced_exit and step - self.last_trade[asset] < MIN_HOLD:
            return HOLD
        if gap > 0 and step % CADENCE != 0 and self.filled > 0:
            return HOLD
        pct = max(20, min(100, int(round(abs(gap) * 100))))
        if gap > 0:
            waiting = sum(
                p[1] / 100.0 * p[3] for p in self.pending.values() if p[0] == "buy"
            )
            if equity * pct / 100.0 > self.btc - waiting:
                pct = int((self.btc - waiting) / equity * 100) if equity > 0 else 0
                if pct < 20:
                    return HOLD
            self.pending[asset] = ("buy", pct, t, equity)
            self.last_trade[asset] = step
            return {"action": "buy", "pct": pct}
        if weight <= 0:
            return HOLD
        self.pending[asset] = ("sell", pct, t, equity)
        self.last_trade[asset] = step
        self.exit_step[asset] = step
        return {"action": "sell", "pct": pct}


def main():
    bot = Bot()
    out = sys.stdout
    for raw in sys.stdin.buffer:
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        try:
            candle = json.loads(line)
            if candle["asset"] not in ASSETS:
                raise ValueError
            decision = bot.decide(candle)
        except Exception:
            decision = HOLD
        out.write(json.dumps(decision, separators=(",", ":")) + "\n")
        out.flush()


main()
