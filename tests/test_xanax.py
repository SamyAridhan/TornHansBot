"""Japan Xanax run: tracking, leave-time math and the pings."""

import unittest

from hans.jobs import depart, xanax as X
from hans.ui import router

from .fakes import Clock, FakeFeeds, FakeTorn, make_ctx

MIN = 60


def stock(qty, cost=706_097):
    return {"jap": {"update": 0, "items": [
        {"id": 206, "name": "Xanax", "qty": qty, "cost": cost, "restock": None},
        {"id": 277, "name": "Cherry Blossom", "qty": 0, "cost": 500, "restock": None}]}}


class Feeds(FakeFeeds):
    def set(self, qty):
        self._stock = stock(qty)


def ctx_with(qty=500, clock=None, torn=None, model=None):
    feeds = Feeds(stock=stock(qty), model=model or {})
    ctx = make_ctx(feeds=feeds, clock=clock or Clock(), torn=torn)
    ctx.snapshot = {"travel": {"time_left": 0, "destination": "Torn"}}
    return ctx, feeds


def sell_out(ctx, feeds):
    """Shelf goes 500 -> 0 across one poll; returns the recorded sell-out time."""
    feeds.set(500)
    X.run(ctx)
    ctx.clock.advance(60)
    feeds.set(0)
    X.run(ctx)
    return ctx.store["xanax"]["zero_at"]


class TrackingTest(unittest.TestCase):
    def test_sell_out_then_restock_learns_delay(self):
        st = {}
        X.observe(st, 300, 1000)
        self.assertEqual(X.observe(st, 0, 1060), "sold_out")
        self.assertEqual(st["zero_at"], 1030)
        self.assertEqual(X.observe(st, 0, 5000), None)
        self.assertEqual(X.observe(st, 400, 1030 + 115 * MIN + 30), "restocked")
        self.assertEqual(st["delays"], [115 * MIN])
        self.assertIsNone(st["zero_at"])

    def test_brief_zero_is_noise(self):
        st = {}
        X.observe(st, 300, 1000)
        X.observe(st, 0, 1060)
        self.assertIsNone(X.observe(st, 250, 1120))
        self.assertIsNone(st["zero_at"])
        self.assertNotIn("restock_at", st)

    def test_delay_uses_learned_median_after_three(self):
        self.assertEqual(X.delay({"delays": [7000, 7100]}), X.DEFAULT_DELAY)
        self.assertEqual(X.delay({"delays": [7000, 7300, 7100]}), 7100)

    def test_bootstrap_from_community_model(self):
        model = {"items": {"jap": {"206": {"last": 1000, "soldOut": 1200}}}}
        st = {}
        X.sync_model(st, model, 0)
        self.assertEqual(st["zero_at"], 1200)
        st = {}
        X.sync_model(st, model, 300)
        self.assertEqual(st["restock_at"], 1000)

    def test_model_fills_in_a_restock_we_missed(self):
        # we saw the 10:10 sell-out, then a 1-minute restock slipped past us
        st = {"zero_at": 10_000, "restock_at": 9_880}
        model = {"items": {"jap": {"206": {"last": 18_000, "soldOut": 18_070}}}}
        X.sync_model(st, model, 0)
        self.assertEqual((st["restock_at"], st["zero_at"]), (18_000, 18_070))
        # no sell-out reported yet: assume the usual few minutes
        st = {"zero_at": 10_000}
        X.sync_model(st, {"items": {"jap": {"206": {"last": 18_000}}}}, 0)
        self.assertEqual(st["zero_at"], 18_000 + X.SELL_OUT)
        # same event, model a bit behind our own sighting: leave ours alone
        st = {"zero_at": 10_000, "restock_at": 9_880}
        X.sync_model(st, {"items": {"jap": {"206": {"last": 9_900, "soldOut": 10_030}}}}, 0)
        self.assertEqual((st["restock_at"], st["zero_at"]), (9_880, 10_000))


