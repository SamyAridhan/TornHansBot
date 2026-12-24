"""Japan Xanax runs: when to leave, what to pack, and pings while you wait.

How Xanax stock behaves (3 weeks of community data, Nov-Dec 2026):
  * it sells out 1-5 min after a restock (Japan is busy),
  * it restocks ~2h after selling out (109-131 min, p5-p95) — tight,
  * so a cycle is ~2h05; the Japan flight (2h29 by airstrip) is longer.

You can't land exactly on a restock that far ahead, but you can WAIT abroad
(parked in hospital with a wrong-type blood bag, so your cash is safe). So we
aim to land ~30 min before the predicted restock, planning with your LONGEST
recent Japan flight (airstrip flights vary 2h25-2h34). Two restocks ahead the
prediction is only good to about -20/+30 min (182 real cycles, Dec 2026), so:
~4% miss, median wait ~35 min, 91% inside the ~1h hospital stay. Landing 25
min early missed ~7%; a miss costs a whole ~2h cycle.

Big restocks now sell out in about a minute, so around every predicted
restock (and whenever you're flying to / waiting in Japan) we poll both feeds
every 15s — a missed restock leaves the next prediction anchored to an old
sell-out.

Pings (all skipped while you're asleep):
  home     heads-up 15 min before the leave time (pack list, cash, margin),
           then "leave now";
  flying   ~4 min before landing: in stock -> skip the bags and buy fast;
           empty -> use the bags now, next restock window HH:MM–HH:MM;
  abroad   "window open" when the restock window starts, "🔥 peak minutes"
           when the middle half of past restocks starts landing, "running
           late" if it passes, "back in stock" when it lands, "missed" with
           stay-or-go advice when it sells out, and "hospital ends soon" so
           you can use the 2nd wrong-type bag before you're exposed.

Learning: Hans keeps score of its own predictions. At every sell-out it
writes down where it expects the next two restocks; when they land it logs
the miss. Windows, the "peak minutes" and how early to land all come from
the last ~120 of those misses (seeded with 71/61 from Dec 13-24), so they
re-tune themselves if Torn changes the timer. An 11-day study found nothing
else that predicts better: time of day, restock size, sell-out speed and
the previous delay all scored the same as "2h after it sells out" — the
game adds ~±10 min of randomness that can't be learned.

Every ping carries buying advice from how fast recent restocks sold out
(they went from 2-11 min on Dec 13 to ~15 s on Dec 15: with "max" a partial
shelf fails the whole order, so type 5 when it's nearly gone). /stock adds a
crowd meter by time of day and compares the other Xanax shops.
"""

from __future__ import annotations

import math
from typing import Optional

from .. import config as C
from ..core import stats, travel
from ..core.fmt import clock, fmt_duration_compact as dur

CODE = "jap"
NEEDLE = "xanax"
ITEM_ID = "206"
SLOTS = 18                      # your carry capacity (the 2 blood bags are used up before you buy)
DEFAULT_FLIGHT = 154 * 60       # Japan by airstrip, slowest seen (2h34)
DEFAULT_DELAY = 120 * 60        # sold out -> restock
MIN_DELAY, MAX_DELAY = 90 * 60, 170 * 60
BLIP = 30 * 60                  # "restocked" sooner than this after a sell-out = feed noise
SELL_OUT = 4 * 60               # restock -> sold out again
LAND_EARLY = 30 * 60            # default; land_early() learns it from Hans's own misses
HEADS_UP = 15 * 60
PRELAND = 4 * 60                # pre-landing advice this long before touchdown
DUE_LEAD = 15 * 60              # abroad: "window open" when the restock window starts
GRACE = 3 * 60                  # still send "leave now" if we're this late
SAME_CYCLE = 45 * 60            # two targets closer than this are the same restock
MAX_CYCLES = 3                  # don't project further than this many restocks
PRICE_TTL = 30 * 60
FAST_POLL = 15                  # in/near Japan: restocks can sell out in ~1 min
HOT_POLL = 5                    # waiting in Japan inside the window: every 5s
FAST_BEFORE, FAST_AFTER = 25 * 60, 35 * 60   # ...around each predicted restock
MIN_RESTOCK_QTY = 10            # "restocked 1" = someone selling one back, not a restock
FLIGHTS_FOR_PLAN = 5            # plan with the slowest of your last N Japan flights
HOSPITAL = 60 * 60              # a wrong-type blood bag hospitalises you ~1h
HOSP_WARN = 2 * 60              # "hospital ends in ~2 min" lead
HISTORY = 300                   # restocks kept for the crowd meter
ERR_KEEP = 120                  # own prediction misses kept for the windows
# Hans's own prediction misses (seconds, actual - predicted), replayed on Dec 13-24:
# one restock ahead (from a sell-out) and two ahead (what the leave time uses).
SEED_ERR1 = [457, 62, -428, 272, -202, 358, -561, -776, 95, 128, 394, 3, 268, 350, -6, -666, 207, -193, 251, -595, 422, -558, -171, -553, -350, 113, -107, -707, 562, -481, 934, 725, 280, -308, -80, -611, -276, -259, -172, -523, -36, -464, 381, -72, -77, 656, -633, -409, -123, -53, 75, -677, -16, 115, 30, 922, 377, 70, 183, -341, 9, 564, -550, 475, 13, 626, -55, 98, 629, -25, 543]
SEED_ERR2 = [572, -283, -144, 237, -184, -1259, -791, 472, 959, 424, 126, 288, -428, 32, 266, 673, -475, -380, -895, -607, -1028, 856, -168, -36, -70, -1, 1258, 349, -1122, 19, 454, 478, 2251, 2107, -1494, -211, -1238, -1425, -1252, -222, 257, 669, 1154, -400, -1362, -1600, -1527, -720, 26, 84, 1111, 267, -440, 30, -175, 266, 270, 637, 281, 1257, 1772]
SMALL_BUY = 5                   # what to type when the shelf is nearly empty
STD_JAPAN_MIN = 225             # standard-ticket flight, to scale the others
OTHER_SHOPS = (("can", "🇨🇦 Canada", 41), ("uni", "🇬🇧 UK", 159),
               ("sou", "🇿🇦 South Africa", 297))   # code, label, standard minutes
