#!/usr/bin/env python3
"""Session-gated momentum bot for agent-fun/bars-replay/v1 (solana-bars-1h).

Idea, in one line: hourly crypto momentum is only worth paying fees for
while Europe and the US are both awake. Outside that overlap the book is
flat, so the bot never pays to sit through the thin, jumpy hours.

Rules of the strategy (all deterministic, standard library only):
  * One basket per session. Entry is decided on the bar closing 12:00
    UTC (fills land at the 12:00 open, as Europe's afternoon meets the
    US pre-market) and the whole basket is sold on the bar closing
    16:00 UTC, before the late-US fade. If nothing qualifies at 12:00,
    one second look is taken at 13:00; after that the day is done.
    Any position somehow open outside 12:00-16:00 UTC is sold at once:
    flat overnight, every night. Trading once a day instead of
    re-ranking every hour is deliberate: at 10 bps fee plus 5 bps
    slippage per side, hourly churn pays the house, not the bot.
  * Signal: 3-hour log momentum into the session open, normalised by
    the symbol's own recent hourly volatility (stdev of the last 12
    hourly log returns, fewer early in a window). A symbol qualifies
    when its 3h move is at least +0.30% and its last hour has not
    already rolled over (1h return above -0.25%). The four strongest
    qualifiers by sigma-normalised momentum form the basket.
  * Sizing: volatility-scaled. Target weight is 0.16% of equity divided
    by hourly volatility, capped at 20% per symbol, so a quiet asset
    (WETH-like, ~0.55%/h) gets roughly double the weight of a jumpy
    memecoin (~1.1%/h) for the same hourly risk.
  * Exits inside the session: the 16:00 session close, a hard
    per-position stop at -1.2% versus cost, or the daily kill-switch.
    No intra-session re-ranking: a basket chosen at the open is given
    the session to work.
  * Daily kill-switch: if equity falls 1.5% below where the UTC day
    started, everything is flattened and no new entry is taken that
    day. One bad session cannot compound into a bad week.
  * max_slippage_bps is 120: a fill more than 1.2% away from the close
    that produced the signal is a different trade than the one intended,
    so the harness is told to refuse it.

The wire protocol is spoken directly: one JSON object per line on stdin
(hello, then batch..., then done), one reply line per batch on stdout
echoing its seq. No clock, no environment, no randomness: the same bars
always produce the same orders, byte for byte.
"""

import json
import math
import sys

# --- strategy parameters -------------------------------------------------
ENTRY_HOUR = 12              # basket decided on the 12:00 UTC close
RETRY_HOUR = 13              # one second look if nothing qualified at 12
EXIT_HOUR = 16               # basket sold on the 16:00 UTC close
MOMENTUM_BARS = 3            # lookback for the momentum signal, in bars
VOL_BARS = 12                # lookback for hourly volatility, in returns
MIN_VOL_RETURNS = 6          # fewest returns a volatility estimate may use
MIN_MOMENTUM = 0.0030        # 3h log return must clear +0.30%
ROLLOVER_FLOOR = -0.0025     # last hour may not be worse than -0.25%
MAX_HELD = 4                 # strongest qualifiers in the basket
RISK_BUDGET = 0.0016         # weight = RISK_BUDGET / hourly volatility
MAX_WEIGHT = 0.20            # per-symbol weight cap (harness allows 0.25)
STOP_LOSS = -0.012           # per-position stop versus cost, fees included
DAY_KILL = -0.015            # flatten + stop for the day at -1.5% equity
SLIPPAGE_CAP_BPS = 120       # refuse fills >1.2% from the signal close
MIN_ORDER_USD = 25.0         # never bother the harness with dust orders


def log_returns(closes):
    """Hourly log returns of a close series, oldest first."""
    out = []
    for i in range(1, len(closes)):
        if closes[i] > 0 and closes[i - 1] > 0:
            out.append(math.log(closes[i] / closes[i - 1]))
    return out


def stdev(values):
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    return math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))