class PlanTest(unittest.TestCase):
    def test_leave_about_60_min_after_sell_out(self):
        z = 1_800_000_000
        pl = X.leave_plan({"zero_at": z}, 0, z + 60, X.DEFAULT_FLIGHT)
        # restock #1 (z+120m) can't be reached with a 2h29 flight -> #2 (z+244m)
        self.assertEqual(pl["restock"], z + 244 * MIN)
        self.assertEqual(pl["leave"], z + 60 * MIN)
        self.assertEqual(pl["land"], pl["restock"] - X.LAND_EARLY)
        self.assertEqual(pl["cycles"], 2)

    def test_right_after_restock(self):
        r = 1_800_000_000
        pl = X.leave_plan({"restock_at": r}, 400, r + 60, X.DEFAULT_FLIGHT)
        self.assertEqual(pl["restock"], r + 4 * MIN + 120 * MIN + 4 * MIN + 120 * MIN)

    def test_no_data_no_plan(self):
        self.assertIsNone(X.leave_plan({}, 0, 1000, X.DEFAULT_FLIGHT))
        # in stock for ages: we don't know when it'll sell out
        self.assertIsNone(X.leave_plan({"restock_at": 0}, 300, 10_000, X.DEFAULT_FLIGHT))

    def test_cash_needed(self):
        self.assertEqual(X.cash_needed(706_097), 12_800_000)


class HomePingsTest(unittest.TestCase):
    def test_headsup_then_leave_now_once_each(self):
        ctx, feeds = ctx_with()
        z = sell_out(ctx, feeds)
        leave = z + 60 * MIN
        ctx.clock.t = leave - 16 * MIN
        X.run(ctx)
        self.assertEqual(ctx.tg.sent, [])
        ctx.clock.t = leave - 15 * MIN
        X.run(ctx)
        X.run(ctx)
        self.assertEqual(len(ctx.tg.sent), 1)
        head = ctx.tg.texts()[0]
        for bit in ("leave at", "Empty Blood Bag", "wrong-type", "$12,800,000", "OFF"):
            self.assertIn(bit, head)
        ctx.clock.t = leave
        X.run(ctx)
        X.run(ctx)
        self.assertEqual(len(ctx.tg.sent), 2)
        self.assertIn("Leave for Japan now", ctx.tg.texts()[1])

    def test_cash_and_margin_lines(self):
        torn = FakeTorn(market={"itemmarket": {"listings": [{"price": 830_000}]}})
        torn.payload = dict(torn.payload, money_onhand=5_000_000)
        ctx, feeds = ctx_with(torn=torn)
        z = sell_out(ctx, feeds)
        ctx.clock.t = z + 60 * MIN - 10 * MIN
        X.run(ctx)
        text = ctx.tg.texts()[0]
        self.assertIn("withdraw the rest", text)
        self.assertIn("$830,000", text)
        self.assertIn("$2,230,254", text)     # (830,000 - 706,097) x 18

    def test_quiet_when_asleep(self):
        # 1_800_000_000 is 16:00 MYT; move to 03:00 MYT with no recent activity
        ctx, feeds = ctx_with(clock=Clock(1_800_000_000 + 11 * 3600))
        z = sell_out(ctx, feeds)
        ctx.clock.t = z + 60 * MIN
        X.run(ctx)
        self.assertEqual(ctx.tg.sent, [])

    def test_no_pings_while_flying_elsewhere(self):
        ctx, feeds = ctx_with()
        z = sell_out(ctx, feeds)
        ctx.snapshot = {"travel": {"time_left": 3600, "destination": "China"}}
        ctx.clock.t = z + 60 * MIN
        X.run(ctx)
        self.assertEqual(ctx.tg.sent, [])

    def test_setting_off(self):
        ctx, feeds = ctx_with()
        ctx.settings["xanax"]["on"] = False
        z = sell_out(ctx, feeds)
        ctx.clock.t = z + 60 * MIN
        X.run(ctx)
        self.assertEqual(ctx.tg.sent, [])