# Restocks Hans saw Dec 13-15 2026 before it kept history: [epoch, qty, seconds it lasted]
SEED_HISTORY = [[1797110090, 339, 121], [1797117557, 1201, 365], [1797124964, 1614, 549],
                [1797133167, 1111, 302], [1797140281, 933, 607], [1797148068, 685, 670],
                [1797172386, 2500, 61], [1797194695, 912, 243], [1797208932, 1708, 183],
                [1797223663, 376, 243], [1797230607, 1028, 303], [1797237549, 1782, 47],
                [1797274628, 2500, 16], [1797281297, 1130, 15], [1797289033, 1720, 14],
                [1797296052, 1782, 197], [1797303799, 158, 18], [1797311350, 1688, 32]]


def enabled(ctx) -> bool:
    return bool((ctx.settings.get("xanax") or {}).get("on"))


# --------------------------------------------------------------------------
# Tracking + prediction (pure)
# --------------------------------------------------------------------------
def observe(st: dict, qty: int, now: float) -> Optional[str]:
    """Feed one live reading. Returns "sold_out" / "restocked" when one happened."""
    prev, prev_at = st.get("qty"), st.get("at")
    ev = None
    if prev is not None and prev_at is not None:
        mid = now - min(now - prev_at, 60) / 2
        if qty == 0 and prev > 0:
            st["zero_at"] = mid
            cur = st.pop("cur", None)
            if cur and 0 < mid - cur["at"] < 40 * 60:
                st["history"] = (st.get("history") or [])[-(HISTORY - 1):] + [
                    [int(cur["at"]), int(cur["qty"]), int(mid - cur["at"])]]
            record_prediction(st, mid)
            ev = "sold_out"
        elif qty >= MIN_RESTOCK_QTY and prev == 0:
            z = st.get("zero_at")
            if z and mid - z < BLIP:
                st["zero_at"] = None             # brief zero in the feed, not a sell-out
            else:
                if z and MIN_DELAY <= mid - z <= MAX_DELAY:
                    st["delays"] = (st.get("delays", []) + [int(mid - z)])[-60:]
                st["zero_at"] = None
                st["restock_at"] = mid
                st["cur"] = {"at": mid, "qty": qty}
                score_restock(st, mid)
                ev = "restocked"
    if 0 < qty < MIN_RESTOCK_QTY and (prev or 0) == 0:
        qty = 0                                  # stay "empty"
    st["qty"], st["at"] = qty, now
    return ev


def sync_model(st: dict, model: dict, qty: int) -> None:
    """Adopt the community model's last restock / sell-out when it saw one we
    didn't — a 1-minute restock can fall between our polls. Also seeds a fresh
    state so the first leave time doesn't wait for a full cycle."""
    e = (((model or {}).get("items") or {}).get(CODE) or {}).get(ITEM_ID) or {}
    last, sold = float(e.get("last") or 0), float(e.get("soldOut") or 0)
    z, r = float(st.get("zero_at") or 0), float(st.get("restock_at") or 0)
    if last and last > max(r, z) + 60:                 # a restock we never saw
        st["restock_at"] = last
        if qty > 0:
            st["zero_at"] = None
        else:
            st["zero_at"] = sold if sold >= last else last + SELL_OUT
        return
    if qty == 0 and sold and sold >= last and sold > max(z, r) + 60:
        st["zero_at"] = sold                           # a sell-out we never saw


