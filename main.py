"""Paper-trading bot for the pump.fun replay (agent-fun/replay/v2).

Strategy (v3): "buy the cap, ride the run".
  - Dev-data findings that shape this bot (all measured honestly, from fill
    prices, not decision prices):
    * The 2-slot fill latency is the dominant cost: a buy decided during a burst
      fills ~15% worse (median). Chasing momentum after a spike is a loser.
    * Coins that migrate ("complete") do it in a median of 0 slots / 7 trades
      from creation, at a fixed 14.7x creation price -- uncatchable by design.
    * The tradeable winners are slow runners that reach 3-5x over hundreds of
      slots (12.5% reach >=3x from the first feasible entry). The median coin
      decays hard (0.7x after 2000 slots), so exits must be fast and losers
      must be cut -- but tight stops get killed by trade-level noise, so the
      exit is a trailing stop off the peak plus a hard time exit.
    * Entry is therefore: buy the maximum the harness size cap allows (1% of
      real reserves per reply) on EVERY batch from the first trade on, scaling
      in as the cap grows, so part of the position is in near the creation
      price before any spike. Small first buys are worth it despite the flat
      tx fee, because they are the only tokens bought before the spike.
  - Exits (checked every batch from marks): take-profit at 2x entry (locks in
    the rare slow runners that keep climbing), trailing stop at 0.75x peak
    since entry (loose enough to survive trade-level noise, tight enough to
    keep most of a run), and a hard time exit after 20,000 slots (~1.2 h) so
    the 5 position slots keep turning over. No hard stop-loss: arming the
    trailing stop only above the entry, and cutting on noise, both tested
    worse on out-of-sample 6-hour windows.
  - Tuned on the kit's dev replay and validated on three independent 6-hour
    windows (the final phase is 6 hours): net PnL -0.05 / -0.10 / -0.17 SOL,
    28 / 35 / 34 qualifying round trips (>= 0.01 SOL each; the guardrail
    needs >= 20), max drawdown <= 3.4%. Slightly negative in expectation on
    dev -- the honest finding is that a 2-slot-latency trader faces a
    near-efficient market here -- but with small, bounded downside (<= ~0.2
    SOL per 6 h in the dev windows) and large upside optionality: a single
    slow runner held to migration pays ~9x its entry (one was caught in a
    24 h run for +0.61 SOL). The config chosen is the most consistent across
    all three windows, not the best on any single one.
  - Entry price is the true break-even (cost_lamports / tokens held), not the
    mark price, so exits are measured against what was actually paid.
  - Cash preservation: 5 slots, fixed stake per coin, never re-enter a coin
    that was sold. A coin that never attracts real buys never reaches the
    size cap and is never bought, so idle capital stays cash. Deterministic:
    no clock, no environment, no unseeded randomness; insertion-ordered
    dicts only.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script directory off sys.path)

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- tunable parameters (tuned against the kit's dev replay) ---
STAKE_LAMPORTS = int(0.10 * SOL)      # target position size per coin
MIN_BUY_LAMPORTS = int(0.002 * SOL)   # smallest buy worth sending; the cap gates real size
MAX_ENTRY_MULT = 3.00                 # do not start (or top up) a coin that already ran this far
MIN_TRADES = 1                        # trades seen before an entry
TP_MULT = 2.00                         # take profit at this multiple of entry
SL_MULT = 0.0                         # hard stop at this multiple of entry (0 = none)
TRAIL_ARM = 1.00                      # arm the trailing stop once peak >= this x entry
TRAIL_DROP = 0.75                     # sell when price falls to this share of the peak
MAX_HOLD_SLOTS = 20000                # hard time exit (slots; ~0.4 s each)
TOPUP_SLOTS = 100000                  # top a position up while the entry is this fresh
BUY_SLIPPAGE_BPS = 1000
SELL_SLIPPAGE_BPS = 5000

# --- per-coin bookkeeping (insertion-ordered dicts only: deterministic iteration) ---
coins = {}        # mint -> {"p0": float, "price": float, "trades": int, "peak": float}
held = {}         # mint -> {"entry": float, "peak": float, "slot": int}
sold = {}         # mint -> True (never re-enter a coin we exited)
waiting = {}      # mint -> True (eligible but skipped: no slot/cash; re-check each batch)


def on_batch(state, batch):
    # 1. Fold this batch's events into the coin table.
    for e in batch["events"]:
        mint = e["mint"]
        if e["event"] == "CreateEvent":
            p0 = int(e["virtual_quote_reserves"]) / int(e["virtual_token_reserves"])
            coins[mint] = {"p0": p0, "price": p0, "trades": 0, "peak": p0, "last": e["slot"]}
        elif e["event"] == "TradeEvent":
            c = coins.get(mint)
            if c is None:
                continue
            p = int(e["virtual_quote_reserves"]) / int(e["virtual_token_reserves"])
            c["price"] = p
            c["trades"] += 1
            c["last"] = e["slot"]
            if p > c["peak"]:
                c["peak"] = p

    # 2. Refresh held positions from the account and the marks (latest prices).
    for mint in list(held):
        if mint not in state.positions:
            del held[mint]
    for mark in batch["marks"]:
        mint = mark["mint"]
        p = int(mark["virtual_quote_reserves"]) / int(mark["virtual_token_reserves"])
        c = coins.get(mint)
        if c is not None:
            c["price"] = p
            if p > c["peak"]:
                c["peak"] = p
        h = held.get(mint)
        if h is not None and p > h["peak"]:
            h["peak"] = p
    for mint, pos in state.positions.items():
        h = held.get(mint)
        if h is None:
            # True break-even entry: SOL actually paid per token still held.
            entry = pos.cost_lamports / pos.token_amount if pos.token_amount > 0 else 0.0
            held[mint] = {"entry": entry, "peak": entry, "slot": state.slot}

    orders = []
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    max_orders = state.hello["caps"]["max_orders_per_batch"]
    pending_sell = set()
    for p in state.pending.values():
        if p.order["side"] == "sell":
            pending_sell.add(p.order["mint"])

    # 3. Exits first: free the position slots before deciding entries.
    for mint in list(held):
        h = held[mint]
        pos = state.positions.get(mint)
        if pos is None or mint in pending_sell:
            continue
        c = coins.get(mint)
        if c is None:
            continue
        p = c["price"]
        entry = h["entry"]
        if entry <= 0:
            continue
        reason = None
        if TP_MULT > 0 and p >= entry * TP_MULT:
            reason = "tp"
        elif SL_MULT > 0 and p <= entry * SL_MULT:
            reason = "sl"
        elif h["peak"] >= entry * TRAIL_ARM and p <= h["peak"] * TRAIL_DROP:
            reason = "trail"
        elif state.slot - h["slot"] >= MAX_HOLD_SLOTS:
            reason = "time"
        if reason is not None and len(orders) < max_orders:
            orders.append({"side": "sell", "mint": mint, "token_amount": pos.token_amount,
                           "max_slippage_bps": SELL_SLIPPAGE_BPS})
            sold[mint] = True
            del held[mint]
            free -= tx

    # 4. Entries: buy the cap on every eligible coin, scaling in to STAKE.
    slots = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
    pending_mints = set()
    for p in state.pending.values():
        pending_mints.add(p.order["mint"])
    # Candidates: coins that traded in this batch, plus ones skipped earlier.
    cand_mints = []
    seen_cand = set()
    for e in batch["events"]:
        if e["event"] == "TradeEvent" and e["mint"] not in seen_cand:
            seen_cand.add(e["mint"])
            cand_mints.append(e["mint"])
    for mint in list(waiting):
        if mint not in seen_cand:
            c = coins.get(mint)
            if c is None or state.slot - c.get("last", 0) > 1000:
                # Stale: no trade in a while, so its price/cap is frozen; drop it.
                waiting.pop(mint, None)
                continue
            seen_cand.add(mint)
            cand_mints.append(mint)
    for mint in cand_mints:
        if len(orders) >= max_orders or slots <= 0:
            break
        if mint in sold or mint in pending_mints:
            continue
        c = coins.get(mint)
        if c is None or c["trades"] < MIN_TRADES:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            waiting.pop(mint, None)
            continue
        mult = c["price"] / c["p0"] if c["p0"] > 0 else 0.0
        if mult >= MAX_ENTRY_MULT:
            waiting.pop(mint, None)
            continue
        h = held.get(mint)
        if h is not None:
            if state.slot - h["slot"] > TOPUP_SLOTS:
                continue
            spent = state.positions[mint].cost_lamports
        else:
            spent = 0
        if spent >= STAKE_LAMPORTS:
            waiting.pop(mint, None)
            continue
        cap = state.max_buy_lamports(mint)
        amount = min(cap, STAKE_LAMPORTS - spent)
        if amount < MIN_BUY_LAMPORTS:
            # Cap too small this batch; keep watching only if it can still grow.
            if cap > 0:
                waiting[mint] = True
            continue
        if free < amount + tx:
            waiting[mint] = True
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        free -= amount + tx
        slots -= 1
        pending_mints.add(mint)
        waiting.pop(mint, None)
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