class TripPingsTest(unittest.TestCase):
    def test_preland_empty_says_use_bags(self):
        ctx, feeds = ctx_with()
        sell_out(ctx, feeds)
        ctx.snapshot = {"travel": {"time_left": 200, "destination": "Japan"}}
        X.run(ctx)
        X.run(ctx)
        self.assertEqual(len(ctx.tg.sent), 1)
        self.assertIn("Xanax is empty", ctx.tg.texts()[0])
        self.assertIn("(likely ~", ctx.tg.texts()[0])
        self.assertIn("Empty Blood Bag", ctx.tg.texts()[0])

    def test_preland_counts_from_arrival_not_stale_time_left(self):
        ctx, feeds = ctx_with()
        sell_out(ctx, feeds)
        # snapshot polled 3 min ago said 240s; the plane actually lands in 60s
        ctx.snapshot = {"travel": {"time_left": 240, "destination": "Japan"}}
        ctx.store["landing"].update(arrival=ctx.now() + 60, dest="Japan")
        X.run(ctx)
        self.assertIn("in ~1 min", ctx.tg.texts()[0])
        ctx.store["landing"].update(arrival=ctx.now() - 5)
        self.assertEqual(X._snapshot_travel(ctx), ("jap", 0))   # landed = abroad

    def test_preland_in_stock_says_skip_bags(self):
        ctx, feeds = ctx_with(qty=900)
        ctx.snapshot = {"travel": {"time_left": 120, "destination": "Japan"}}
        X.run(ctx)
        self.assertIn("IN STOCK", ctx.tg.texts()[0])
        self.assertIn("Skip the bags", ctx.tg.texts()[0])

    def test_abroad_due_then_back_in_stock(self):
        ctx, feeds = ctx_with()
        z = sell_out(ctx, feeds)
        ctx.snapshot = {"travel": {"time_left": 0, "destination": "Japan"}}
        ctx.clock.t = z + 100 * MIN
        X.run(ctx)
        self.assertEqual(ctx.tg.sent, [])
        ctx.clock.t = z + 116 * MIN
        X.run(ctx)
        X.run(ctx)
        self.assertEqual(len(ctx.tg.sent), 1)
        self.assertIn("window open", ctx.tg.texts()[0])
        self.assertIn("17:45–18:15", ctx.tg.texts()[0])
        ctx.clock.t = z + 137 * MIN          # past the window, still empty
        X.run(ctx)
        X.run(ctx)
        self.assertEqual(len(ctx.tg.sent), 2)
        self.assertIn("running late", ctx.tg.texts()[1])
        ctx.clock.t = z + 140 * MIN
        feeds.set(1200)
        X.run(ctx)
        self.assertIn("IN STOCK NOW", ctx.tg.texts()[2])

    def test_polls_every_5s_inside_the_window_in_japan(self):
        ctx, feeds = ctx_with()
        z = sell_out(ctx, feeds)
        ctx.snapshot = {"travel": {"time_left": 0, "destination": "Japan"}}
        ctx.clock.t = z + 70 * MIN
        self.assertEqual(X.run(ctx), X.FAST_POLL)          # waiting, window not open
        ctx.clock.t = z + 110 * MIN
        self.assertEqual(X.run(ctx), X.HOT_POLL)           # inside the window

    def test_polls_both_feeds_fast_in_japan(self):
        ctx, feeds = ctx_with()
        sell_out(ctx, feeds)
        self.assertFalse(getattr(feeds, "fresh_calls", 0))       # home: normal poll
        ctx.snapshot = {"travel": {"time_left": 0, "destination": "Japan"}}
        self.assertEqual(X.run(ctx), X.FAST_POLL)
        self.assertEqual(feeds.fresh_calls, 1)

    def test_watch_abroad_leaves_japan_to_xanax(self):
        ctx, feeds = ctx_with()
        ctx.snapshot = {"travel": {"time_left": 0, "destination": "Japan"}}
        depart.watch_abroad(ctx)
        self.assertNotIn("abroad_watch", ctx.store["travel"])


class ViewsTest(unittest.TestCase):
    def test_xanax_command_and_home_line(self):
        ctx, feeds = ctx_with()
        sell_out(ctx, feeds)
        router.on_command(ctx, *router.parse_command("/xanax"))
        text = ctx.tg.texts()[-1]
        self.assertIn("Japan Xanax", text)
        self.assertIn("Leave", text)
        self.assertIn("$12,800,000", text)
        self.assertEqual(router.parse_command("xan")[0], "xanax")
        self.assertTrue(any("Xanax run" in ln for ln in ctx.home_extras()))

    def test_stock_command_shows_xanax(self):
        ctx, feeds = ctx_with(qty=640)
        for cmd in ("/stock", "/stock japan", "/stock xanax", "stock"):
            router.on_command(ctx, *router.parse_command(cmd))
            text = ctx.tg.texts()[-1]
            self.assertIn("Japan Xanax", text, cmd)
            self.assertIn("640", text, cmd)
        self.assertIn("nav:xan", str(ctx.tg.sent[-1][2]))

    def test_refresh_button_edits_in_place(self):
        ctx, feeds = ctx_with(qty=0)
        router.on_callback(ctx, "nav:xan", 77)
        self.assertTrue(ctx.tg.edits)
        self.assertIn("Sold out", str(ctx.tg.edits[-1]))

    def test_other_countries_and_items_unchanged(self):
        ctx, feeds = ctx_with()
        router.on_command(ctx, *router.parse_command("/stock japan cherry"))
        self.assertNotIn("Japan Xanax", ctx.tg.texts()[-1])
        ctx.settings["xanax"]["on"] = False
        router.on_command(ctx, *router.parse_command("/stock"))
        self.assertNotIn("Japan Xanax", ctx.tg.texts()[-1])

    def test_landing_buzz_shows_xanax_in_japan(self):
        from hans.jobs import landing
        ctx, feeds = ctx_with(qty=0)
        line = landing.stock_line(ctx, {"dest": "Japan"})
        self.assertIn("Xanax", line)



