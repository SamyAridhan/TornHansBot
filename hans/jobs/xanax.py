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
  abroad   "window open" when the restock window starts, "running late" if it
           passes, and "back in stock" when it lands.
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
LAND_EARLY = 30 * 60            # land this long before the restock, then wait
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
            ev = "sold_out"
        elif qty >= MIN_RESTOCK_QTY and prev == 0:
            z = st.get("zero_at")
            if z and mid - z < BLIP:
                st["zero_at"] = None             # brief zero in the feed, not a sell-out
            else:
                if z and MIN_DELAY <= mid - z <= MAX_DELAY:
                    st["delays"] = (st.get("delays", []) + [int(mid - z)])[-12:]
                st["zero_at"] = None
                st["restock_at"] = mid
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
    d = sorted(st.get("delays") or [])
    return d[len(d) // 2] if len(d) >= 3 else DEFAULT_DELAY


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
        leave = r - LAND_EARLY - flight
        if leave >= now - GRACE:
            return {"restock": r, "leave": int(leave), "land": int(leave + flight),
                    "cycles": i + 1, "sold_at": st.get("zero_at")}
    return None


def spread(cycles: int) -> tuple:
    """(early, late) seconds around a predicted restock. One cycle ahead the
    sell-out -> restock delay is 108-139 min (p5-p95) -> about ±15 min. Two or
    more cycles ahead: -20/+30 min (182 real cycles)."""
    return (15 * 60, 15 * 60) if cycles <= 1 else (20 * 60, 30 * 60)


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
                 low: Optional[int]) -> str:
    need = cash_needed(cost) if cost else None
    lines = [f"💊 <b>Japan Xanax run — leave at {clock(pl['leave'], tz)}</b> "
             f"(in {dur(int(pl['leave'] - now))})",
             f"Land ~{clock(pl['land'], tz)} · restock between "
             f"{window(pl['restock'], pl['cycles'], tz)} · wait it out in hospital.",
             "", "<b>Pack:</b>",
             "• 1 <b>Empty Blood Bag</b>",
             "• 1 <b>wrong-type</b> blood bag",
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
    return "\n".join(lines)


def leave_text(pl: dict, now: float, tz: int, cost: int) -> str:
    late = int(now - pl["leave"])
    tag = f" <i>({late // 60} min late)</i>" if late >= 60 else ""
    cash = f" + ${cash_needed(cost):,}" if cost else ""
    return (f"🛫 <b>Leave for Japan now!</b>{tag}\n"
            f"Land ~{clock(pl['land'], tz)}, Xanax restock between "
            f"{window(pl['restock'], pl['cycles'], tz)}.\n"
            f"Empty Blood Bag + wrong-type bag{cash} packed?")


def preland_text(qty: int, nxt: Optional[int], tl: int, now: float, tz: int) -> str:
    mins = max(1, round(tl / 60))
    if qty > 0:
        return (f"✈️ <b>Landing in Japan in ~{mins} min — Xanax IN STOCK ({qty:,})</b>\n"
                f"Skip the bags: land and buy fast (the 2 bags use 2 slots, so {SLOTS - 2}).")
    if nxt:
        wait = int(nxt - (now + tl))
        when = (f"Next restock between {window(nxt, 1, tz)} — "
                f"~{dur(max(wait, 0))} after you land, give or take 15 min.")
        if wait > HOSPITAL:
            when += " Hospital lasts ~1h, so you may be out before it — that's fine."
    else:
        when = "I can't tell the next restock yet."
    return (f"🩸 <b>Landing in Japan in ~{mins} min — Xanax is empty</b>\n{when}\n"
            f"Now: use the <b>Empty Blood Bag</b>, then the <b>wrong-type bag</b> → you "
            f"land in hospital, safe. I'll ping you when the window opens.")


def due_text(r: int, tz: int) -> str:
    return (f"⏰ <b>Xanax restock window open: {window(r, 1, tz)}</b>\n"
            f"No need to stare at the shop: I'm checking every 5 seconds and will ping "
            f"🚨 the moment it lands. Keep Torn open on the shop page with your own "
            f"blood bag ready — then bag → buy {SLOTS} → fly home.")


def missed_text(restock_at: float, now: float, nxt: Optional[int], tz: int,
                landing: Optional[float]) -> str:
    gone = max(1, round((now - restock_at) / 60)) if restock_at else None
    head = (f"❌ <b>Xanax restocked at {clock(restock_at, tz)} and sold out"
            + (f" in ~{gone} min" if gone else "") + "</b>")
    if landing:
        head += f" — before you land ({clock(landing, tz)})."
    nxt_txt = f"\nNext restock: {window(nxt, 1, tz)}." if nxt else ""
    return head + nxt_txt + "\nStay put in hospital; I'll ping when the window opens."


def late_text(r: int, tz: int) -> str:
    return (f"⌛ <b>Xanax still empty — running late</b> (window was {window(r, 1, tz)}).\n"
            f"That happens ~1 run in 20. Keep refreshing; I'll ping the moment it's back.")


def back_text(qty: int) -> str:
    return (f"🚨🟢 <b>XANAX IN STOCK NOW</b> — {qty:,} on the shelf\n"
            f"Own blood bag → buy {SLOTS} → fly home. Go, it can sell out in a minute.")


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


def _fired_for(fired: dict, kind: str, target: int) -> bool:
    prev = fired.get(kind)
    return bool(prev) and abs(prev - target) < SAME_CYCLE


def run(ctx) -> float:
    st = ctx.store["xanax"]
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
                                         now + tl if tl > 0 else None))

    # ---- flying to Japan: what to do before touchdown ------------------
    if code == CODE and tl > 0:
        arrival = int(now + tl)
        if tl <= PRELAND:
            if not _fired_for(fired, "preland", arrival):
                fired["preland"] = arrival
                nxt = next(iter(restocks(st, qty, now + tl)), None)
                _ping(ctx, "preland", preland_text(qty, nxt, tl, now, ctx.tz))
        else:
            waits.append(tl - PRELAND)
        return max(5, min(waits))

    # ---- in Japan: restock due / back in stock --------------------------
    if code == CODE:
        if ev == "restocked":
            _ping(ctx, "back-in-stock", back_text(qty))
            fired["due"] = int(now)
        elif qty == 0:
            nxt = next(iter(restocks(st, qty, now)), None)
            if nxt:
                if now > nxt + spread(1)[1]:
                    if not _fired_for(fired, "late", nxt):
                        fired["late"] = nxt
                        _ping(ctx, "late", late_text(nxt, ctx.tz))
                elif nxt - now <= DUE_LEAD:
                    if not _fired_for(fired, "due", nxt):
                        fired["due"] = nxt
                        _ping(ctx, "window-open", due_text(nxt, ctx.tz))
                    waits.append(nxt + spread(1)[1] + 1 - now)
                else:
                    waits.append(nxt - DUE_LEAD - now)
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
                                                    _market_low(ctx)))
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
            lines.append("Then ~" + ", ~".join(clock(r, tz) for r in nxt[1:3]) + " (±18 min)")
    pl = leave_plan(st, qty, now, _flight(ctx))
    if pl:
        lines += ["", f"🛫 <b>Leave {clock(pl['leave'], tz)}</b> "
                      f"(in {dur(max(int(pl['leave'] - now), 0))}) → land ~{clock(pl['land'], tz)}, "
                      f"restock {window(pl['restock'], pl['cycles'], tz)}"]
    else:
        lines.append("\nLeave time: waiting for the next sell-out to time it.")
    if cost:
        lines.append(f"💰 Bring ${cash_needed(cost):,} ({SLOTS} × ${cost:,})")
    lines += ["🎒 Empty Blood Bag + wrong-type bag · revives off",
              f"<i>Restock ≈ {delay(st) // 60} min after it sells out"
              f"{'' if len(st.get('delays') or []) >= 3 else ' (community data)'}.</i>"]
    if not (ctx.settings.get("xanax") or {}).get("on"):
        lines.append("🔕 Xanax pings are off (Settings → Travel).")
    return "\n".join(lines)