def delay(st: dict) -> int:
    """Median sell-out -> restock delay over the last 50 (beat the last 12 in
    the Dec 13-24 test: 10.9 vs 11.5 min mean miss two restocks ahead)."""
    d = sorted((st.get("delays") or [])[-50:])
    return d[len(d) // 2] if len(d) >= 3 else DEFAULT_DELAY


# --------------------------------------------------------------------------
# Self-calibration: Hans scores its own predictions
# --------------------------------------------------------------------------
_cal = {"e1": list(SEED_ERR1), "e2": list(SEED_ERR2)}


def calibrate(st: dict) -> None:
    """Point the windows at this state's own misses (topped up with the seed
    until there are ERR_KEEP of them)."""
    for k, seed in (("e1", SEED_ERR1), ("e2", SEED_ERR2)):
        own = list(st.get("err" + k[1]) or [])
        _cal[k] = (seed + own)[-ERR_KEEP:]


def _q(v: list, p: float) -> float:
    v = sorted(v)
    return v[min(len(v) - 1, max(0, int(p * len(v))))] if v else 0


def record_prediction(st: dict, made: float) -> None:
    """At a sell-out: note where we expect the next two restocks."""
    nxt = restocks(st, 0, made)
    if len(nxt) >= 2:
        pend = [p for p in (st.get("pending") or []) if made - p[0] < 7 * 3600]
        st["pending"] = (pend + [[int(made), nxt[0], nxt[1], 0]])[-3:]


def score_restock(st: dict, at: float) -> None:
    """At a restock: log how far off the pending predictions were."""
    keep = []
    for made, p1, p2, seen in st.get("pending") or []:
        seen += 1
        if seen == 1 and abs(at - p1) < 45 * 60:
            st["err1"] = (st.get("err1") or [])[-(ERR_KEEP - 1):] + [int(at - p1)]
        if seen == 2:
            if abs(at - p2) < 60 * 60:
                st["err2"] = (st.get("err2") or [])[-(ERR_KEEP - 1):] + [int(at - p2)]
            continue
        keep.append([made, p1, p2, seen])
    st["pending"] = keep


def land_early() -> int:
    """How early to land: past the 5th-percentile early miss two restocks out,
    plus 6 min for your flight and reaction, kept within 25-40 min."""
    return int(min(40 * 60, max(25 * 60, -_q(_cal["e2"], 0.05) + 6 * 60)))


def peak_band(st: dict, r: int) -> tuple:
    """(start, end) where the middle half of Hans's own one-restock-ahead
    misses landed, around the prediction `r` — where to really focus."""
    v = _cal["e1"]
    lo, hi = min(_q(v, 0.25), -3 * 60), max(_q(v, 0.75), 3 * 60)
    return int(r + lo), int(r + hi)


# --------------------------------------------------------------------------
# Crowd meter (pure)
# --------------------------------------------------------------------------
def history(st: dict, seed: bool = True) -> list:
    own = list(st.get("history") or [])
    if not seed:
        return own
    first = own[0][0] if own else float("inf")
    return [h for h in SEED_HISTORY if h[0] < first] + own


def secs(n: float) -> str:
    n = int(n)
    return f"{n}s" if n < 90 else f"{round(n / 60)} min"


def recent_lasted(st: dict, n: int = 5) -> Optional[int]:
    last = [h[2] for h in history(st)[-n:]]
    return sorted(last)[len(last) // 2] if last else None


def buy_tip(st: dict, qty: Optional[int] = None) -> str:
    """How to buy, from how fast recent restocks went. 'max' fails outright if
    fewer than your max are left by the time the order lands."""
    if qty is not None and 0 < qty < 100:
        return (f"Only {qty} left — type <b>{SMALL_BUY}</b>, not max "
                f"(max fails if there aren't {SLOTS} left).")
    m = recent_lasted(st)
    if m is None or m < 90:
        speed = f"Recent restocks lasted ~{secs(m)}" if m is not None else "Restocks can go in seconds"
        return (f"{speed}: pre-type <b>{SMALL_BUY}</b>; press max only if 100+ are left.")
    if m < 600:
        return (f"Recent restocks lasted ~{secs(m)}: press max right away; if under 100 "
                f"are left, type {SMALL_BUY}.")
    return f"Recent restocks lasted ~{secs(m)}: no rush, buy max."


BLOCKS = ((0, "00–04"), (4, "04–08"), (8, "08–12"), (12, "12–16"), (16, "16–20"),
          (20, "20–24"))


def crowd_by_block(st: dict, tz: int, days: int = 7, now: Optional[float] = None,
                   seed: bool = True) -> list:
    """[(label, median seconds it lasted, n)] per 4-hour block of your day."""
    hist = history(st, seed)
    if now is not None:
        hist = [h for h in hist if now - h[0] < days * 86400]
    out = []
    for start, label in BLOCKS:
        vals = sorted(h[2] for h in hist if ((h[0] + tz * 3600) // 3600) % 24 // 4 * 4 == start)
        if vals:
            out.append((label, vals[len(vals) // 2], len(vals)))
    return out


def crowd_line(st: dict, tz: int, at: float) -> Optional[str]:
    block = ((int(at) + tz * 3600) // 3600) % 24 // 4 * 4
    vals = sorted(h[2] for h in history(st)
                  if ((h[0] + tz * 3600) // 3600) % 24 // 4 * 4 == block)
    if len(vals) < 2:
        return None
    return f"Restocks around this time have lasted ~{secs(vals[len(vals) // 2])} ({len(vals)} seen)."


def restocks(st: dict, qty: int, now: float) -> list:
    """Predicted upcoming restocks, soonest first ([] if we can't tell)."""
    d = delay(st)
    if qty == 0 and st.get("zero_at"):
        first = st["zero_at"] + d
    elif qty > 0 and st.get("restock_at") and now - st["restock_at"] < 60 * 60:
        first = st["restock_at"] + SELL_OUT + d       # gone in minutes, then ~2h
    else:
        return []
    while first < now - 20 * 60:                     # missed sightings: roll forward
        first += SELL_OUT + d
    return [int(first + k * (SELL_OUT + d)) for k in range(MAX_CYCLES)]


def leave_plan(st: dict, qty: int, now: float, flight: int) -> Optional[dict]:
    """Next catchable restock and when to take off for it."""
    for i, r in enumerate(restocks(st, qty, now)):
        leave = r - land_early() - flight
        if leave >= now - GRACE:
            return {"restock": r, "leave": int(leave), "land": int(leave + flight),
                    "cycles": i + 1, "sold_at": st.get("zero_at")}
    return None


def spread(cycles: int) -> tuple:
    """(early, late) seconds around a predicted restock: the 5th-95th
    percentile of Hans's own misses (one restock ahead ~±11 min, two ahead
    ~-24/+22 on Dec 13-24), kept within sane bounds."""
    v = _cal["e1"] if cycles <= 1 else _cal["e2"]
    lo = min(30 * 60, max(8 * 60, -_q(v, 0.05)))
    hi = min(35 * 60, max(8 * 60, _q(v, 0.95)))
    return int(lo), int(hi)


def window(r: int, cycles: int, tz: int, now: Optional[float] = None) -> str:
    """'12:03–12:33 (likely ~12:18)' — a range, because it is one."""
    lo, hi = spread(cycles)
    txt = f"{clock(r - lo, tz)}–{clock(r + hi, tz)} (likely ~{clock(r, tz)})"
    if now is not None and now > r + hi:
        txt += " — running late, any minute now"
    return txt


def cash_needed(cost: int) -> int:
    """SLOTS x price, plus 0.5% slack, rounded up to the next $100K."""
    return int(math.ceil(SLOTS * cost * 1.005 / 100_000) * 100_000)


# --------------------------------------------------------------------------
# Live data
# --------------------------------------------------------------------------
def _item(ctx, fresh: bool = False, max_age: float = FAST_POLL) -> Optional[dict]:
    if fresh:                                    # both feeds, newest wins
        return travel.find_item({CODE: ctx.feeds.country_fresh(CODE, max_age)}, CODE, NEEDLE)
    return travel.find_item(ctx.feeds.stock() or {}, CODE, NEEDLE)


def _flight(ctx) -> int:
    """Plan with the SLOWEST of your recent Japan flights: landing a few
    minutes early costs a few minutes; landing late can miss the restock."""
    trips = travel._trips(ctx.store["travel"].get("flights") or {}, CODE)
    if not trips:
        return DEFAULT_FLIGHT
    method = trips[-1][1]
    recent = [t[0] for t in trips if t[1] == method][-FLIGHTS_FOR_PLAN:]
    return int(max(recent)) if recent else DEFAULT_FLIGHT


def _market_low(ctx) -> Optional[int]:
    p = ctx.store["xanax"].setdefault("price", {})
    if p.get("low") and ctx.now() - p.get("at", 0) < PRICE_TTL:
        return p["low"]
    try:
        low = stats.parse_market(ctx.torn.market(ITEM_ID))
    except Exception as e:  # noqa: BLE001 — optional extra, never block the ping
        ctx.log(f"xanax: market read failed ({e})")
        return p.get("low")
    if low:
        p.update(low=int(low), at=ctx.now())
    return low


def _flight_to(ctx, code: str, std_min: int) -> int:
    """Your flight to another country: learned if you've flown it, else the
    standard time scaled by how your Japan flights compare to standard."""
    fl = travel.flight_estimate(ctx.store["travel"].get("flights") or {}, code)
    if fl:
        return int(fl["sec"])
    return int(std_min * 60 * _flight(ctx) / (STD_JAPAN_MIN * 60))


def shops(ctx) -> list:
    """Every Xanax shop: stock now, how long its last restock lasted, profit
    per run at your capacity, round trip. Japan first."""
    stock, model = ctx.feeds.stock() or {}, ctx.feeds.model() or {}
    low = _market_low(ctx)
    st = ctx.store["xanax"]
    out = []
    for code, label, std in ((CODE, "🇯🇵 Japan", STD_JAPAN_MIN),) + OTHER_SHOPS:
        it = travel.find_item(stock, code, NEEDLE)
        if not it:
            continue
        cost = int(it.get("cost") or 0)
        e = (((model.get("items") or {}).get(code) or {}).get(ITEM_ID)) or {}
        lasted = None
        if code == CODE:
            lasted = recent_lasted(st)
        elif e.get("last") and e.get("soldOut") and e["soldOut"] > e["last"]:
            lasted = int(e["soldOut"] - e["last"])
        flight = _flight(ctx) if code == CODE else _flight_to(ctx, code, std)
        out.append({"code": code, "label": label, "qty": int(it.get("qty") or 0),
                    "cost": cost, "lasted": lasted, "flight": flight,
                    "profit": (low - cost) * SLOTS if (low and cost) else None})
    return out


def best_alt(rows: list) -> Optional[dict]:
    """The best non-Japan shop worth flying to: profitable, and either in
    stock or its restocks last 10+ minutes (so you can actually buy)."""
    ok = [r for r in rows if r["code"] != CODE and (r["profit"] or 0) > 0
          and (r["qty"] >= SLOTS or (r["lasted"] or 0) >= 600)]
    return max(ok, key=lambda r: r["profit"] / max(r["flight"], 1)) if ok else None


def alt_line(rows: list) -> Optional[str]:
    b = best_alt(rows)
    if not b:
        return None
    have = f"{b['qty']:,} in stock" if b["qty"] else f"restocks last ~{secs(b['lasted'])}"
    return (f"Alternative: {b['label']} — {have}, ~${b['profit']:,} per run, "
            f"{dur(b['flight'])} each way.")


def _cash_on_hand(ctx) -> Optional[int]:
    try:
        raw = ctx.torn.user("money") or {}
        return int(float(raw.get("money_onhand") or 0))
    except Exception as e:  # noqa: BLE001
        ctx.log(f"xanax: money read failed ({e})")
        return None


def _snapshot_travel(ctx) -> tuple:
    """(country code, seconds until landing) — counted from the arrival time,
    not the snapshot's time_left, which is as old as the last bars poll."""
    tv = (ctx.snapshot or {}).get("travel") or {}
    dest, tl = tv.get("destination", ""), int(tv.get("time_left") or 0)
    if tl > 0:
        land = ctx.store["landing"]
        arr = land.get("arrival") if land.get("dest") == dest else None
        arr = arr or tv.get("arrival")
        if arr:
            tl = max(0, int(float(arr) - ctx.now()))
    return travel.code_for(dest), tl


# --------------------------------------------------------------------------
# Messages
# --------------------------------------------------------------------------
def headsup_text(pl: dict, now: float, tz: int, cost: int, cash: Optional[int],
                 low: Optional[int], st: Optional[dict] = None,
                 alt: Optional[str] = None) -> str:
    need = cash_needed(cost) if cost else None
    lines = [f"💊 <b>Japan Xanax run — leave at {clock(pl['leave'], tz)}</b> "
             f"(in {dur(int(pl['leave'] - now))})",
             f"Land ~{clock(pl['land'], tz)} · restock between "
             f"{window(pl['restock'], pl['cycles'], tz)} · wait it out in hospital.",
             "", "<b>Pack:</b>",
             "• 1 <b>Empty Blood Bag</b>",
             "• 2 <b>wrong-type</b> blood bags (the 2nd buys a 2nd safe hour)",
             "• revives <b>OFF</b>"]
    if need:
        cash_note = ""
        if cash is not None:
            cash_note = (f" — you have ${cash:,} on hand ✅" if cash >= need
                         else f" — you have ${cash:,} on hand, <b>withdraw the rest</b>")
        lines.append(f"• <b>${need:,}</b> cash ({SLOTS} × ${cost:,}){cash_note}")
    if low and cost:
        each = low - cost
        warn = " ⚠️ thin today" if each < 40_000 else ""
        lines.append(f"\n📈 Torn price ~${low:,} → ~<b>${each * SLOTS:,}</b> profit "
                     f"(${each:,}/pill){warn}")
    if st is not None:
        lines.append("\n🛒 " + buy_tip(st))
        cl = crowd_line(st, tz, pl["restock"])
        if cl:
            lines.append("👥 " + cl)
        m = recent_lasted(st)
        if alt and m is not None and m < 60:
            lines.append("🔁 Japan's crowded right now. " + alt)
    return "\n".join(lines)


def leave_text(pl: dict, now: float, tz: int, cost: int) -> str:
    late = int(now - pl["leave"])
    tag = f" <i>({late // 60} min late)</i>" if late >= 60 else ""
    cash = f" + ${cash_needed(cost):,}" if cost else ""
    return (f"🛫 <b>Leave for Japan now!</b>{tag}\n"
            f"Land ~{clock(pl['land'], tz)}, Xanax restock between "
            f"{window(pl['restock'], pl['cycles'], tz)}.\n"
            f"Empty Blood Bag + 2 wrong-type bags{cash} packed?")


def preland_text(qty: int, nxt: Optional[int], tl: int, now: float, tz: int,
                 st: Optional[dict] = None) -> str:
    mins = max(1, round(tl / 60))
    if qty > 0:
        return (f"✈️ <b>Landing in Japan in ~{mins} min — Xanax IN STOCK ({qty:,})</b>\n"
                f"Skip the bags: land and buy fast (your 3 bags use 3 slots, so "
                f"{SLOTS - 3}).\n🛒 {buy_tip(st or {}, qty)}")
    if nxt:
        wait = int(nxt - (now + tl))
        when = (f"Next restock between {window(nxt, 1, tz)} — "
                f"~{dur(max(wait, 0))} after you land, give or take 15 min.")
        if wait > HOSPITAL:
            when += " Hospital lasts ~1h, so you may be out before it — that's fine."
    else:
        when = "I can't tell the next restock yet."
    return (f"🩸 <b>Landing in Japan in ~{mins} min — Xanax is empty</b>\n{when}\n"
            f"Now: use the <b>Empty Blood Bag</b>, then <b>one</b> wrong-type bag → you "
            f"land in hospital, safe. Keep the 2nd for when hospital ends — I'll remind you. "
            f"I'll ping when the window opens.")


def due_text(r: int, tz: int, st: Optional[dict] = None) -> str:
    st = st or {}
    a, b = peak_band(st, r)
    return (f"⏰ <b>Xanax restock window open: {window(r, 1, tz)}</b>\n"
            f"🔥 Peak minutes: <b>{clock(a, tz)}–{clock(b, tz)}</b> (half of past restocks "
            f"landed in that stretch) — I'll ping again when it starts.\n"
            f"I'm checking every 5 seconds and will ping 🚨 the moment it lands. Keep the "
            f"Japan shop open, your own blood bag one tap away.\n🛒 {buy_tip(st)}")


def peak_text(a: int, b: int, tz: int, st: dict) -> str:
    return (f"🔥 <b>Peak minutes now: {clock(a, tz)}–{clock(b, tz)}</b>\n"
            f"Half of past restocks landed in this stretch. Refresh the Japan shop every "
            f"3–5 seconds.\n🛒 {buy_tip(st)}")


def hosp_text(until: int, nxt: Optional[int], tz: int) -> str:
    when = f" Next restock ~{clock(nxt, tz)}." if nxt else ""
    return (f"🩸 <b>Hospital ends ~{clock(until, tz)}</b> and you're holding the cash in "
            f"Japan.{when}\nUse your <b>2nd wrong-type bag</b> now to stay safe. No bag "
            f"left? Fly home rather than wait out in the open.")


def missed_text(restock_at: float, now: float, nxt: Optional[int], tz: int,
                landing: Optional[float], alt: Optional[str] = None) -> str:
    gone = max(1, int(now - restock_at)) if restock_at else None
    head = (f"❌ <b>Xanax restocked at {clock(restock_at, tz)} and sold out"
            + (f" in ~{secs(gone)}" if gone else "") + "</b>")
    if landing:
        head += f" — before you land ({clock(landing, tz)})."
    lines = [head]
    if nxt:
        lines.append(f"Next try: {window(nxt, 1, tz)}, in ~{dur(max(int(nxt - now), 0))}.")
    lines.append("<b>Stay</b> if you still have a wrong-type bag (use it when hospital "
                 "ends — I'll remind you). <b>Go home</b> if you don't.")
    if alt:
        lines.append("🔁 " + alt)
    return "\n".join(lines)


def late_text(r: int, tz: int) -> str:
    return (f"⌛ <b>Xanax still empty — running late</b> (window was {window(r, 1, tz)}).\n"
            f"That happens ~1 run in 20. Keep refreshing; I'll ping the moment it's back.")


def back_text(qty: int, st: Optional[dict] = None) -> str:
    how = (f"type <b>{SMALL_BUY}</b>" if qty < 100 else f"press <b>max</b> ({SLOTS})")
    return (f"🚨🟢 <b>XANAX IN STOCK NOW</b> — {qty:,} on the shelf\n"
            f"Own blood bag → {how} → fly home. If max fails, type {SMALL_BUY} and retry.")


# --------------------------------------------------------------------------
# Job
# --------------------------------------------------------------------------
def _ping(ctx, kind: str, text: str) -> None:
    """Send (or hold while asleep) — and log it either way, so a missing ping
    can be traced in the Actions log."""
    if ctx.asleep():
        ctx.log(f"xanax: {kind} ping held (asleep)")
        return
    ctx.log(f"xanax: {kind} ping sent")
    ctx.send(text)


def _note(ctx, st: dict, msg: str) -> None:
    """Log the job's view (mode, shelf, next restock) whenever it changes."""
    if st.get("note") != msg:
        st["note"] = msg
        ctx.log(f"xanax: {msg}")


def _alt(ctx) -> Optional[str]:
    try:
        return alt_line(shops(ctx))
    except Exception as e:  # noqa: BLE001 — an extra, never block a ping
        ctx.log(f"xanax: shop compare failed ({e})")
        return None


def _fired_for(fired: dict, kind: str, target: int) -> bool:
    prev = fired.get(kind)
    return bool(prev) and abs(prev - target) < SAME_CYCLE


def run(ctx) -> float:
    st = ctx.store["xanax"]
    calibrate(st)
    now = ctx.now()
    on = enabled(ctx)
    if on and not st.get("xanax_only"):
        # Samy switched to Xanax runs only (Dec 2026): stop the panda pings once.
        for r in (ctx.settings["depart"].get("routes") or {}).values():
            r["enabled"] = False
        st["xanax_only"] = int(now)
        ctx.log("xanax: Xanax-only — route (panda) leave pings switched off")
    code, tl = _snapshot_travel(ctx)
    nx0 = next(iter(restocks(st, int(st.get("qty") or 0), now)), None)
    fast = on and (code == CODE or (nx0 is not None
                                    and nx0 - FAST_BEFORE <= now <= nx0 + FAST_AFTER))
    hot = (fast and code == CODE and tl == 0 and nx0 is not None
           and nx0 - DUE_LEAD <= now <= nx0 + 40 * 60)
    it = _item(ctx, fresh=fast, max_age=HOT_POLL if hot else FAST_POLL)
    if not it:
        return HOT_POLL if hot else FAST_POLL if fast else C.STOCK_POLL
    qty = int(it.get("qty") or 0)
    ev = observe(st, qty, now)
    sync_model(st, ctx.feeds.model(), qty)
    if not on:
        return C.STOCK_POLL
    fired = st.setdefault("fired", {})
    waits = [HOT_POLL if hot else FAST_POLL if fast else C.STOCK_POLL]
    if nx0 is not None and now < nx0 - FAST_BEFORE:
        waits.append(nx0 - FAST_BEFORE - now)
    if ev:
        ctx.log(f"xanax: {ev} (qty {qty})")
    mode = ("flying" if tl > 0 else "abroad") if code == CODE else ("away" if code or tl > 0 else "home")
    nx = next(iter(restocks(st, qty, now)), None)
    _note(ctx, st, f"{mode}, shelf {'empty' if not qty else 'in stock'}, "
                   f"next restock {clock(nx, 0) + ' UTC' if nx else 'unknown'}")

    if ev == "sold_out" and code == CODE and st.get("restock_at"):
        nxt = next(iter(restocks(st, 0, now)), None)
        _ping(ctx, "missed", missed_text(st["restock_at"], now, nxt, ctx.tz,
                                         now + tl if tl > 0 else None, _alt(ctx)))

    # ---- flying to Japan: what to do before touchdown ------------------
    if code == CODE and tl > 0:
        arrival = int(now + tl)
        if tl <= PRELAND:
            if not _fired_for(fired, "preland", arrival):
                fired["preland"] = arrival
                nxt = next(iter(restocks(st, qty, now + tl)), None)
                _ping(ctx, "preland", preland_text(qty, nxt, tl, now, ctx.tz, st))
        else:
            waits.append(tl - PRELAND)
        return max(5, min(waits))

    # ---- in Japan: restock due / back in stock --------------------------
    if code == CODE:
        nxt = next(iter(restocks(st, 0, now)), None) if qty == 0 else None
        if ev == "restocked":
            _ping(ctx, "back-in-stock", back_text(qty, st))
            fired["due"] = int(now)
        elif qty == 0 and nxt:
            a, b = peak_band(st, nxt)
            if now > nxt + spread(1)[1]:
                if not _fired_for(fired, "late", nxt):
                    fired["late"] = nxt
                    _ping(ctx, "late", late_text(nxt, ctx.tz))
            elif nxt - now <= DUE_LEAD:
                if not _fired_for(fired, "due", nxt):
                    fired["due"] = nxt
                    _ping(ctx, "window-open", due_text(nxt, ctx.tz, st))
                if a <= now < b:
                    if not _fired_for(fired, "peak", nxt):
                        fired["peak"] = nxt
                        _ping(ctx, "peak", peak_text(a, b, ctx.tz, st))
                elif now < a:
                    waits.append(a - now)
                waits.append(nxt + spread(1)[1] + 1 - now)
            else:
                waits.append(nxt - DUE_LEAD - now)
        # hospital about to end while you wait with the cash: 2nd bag reminder
        status = (ctx.snapshot or {}).get("status") or {}
        until = int(status.get("until") or 0)
        if status.get("state") == "Hospital" and until > now and qty == 0:
            restock_soon = nxt is not None and nxt - until <= 5 * 60
            if until - now <= HOSP_WARN:
                if not restock_soon and not _fired_for(fired, "hosp", until):
                    fired["hosp"] = until
                    _ping(ctx, "hospital-ending", hosp_text(until, nxt, ctx.tz))
            else:
                waits.append(until - HOSP_WARN - now)
        return max(5, min(waits))

    if code or tl > 0:
        return C.STOCK_POLL             # flying/abroad elsewhere: no Japan pings

    # ---- home: heads-up, then leave now ---------------------------------
    pl = leave_plan(st, qty, now, _flight(ctx))
    if not pl:
        return C.STOCK_POLL
    target, cost = pl["restock"], int(it.get("cost") or 0)
    if now >= pl["leave"] - 5:
        if now - pl["leave"] <= GRACE and not _fired_for(fired, "leave", target):
            fired["leave"] = target
            _ping(ctx, "leave-now", leave_text(pl, now, ctx.tz, cost))
        return C.STOCK_POLL
    if now >= pl["leave"] - HEADS_UP:
        if not _fired_for(fired, "headsup", target):
            fired["headsup"] = target
            if not ctx.asleep():
                _ping(ctx, "heads-up", headsup_text(pl, now, ctx.tz, cost, _cash_on_hand(ctx),
                                                    _market_low(ctx), st, _alt(ctx)))
            else:
                ctx.log("xanax: heads-up ping held (asleep)")
        waits.append(pl["leave"] - 5 - now)
    else:
        waits.append(pl["leave"] - HEADS_UP - now)
    return max(5, min(waits))


# --------------------------------------------------------------------------
# Read-only views (Home line, /xanax, landing buzz)
# --------------------------------------------------------------------------
def home_line(ctx) -> Optional[str]:
    if not (ctx.settings.get("xanax") or {}).get("on"):
        return None
    it = _item(ctx)
    if not it:
        return None
    now = ctx.now()
    pl = leave_plan(ctx.store["xanax"], int(it.get("qty") or 0), now, _flight(ctx))
    if not pl:
        return None
    left = int(pl["leave"] - now)
    return (f"💊 Xanax run: leave <b>{clock(pl['leave'], ctx.tz)}</b> "
            f"({'now' if left <= 60 else 'in ' + dur(left)})")


def stock_line(ctx) -> str:
    it = _item(ctx)
    if not it:
        return ""
    qty = int(it.get("qty") or 0)
    if qty > 0:
        return f"💊 Xanax: <b>{qty:,}</b> on the shelf — buy fast"
    nxt = next(iter(restocks(ctx.store["xanax"], 0, ctx.now())), None)
    return "💊 Xanax: empty" + (f" — restock {window(nxt, 1, ctx.tz, ctx.now())}" if nxt else "")


def status_text(ctx) -> str:
    """/stock, /xanax: everything about the next run on one screen — read live
    (both feeds, ≤5s old), since a restock can be gone in 15 seconds."""
    it = _item(ctx, fresh=True, max_age=HOT_POLL) or _item(ctx)
    if not it:
        return "💊 Japan Xanax: no stock data right now — try again in a minute."
    st, now, tz = ctx.store["xanax"], ctx.now(), ctx.tz
    calibrate(st)
    qty, cost = int(it.get("qty") or 0), int(it.get("cost") or 0)
    if qty:
        shelf = f"🟢 <b>{qty:,}</b> on the shelf — it goes in 1–5 min"
    elif st.get("zero_at"):
        shelf = f"🔴 Sold out since {clock(st['zero_at'], tz)}"
    else:
        shelf = "🔴 Sold out"
    try:
        upd = int(float(ctx.feeds.country_fresh(CODE, HOT_POLL).get("update") or 0))
    except Exception:  # noqa: BLE001
        upd = 0
    if upd and now - upd < 6 * 3600:
        shelf += f" <i>(seen {dur(max(int(now - upd), 0))} ago)</i>"
    lines = [f"💊 <b>Japan Xanax</b> — ${cost:,} each", shelf]
    if qty and st.get("restock_at"):
        lines.append(f"Restocked {clock(st['restock_at'], tz)}")
    nxt = restocks(st, qty, now)
    if nxt:
        lines.append(f"Next restock: {window(nxt[0], 1, tz, now)}")
        if len(nxt) > 1:
            lo, hi = spread(2)
            lines.append("Then ~" + ", ~".join(clock(r, tz) for r in nxt[1:3])
                         + f" (−{lo // 60}/+{hi // 60} min)")
    pl = leave_plan(st, qty, now, _flight(ctx))
    if pl:
        lines += ["", f"🛫 <b>Leave {clock(pl['leave'], tz)}</b> "
                      f"(in {dur(max(int(pl['leave'] - now), 0))}) → land ~{clock(pl['land'], tz)}, "
                      f"restock {window(pl['restock'], pl['cycles'], tz)}"]
    else:
        lines.append("\nLeave time: waiting for the next sell-out to time it.")
    if cost:
        lines.append(f"💰 Bring ${cash_needed(cost):,} ({SLOTS} × ${cost:,})")
    lines += ["🎒 Empty Blood Bag + 2 wrong-type bags · revives off",
              "🛒 " + buy_tip(st, qty if qty else None),
              f"<i>Restock ≈ {delay(st) // 60} min after it sells out"
              f"{'' if len(st.get('delays') or []) >= 3 else ' (community data)'}. "
              f"Windows learned from {len(_cal['e1'])} of my own predictions "
              f"(typical miss ~{secs(_q([abs(x) for x in _cal['e1']], 0.5))} one restock ahead, "
              f"~{secs(_q([abs(x) for x in _cal['e2']], 0.5))} two ahead); "
              f"landing {land_early() // 60} min early.</i>"]
    rows = crowd_by_block(st, tz, now=now)
    if rows:
        lines += ["", "👥 <b>Crowd</b> — how long restocks lasted (last 7 days):"]
        lines += [f"  {label}  ~{secs(m)}  <i>({n})</i>" for label, m, n in rows]
    try:
        sh = shops(ctx)
    except Exception:  # noqa: BLE001
        sh = []
    if len(sh) > 1:
        lines += ["", "🌍 <b>Xanax shops</b> (profit per run · stock · last restock lasted):"]
        for r in sh:
            prof = f"${r['profit'] / 1e6:.1f}M" if r["profit"] is not None else "?"
            stock_ = f"{r['qty']:,} in" if r["qty"] else "empty"
            last = secs(r["lasted"]) if r["lasted"] else "?"
            lines.append(f"  {r['label']}  {prof} · {stock_} · {last} · {dur(r['flight'])} away")
        al = alt_line(sh)
        if al:
            lines.append("🔁 " + al)
    if not (ctx.settings.get("xanax") or {}).get("on"):
        lines.append("🔕 Xanax pings are off (Settings → Travel).")
    return "\n".join(lines)