class FreshFeedTest(unittest.TestCase):
    def test_newest_feed_wins_and_is_cached(self):
        from hans.net import feeds as F
        calls = []

        def pay(update, qty):
            return {"stocks": {"jap": {"update": update, "stocks": [
                {"id": 206, "name": "Xanax", "quantity": qty, "cost": 700_000}]}}}

        def getter(url):
            calls.append(url)
            return pay(100, 0) if url == F.PROMBOT_URL else pay(160, 140)

        clock = [1000.0]
        f = F.Feeds(getter=getter, clock=lambda: clock[0])
        block = f.country_fresh("jap")
        self.assertEqual(block["items"][0]["qty"], 140)       # YATA saw it later
        f.country_fresh("jap")
        self.assertEqual(len(calls), 2)                       # cached for 15s
        clock[0] += 16
        f.country_fresh("jap")
        self.assertEqual(len(calls), 4)

def make_default_flight():
    ctx, _ = ctx_with()
    return X._flight(ctx)


class Dec14FixesTest(unittest.TestCase):
    def test_one_pill_is_not_a_restock(self):
        st = {}
        X.observe(st, 300, 1000)
        X.observe(st, 0, 1060)
        self.assertIsNone(X.observe(st, 1, 1060 + 120 * MIN))
        self.assertEqual(st["qty"], 0)
        self.assertTrue(st["zero_at"])

    def test_missed_ping_when_it_sells_out_before_you_land(self):
        ctx, feeds = ctx_with()
        z = sell_out(ctx, feeds)
        ctx.snapshot = {"travel": {"time_left": 3000, "destination": "Japan"}}
        ctx.clock.t = z + 115 * MIN
        feeds.set(1700)
        X.run(ctx)                                  # restocked mid-flight
        ctx.clock.t += 60
        feeds.set(0)
        X.run(ctx)                                  # ...and gone a minute later
        text = ctx.tg.texts()[-1]
        self.assertIn("sold out", text)
        self.assertIn("before you land", text)
        self.assertIn("Next restock", text)

    def test_panda_pings_switched_off_once(self):
        ctx, feeds = ctx_with()
        ctx.settings["depart"]["routes"]["chi"]["enabled"] = True
        X.run(ctx)
        self.assertFalse(ctx.settings["depart"]["routes"]["chi"]["enabled"])
        ctx.settings["depart"]["routes"]["chi"]["enabled"] = True   # you turn it back on
        X.run(ctx)
        self.assertTrue(ctx.settings["depart"]["routes"]["chi"]["enabled"])

    def test_fast_poll_around_a_predicted_restock_at_home(self):
        ctx, feeds = ctx_with()
        z = sell_out(ctx, feeds)
        ctx.clock.t = z + 60 * MIN                  # well before the ~z+120 restock
        X.run(ctx)
        self.assertFalse(getattr(feeds, "fresh_calls", 0))
        ctx.clock.t = z + 100 * MIN                 # inside the watch window
        self.assertEqual(X.run(ctx), X.FAST_POLL)
        self.assertTrue(feeds.fresh_calls)

    def test_plans_with_slowest_recent_flight(self):
        ctx, feeds = ctx_with()
        ctx.store["travel"]["flights"] = {"jap": [
            [8700, "Airstrip"], [9240, "Airstrip"], [8880, "Airstrip"]]}
        self.assertEqual(X._flight(ctx), 9240)
        self.assertEqual(make_default_flight(), X.DEFAULT_FLIGHT)

    def test_stock_jpn_alias(self):
        ctx, feeds = ctx_with()
        router.on_command(ctx, *router.parse_command("/stock jpn"))
        self.assertIn("Japan Xanax", ctx.tg.texts()[-1])


if __name__ == "__main__":
    unittest.main()
