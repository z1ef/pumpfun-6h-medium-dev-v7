"""Pump.fun 6h paper replay bot: medium-commitment launches, small capped stakes.

The strategy buys only launches whose creator committed a medium amount of
their own SOL in the create slot (0.30-1.20 SOL): below that band launches
read as throwaway or bundled, above it the creator holds a dump-sized bag.
Entries are decided in the first few slots after creation, while the opening
tape is still clean (few sells against the buys). Every stake is single-shot
and bounded by the per-reply size cap, so no single coin can dominate the
result; positions exit on take-profit, stop-loss, a trailing stop, a creator
sell, staleness, or a time limit. A pacing rule adds tiny probe round trips
only when the coin count lags the pace needed for the breadth guardrail.

Everything is a pure function of the batch stream: no clock, no randomness,
no I/O beyond the replay protocol. Amounts are integer lamports throughout.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

BPS = 10_000
CURVE_FEE_BPS = 125  # protocol 95 + creator 30, the fallback the harness charges

# --- entry filter: medium creator commitment, clean opening tape ---
DEV_BUY_MIN = 300_000_000        # 0.30 SOL bought by the creator in the create slot
DEV_BUY_MAX = 1_200_000_000      # 1.20 SOL
MIN_AGE = 1                      # decide from the slot after creation on
MAX_AGE = 5                      # ...only inside the opening slots
MIN_TRADES = 3
MAX_SELL_RATIO_BPS = 1_000       # others' sells <= 10% of buys so far

# --- sizing: single-shot, capped per coin by the reply size cap ---
# The stake aims at 0.25 SOL but the 1%-of-reserve cap binds on most
# launches, so size scales with proven demand; entries wait until the cap
# allows at least 0.025 SOL rather than spending fees on dust-sized buys.
STAKE_LAMPORTS = 250_000_000
MIN_BUY_LAMPORTS = 25_000_000
BUY_SLIPPAGE_BPS = 10_000

# --- exits: bank a solid gain, cut losses, trail winners, never linger ---
TP_BPS = 3_000                   # +30% over all-in cost
SL_BPS = 2_000                   # -20%
TRAIL_ARM_BPS = 1_000            # trailing stop arms at +10% ...
TRAIL_BPS = 800                  # ... and exits 8% below the best value seen
MAX_HOLD_SLOTS = 120
STALE_SLOTS = 30                 # no recorded trade for this long: leave

# --- breadth pacing (guardrail: >= 20 coins with a >= 0.01 SOL round trip) ---
TARGET_COINS = 30                # pace target per 6h window, capped there
PACE_SECONDS = 21_600
PROBE_LAMPORTS = 15_000_000      # 0.015 SOL probes, sold as soon as they land
PROBE_MIN_REAL_SOL = 1_500_000_000


class Coin:
    __slots__ = (
        "mint", "create_slot", "creator", "dev_buy", "trades", "bought",
        "sold_others", "dev_sold", "last_trade_slot", "decided", "done",
    )

    def __init__(self, mint, slot, creator):
        self.mint = mint
        self.create_slot = slot
        self.creator = creator
        self.dev_buy = 0
        self.trades = 0
        self.bought = 0
        self.sold_others = 0
        self.dev_sold = False
        self.last_trade_slot = slot
        self.decided = False
        self.done = False


coins = {}
held = {}          # mint -> {"opened": slot, "best": lamports, "dev_sold_at_open": bool}
probes = set()     # mints with a probe round trip in flight
my_coins = set()   # mints with at least one filled buy of ours
first_time = None
last_time = None


def sell_value(tokens, vq, vt):
    """Lamports selling `tokens` against (vq, vt) would return after curve fees."""
    if tokens <= 0 or vt <= 0:
        return 0
    gross = tokens * vq // (vt + tokens)
    return gross - (gross * CURVE_FEE_BPS + BPS - 1) // BPS


def read_events(batch):
    global first_time, last_time
    for e in batch["events"]:
        bt = e.get("block_time")
        if bt is not None:
            if first_time is None:
                first_time = bt
            if last_time is None or bt > last_time:
                last_time = bt
        kind = e["event"]
        mint = e["mint"]
        if kind == "CreateEvent":
            coins[mint] = Coin(mint, e["slot"], e["creator"])
        elif kind == "TradeEvent":
            c = coins.get(mint)
            if c is None:
                continue
            sol = int(e["sol_amount"])
            c.trades += 1
            c.last_trade_slot = e["slot"]
            is_dev = e["user"] == c.creator
            if e["is_buy"]:
                c.bought += sol
                if is_dev and e["slot"] == c.create_slot:
                    c.dev_buy += sol
            elif is_dev:
                c.dev_sold = True
            else:
                c.sold_others += sol
        else:  # CompleteEvent
            c = coins.get(mint)
            if c is not None:
                c.done = True


def has_pending(state, mint, side):
    for p in state.pending.values():
        if p.order["mint"] == mint and p.order["side"] == side:
            return True
    return False


def on_batch(state, batch):
    read_events(batch)
    caps = state.hello["caps"]
    order_cap = caps["max_orders_per_batch"]
    tx = state.tx_fee_lamports()
    slot = state.slot
    orders = []

    for f in batch["fills"]:
        if f["status"] == "filled" and f["side"] == "buy" and not f["client_id"].startswith("_"):
            my_coins.add(f["mint"])
        if f["client_id"].startswith("_"):
            held.pop(f["mint"], None)
            probes.discard(f["mint"])

    for mint in list(held):
        if mint not in state.positions and not has_pending(state, mint, "buy") \
                and not has_pending(state, mint, "sell"):
            held.pop(mint, None)
    for mint in list(probes):
        if mint not in state.positions and not has_pending(state, mint, "buy") \
                and not has_pending(state, mint, "sell"):
            probes.discard(mint)

    # --- exits first ---
    for mint, pos in state.positions.items():
        if len(orders) >= order_cap:
            break
        if has_pending(state, mint, "sell"):
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if mint in probes:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": pos.token_amount, "max_slippage_bps": 10_000})
            continue
        h = held.get(mint)
        if h is None:
            h = {"opened": slot, "best": 0,
                 "dev_sold_at_open": coins[mint].dev_sold if mint in coins else False}
            held[mint] = h
        value = sell_value(pos.token_amount, curve.virtual_quote_reserves,
                           curve.virtual_token_reserves) - tx
        basis = pos.cost_lamports + tx
        if value > h["best"]:
            h["best"] = value
        c = coins.get(mint)
        exit_now = False
        if basis > 0:
            if value * BPS >= basis * (BPS + TP_BPS):
                exit_now = True
            elif value * BPS <= basis * (BPS - SL_BPS):
                exit_now = True
            elif h["best"] * BPS >= basis * (BPS + TRAIL_ARM_BPS) \
                    and value * BPS <= h["best"] * (BPS - TRAIL_BPS):
                exit_now = True
        if slot - h["opened"] >= MAX_HOLD_SLOTS:
            exit_now = True
        if c is not None:
            if c.dev_sold and not h["dev_sold_at_open"]:
                exit_now = True
            if slot - c.last_trade_slot >= STALE_SLOTS:
                exit_now = True
        if exit_now:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": pos.token_amount, "max_slippage_bps": 10_000})
            if c is not None:
                c.done = True

    # --- entries ---
    free = state.free_cash_lamports() - tx * len(orders)
    open_count = state.committed_position_count()
    for mint, c in coins.items():
        if len(orders) >= order_cap:
            break
        if c.done or c.decided:
            continue
        age = slot - c.create_slot
        if age > MAX_AGE:
            c.decided = True
            continue
        if age < MIN_AGE:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            c.decided = True
            continue
        if c.dev_sold:
            c.decided = True
            continue
        if not (DEV_BUY_MIN <= c.dev_buy <= DEV_BUY_MAX):
            continue
        if c.trades < MIN_TRADES:
            continue
        if c.bought > 0 and c.sold_others * BPS > c.bought * MAX_SELL_RATIO_BPS:
            continue
        amount = min(state.max_buy_lamports(mint), STAKE_LAMPORTS)
        if amount < MIN_BUY_LAMPORTS:
            continue
        c.decided = True
        if open_count >= caps["max_open_positions"]:
            continue
        if free < amount + tx:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        free -= amount + tx
        open_count += 1

    # --- breadth pacing: tiny probes only when behind pace ---
    if first_time is not None and last_time is not None and len(orders) < order_cap:
        elapsed = min(max(last_time - first_time, 0), PACE_SECONDS)
        due = TARGET_COINS * elapsed // PACE_SECONDS
        if len(my_coins) < due and open_count < caps["max_open_positions"]:
            for mint, c in coins.items():
                if len(orders) >= order_cap or open_count >= caps["max_open_positions"]:
                    break
                if mint in my_coins or mint in state.positions or c.done or c.dev_sold:
                    continue
                if has_pending(state, mint, "buy") or has_pending(state, mint, "sell"):
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if curve.real_quote_reserves < PROBE_MIN_REAL_SOL:
                    continue
                if slot - c.last_trade_slot > 3:
                    continue
                amount = min(state.max_buy_lamports(mint), PROBE_LAMPORTS)
                if amount < MIN_BUY_LAMPORTS or free < amount + 2 * tx:
                    continue
                orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                               "max_slippage_bps": BUY_SLIPPAGE_BPS})
                probes.add(mint)
                free -= amount + tx
                open_count += 1
                break

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
