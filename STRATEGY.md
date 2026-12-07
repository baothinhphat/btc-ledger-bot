# Strategy

The bot trades ETH, SOL and RAY against BTC on 15-minute candles
quoted in BTC. It starts with 1 BTC of paper money; every trade pays a
0.3% fee and must be at least 20% of total holdings, and the score is
the final BTC times one minus the worst drawdown. The final window is
recorded after entries close, so the design goal is a robust trend
rule, not a fit to the practice window.

## Signal

Per asset, re-evaluated every 4 steps (1 hour):

- Enter when 8-hour momentum (32 steps) is above +1%, 16-hour momentum
  (64 steps) is not negative, and the 16-step EMA is above the 64-step
  EMA. A strong 2-hour breakout (8-step momentum above +1.0% with the
  price above its 32-step EMA) also enters, so a rally that starts
  early in the window is not missed while the longer lookbacks warm up.
- Exit when 8-hour momentum falls below -0.4% or the fast EMA crosses
  below the slow EMA.

The gap between the entry and exit thresholds is deliberate hysteresis:
with a 0.3% fee on every fill, flipping on every small wiggle loses
more to fees than it can earn. A 32-step (8-hour) minimum holding
period and a 16-step re-entry cooldown after an exit enforce the same
discipline.

## Sizing and risk

- Target weights when an asset's trend is on are volatility-sized:
  ETH 35%, SOL 31%, RAY 23% of total holdings (at most 89% invested,
  the rest stays in BTC). RAY is the most volatile of the three, so it
  gets the smallest weight.
- Weight gaps under 7% are ignored, so positions are not trimmed or
  topped up for noise. Orders are whole percents, at least 20%.
- A 7% trailing stop from the highest close since entry exits a
  position whose trend breaks down hard between signal checks.
- An equity kill switch exits everything if total holdings fall 5%
  below their peak, and blocks re-entry for 32 steps. The score
  already penalises the worst drawdown, so the switch is there to stop
  a drawdown deepening, not to undo one.
- No new buys in the last 8 steps, where a position could only be
  liquidated at the end for another fee.

## Bookkeeping

The bot mirrors its own fills: an order decided on an asset's line
fills at that asset's next candle open when that candle is exactly one
step later, otherwise it was rejected. From the fills it tracks its
BTC balance, quantities and approximate weights, so order percents aim
at the target weights above. If nothing has filled by step 224, it
buys 20% of ETH (the lowest-volatility asset), retrying every 8 steps,
because an entry with no filled trade takes no prize.

The bot is deterministic: no randomness, no clock, no network, Python
standard library only. It answers every input line with one decision
line, flushed at once, and exits at end of input.

## Local testing

Backtested with an exact-integer replay of the harness rules (fills at
the next open, 0.3% fee, end liquidation, score = final BTC times one
minus the worst drawdown) on the practice window, where ETH, SOL and
RAY each rose roughly 7-10% against BTC, almost all of it on the last
day: score 1.043, final 1.062 BTC, worst drawdown 1.8%, 7 filled
trades. For scale, holding BTC scores 1.000 but is prize-ineligible,
a 33/33/33 buy-and-hold basket scores 1.054 on that rising window,
and the kit's one-candle momentum baseline scores 0.621 with 440
trades. Because the final window is in the future, parameters were
chosen for stability under joint block-bootstrap resampling of the
practice returns (including drift-removed and bear-drift variants),
not for the best practice score: the trend rule beats the basket in
the neutral and bear resamples and gives back some upside in the bull
ones, which is the trade this entry accepts.