class SessionMomentum:
    """Stateful strategy: feed it one batch at a time, get orders back.

    ``decide`` is pure with respect to the outside world: everything it
    needs (closes seen so far, positions, cash, equity) is passed in or
    kept in this object, so a local backtest can drive the exact same
    code the grader runs.
    """

    def __init__(self, symbols):
        self.symbols = list(symbols)
        self.closes = {s: [] for s in self.symbols}
        self.day = None            # UTC day number of the current bar
        self.day_start_equity = None
        self.killed_day = None     # day the kill-switch fired, if any
        self.entered_day = None    # day the session basket was bought
        self.counter = 0

    def _client_id(self):
        self.counter += 1
        return "s%d" % self.counter

    def _signal(self, symbol):
        """(score, momentum, last_hour, volatility) for one symbol, or None.

        Early in a window there may be fewer than VOL_BARS returns yet
        (a window opening at 00:00 UTC has eleven by the 12:00 entry);
        the estimate then uses what exists, down to MIN_VOL_RETURNS.
        """
        closes = self.closes[symbol]
        if len(closes) < MOMENTUM_BARS + 1:
            return None
        returns = log_returns(closes[-(VOL_BARS + 1):])
        if len(returns) < MIN_VOL_RETURNS:
            return None
        momentum = math.log(closes[-1] / closes[-1 - MOMENTUM_BARS])
        last_hour = math.log(closes[-1] / closes[-2])
        vol = stdev(returns)
        if vol <= 0:
            return None
        score = momentum / (vol * math.sqrt(MOMENTUM_BARS))
        return score, momentum, last_hour, vol

    def decide(self, t_ms, positions, cash, equity, values):
        """Orders for the bar closing at ``t_ms``.

        positions: {symbol: qty} held now; cash/equity in quote units;
        values: {symbol: (position value, cost)} in quote units.
        Returns a list of order dicts ready for the wire.
        """
        hour = (t_ms // 3_600_000) % 24
        day = t_ms // 86_400_000
        if day != self.day:
            self.day = day
            self.day_start_equity = equity
        orders = []

        def sell(symbol):
            orders.append({
                "side": "sell",
                "client_id": self._client_id(),
                "symbol": symbol,
                "qty": str(int(positions[symbol])),
                "max_slippage_bps": SLIPPAGE_CAP_BPS,
            })

        # Daily kill-switch first: a bad day ends here, whatever the
        # signal says, and stays ended until the next UTC day.
        if (self.day_start_equity and equity > 0
                and equity <= self.day_start_equity * (1.0 + DAY_KILL)):
            self.killed_day = day
        if self.killed_day == day:
            for symbol in sorted(positions):
                sell(symbol)
            return orders

        # Session close and everything outside the session: flat.
        if hour >= EXIT_HOUR or hour < ENTRY_HOUR:
            for symbol in sorted(positions):
                sell(symbol)
            return orders

        # Inside the session the only exit is the hard stop; the basket
        # is otherwise given the session to work, un-re-ranked.
        for symbol in sorted(positions):
            value, cost = values.get(symbol, (0, 0))
            if cost > 0 and value <= cost * (1.0 + STOP_LOSS):
                sell(symbol)
        if orders or positions:
            return orders

        # Entry: the 12:00 basket, or one 13:00 second look when the
        # 12:00 scan found nothing worth paying fees for.
        if hour not in (ENTRY_HOUR, RETRY_HOUR):
            return orders
        if self.entered_day == day and hour != RETRY_HOUR:
            return orders
        # Reaching the retry hour with no positions means the 12:00
        # basket never filled (or never qualified): scan once more.
        signals = {}
        for symbol in self.symbols:
            sig = self._signal(symbol)
            if sig is not None:
                signals[symbol] = sig
        qualifiers = [
            s for s, (score, mom, last, vol) in signals.items()
            if mom >= MIN_MOMENTUM and last >= ROLLOVER_FLOOR
        ]
        qualifiers.sort(key=lambda s: (-signals[s][0], s))
        basket = qualifiers[:MAX_HELD]
        if not basket:
            return orders
        self.entered_day = day
        spendable = cash
        for symbol in basket:
            vol = signals[symbol][3]
            weight = min(MAX_WEIGHT, RISK_BUDGET / vol)
            notional = int(equity * weight)
            notional = min(notional, int(spendable * 0.98))
            if notional < MIN_ORDER_USD * 1_000_000:
                continue
            spendable -= notional
            orders.append({
                "side": "buy",
                "client_id": self._client_id(),
                "symbol": symbol,
                "notional_quote_units": str(notional),
                "max_slippage_bps": SLIPPAGE_CAP_BPS,
            })
        return orders


def run(stdin=None, stdout=None):
    """Speak bars-replay/v1 until the harness says done."""
    src = stdin if stdin is not None else sys.stdin
    out = stdout if stdout is not None else sys.stdout
    strategy = None
    scales = {}
    quote_scale = 6
    warmup_bars = 0
    for line in src:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            symbols = [s["symbol"] for s in msg["symbols"]]
            scales = {s["symbol"]: (s["qty_scale"], s["price_scale"])
                      for s in msg["symbols"]}
            quote_scale = msg["capital"]["quote_scale"]
            warmup_bars = int(msg.get("warmup_bars", 0))
            strategy = SessionMomentum(symbols)
        elif kind == "batch":
            if strategy is None:
                raise SystemExit("batch before hello")
            latest = {}
            for bar in msg["bars"]:
                symbol = bar["symbol"]
                if symbol not in strategy.closes:
                    strategy.closes[symbol] = []
                    strategy.symbols.append(symbol)
                strategy.closes[symbol].append(int(bar["c"]))
                latest[symbol] = int(bar["c"])
            account = msg["account"]
            positions = {}
            values = {}
            for pos in account["positions"]:
                symbol = pos["symbol"]
                qty = int(pos["qty"])
                positions[symbol] = qty
                closes = strategy.closes.get(symbol) or [0]
                qty_scale, price_scale = scales.get(symbol, (0, 0))
                value = (qty * closes[-1] * 10 ** quote_scale
                         // 10 ** (qty_scale + price_scale))
                values[symbol] = (value, int(pos["cost_quote_units"]))
            warmup = int(msg.get("seq", 0)) < warmup_bars
            orders = [] if warmup else strategy.decide(
                int(msg["t"]), positions,
                int(account["cash_quote_units"]),
                int(account["equity_quote_units"]), values)
            out.write(json.dumps(
                {"type": "reply", "seq": msg["seq"], "orders": orders},
                separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return
        else:
            raise SystemExit("unknown message type: %r" % (kind,))


if __name__ == "__main__":
    run()
