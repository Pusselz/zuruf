"""Offline: Modellwechsel, Gemini-Werkzeuge, Terra-Pipeline."""
import asyncio
import base64
import io
import json
import os
import time
import unittest
from unittest.mock import AsyncMock, patch

os.environ["ZURUF_WEICHE"] = "0"
os.environ["ZURUF_LOOKAHEAD"] = "1"
os.environ["ZURUF_OBSERVE"] = "1"
os.environ["ZURUF_ROLLING"] = "1"
import live_speech as ls

d = ls.desktop
g = d.gemini_live
MID = {"turn": 1, "count": 2, "image": "mid"}
EVENT = {"turn": 2, "lookaheadValid": True, "monitor": 1, "results": ["ok"] * 4,
         "image": "end", "width": 800, "height": 600}


def arrows(*keys):
    return {"call_id": "nav", "actions": [{"type": "keypress", "keys": [k]} for k in keys]}, "", []


def click(*points):
    return {"call_id": "pointer", "actions": [{"type": "click", "x": x, "y": y} for x, y in points]}, "", []


def image(color):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), color).save(buf, "JPEG")
    return base64.b64encode(buf.getvalue()).decode()


TARGET = {"control": "TabItem", "name": "Details", "window": "Test"}


class Models(unittest.TestCase):
    def setUp(self):
        self.e = e = d.Engine("test", lambda *a: None)
        self.addCleanup(e.loop.close)
        self.addCleanup(e.thread.join, 2)
        self.addCleanup(e.close)
        e.model = e.task_model = "terra"
        e.sprache = "neu"
        e.prev, e.pending, e.view = "prev", ("prior", []), 1
        e.step_lines = ["press right"] * 4
        e.window_choices = lambda _: ("Test", [], 0, 0)

    def run_async(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.e.loop).result(20)

    def test_roll(self):
        e = self.e
        e.last_tokens, e.turn_no = 16000, 15
        e.step_lines = ["type Testnotiz"]
        e.steer = ["Stattdessen die zweite Seite"]
        e.observations = ["Erster Teil erledigt"]
        e.call = AsyncMock(return_value=arrows("down"))
        with patch.object(d, "windows_text", return_value="Test"):
            self.run_async(e.turn(15, EVENT, "Vergleiche Seiten"))
        items = str(e.call.await_args)
        for expected in ("Vergleiche Seiten", "zweite Seite", "Testnotiz", "Erster Teil erledigt", "base64,end"):
            self.assertIn(expected, items)
        self.assertNotIn("prior", items)
        self.assertIsNone(e.prev)
        self.assertFalse(e.roll_due())

    def test_approval_preserved(self):
        e = self.e
        e.last_tokens, e.turn_no = 16000, 15
        self.assertTrue(e.roll_due())
        e.pending = ("check", [{"id": "1"}])
        self.assertFalse(e.roll_due())
        e.pending, e.fn_outputs = ("prior", []), [{"output": "pending"}]
        self.assertFalse(e.roll_due())

    def test_wake(self):
        e = self.e
        e.step_lines = []
        e.rede = d.frueh.Rede(time.monotonic())
        e.rede.gesendet = "öffne die Übersicht"
        e.t_ruf = time.monotonic() - .7
        e.partial = "öffne die Übersicht bitte"
        self.assertFalse(e.wecken())
        e.partial = "öffne die Übersicht Dezember"
        e.rede.beleg = time.monotonic()
        self.assertFalse(e.wecken())
        e.rede.beleg -= .25
        self.assertTrue(e.wecken())
        e.rede.sichtbar = True
        self.assertFalse(e.wecken())

    def test_observe(self):
        e = self.e
        e.vorlauf = {"G"}
        e.call = AsyncMock(return_value=({"call_id": "see", "actions": [{"type": "screenshot"}]}, "", []))
        for n, ms in enumerate([280, 560, 1120, 1500, 1500], 1):
            res = self.run_async(e.turn(n, EVENT, "Test"))
            self.assertEqual(res["observeMs"], ms)
            self.assertFalse(res["commands"])
        e.talking = True
        self.assertNotIn("observeMs", self.run_async(e.turn(6, EVENT, "Test")))

    def test_target_guard(self):
        e = self.e
        e.task_model = "sol"
        e.step_lines = ["click 20,30", "click 100,200"]
        self.assertFalse(e.lookahead_ready())
        e.navigation_seen = True
        img = image("red")
        e.shot = (img, (800, 600), (0, 0, 800, 600))
        e.call = AsyncMock(return_value=click((300, 225)))
        e.inspect = AsyncMock(return_value=TARGET)
        async def simulate():
            plan = e.start_lookahead({**MID, "count": 1, "image": img})
            candidate = await e.finish_lookahead(plan, {**EVENT, "image": img})
            self.assertIsNotNone(candidate)
            self.assertIsNotNone(e.planned_target)
            e.inspect.return_value = {**TARGET, "name": "Senden"}
            self.assertFalse((await e.check({"kind": "click", "x": 300, "y": 225}))[0])
            self.assertIsNone(e.navigation_target({"kind": "click"}, {"control": "Document"}))
            e.inspect.return_value = TARGET
            action = candidate[0]["actions"][0]
            self.assertIsNone(await e.verify_click(action, img, {**EVENT, "image": image("blue")}))
        self.run_async(simulate())

    def test_switch(self):
        e = self.e
        e.model = "gemini-live"
        self.assertEqual(e.task_model, "terra")
        e.task_setup()
        self.assertIsNone(e.prev)
        self.assertIsNone(e.pending)
        e.memory.context = lambda: "PRIVATE_HISTORY"
        e.shot = ("synthetic", (800, 600), None)
        e.window_menu = ("Test", [], 0, 0)
        with patch.object(g, "decide", new=AsyncMock(return_value=arrows("down"))) as provider:
            items = e.first_items("Navigation", "test", True)
            self.run_async(e.call(items))
            args = provider.await_args.args
            self.assertNotIn("PRIVATE_HISTORY", args[-1])
            self.assertIn("Navigation", args[-1])
            self.assertEqual(args[-2], e.shot)
        e.model = "terra"
        e.task_setup()
        self.assertFalse(e.gemini_context or e.prev or e.pending)

    def test_tools(self):
        def decode(action):
            return g.decode({"name": "computer", "args": {"actions": [action]}}, 800, 600, [])
        call, _, _ = decode({"type": "click", "x": 500, "y": 1000})
        self.assertEqual(d.to_lines(call["actions"], 800, 600)[0], ["click 400,599"])
        with self.assertRaises(ValueError):
            g.decode({"name": "computer", "args": {"actions": call["actions"] * 5}}, 800, 600, [])
        for action in ({"type": "click", "x": -1, "y": 0}, {"type": "keypress", "keys": ["\n"]},
                       {"type": "run"}, {"type": "click", "x": 500}):
            with self.assertRaises((ValueError, KeyError)):
                decode(action)
        _, _, funcs = g.decode({"name": "request_approval", "args": {"summary": "Test", "action": "senden"}},
                               800, 600, [d.APPROVAL])
        self.assertEqual(funcs[0]["name"], "request_approval")

    def test_missing_key(self):
        with patch.object(g.weiche, "schluessel", return_value=None):
            with self.assertRaisesRegex(d.ProviderError, "Zuruf/Google"):
                self.run_async(g.decide("test", [], None, ""))

    def test_accept(self):
        e = self.e
        async def simulate():
            e.call = AsyncMock(return_value=arrows("up"))
            plan = e.start_lookahead(MID)
            await asyncio.sleep(0)
            self.assertIn("base64,mid", str(e.call.await_args))
            result = await e.finish_lookahead(plan, EVENT)
            reply = await e.turn(2, EVENT, "Test", planned=result)
            self.assertEqual(reply["commands"], ["press up"])
            self.assertEqual(e.call.await_count, 1)
        self.run_async(simulate())

    def test_reject(self):
        e = self.e
        async def simulate():
            for change in ({"lookaheadValid": False}, {"monitor": 2}, {"admin": True},
                           {"results": ["ok", "stale"]}, {"turn": 4}, {"speech": True}, {"mode": True}):
                e.prev, e.pending = "prev", ("prior", [])
                e.notes, e.steer = [], []
                e.call = AsyncMock(return_value=arrows("down"))
                plan = e.start_lookahead(MID)
                if "speech" in change:
                    e.steer.append("nein")
                if "mode" in change:
                    e._mode = "voll"
                self.assertIsNone(await e.finish_lookahead(plan, {**EVENT, **change}))
                self.assertIsNone(e.prev)
            for reply in (arrows("enter"), (None, "OK", []), (None, "", [{"name": "request_approval"}]),
                          ({"call_id": "bad", "actions": [{"type": "click", "x": 1, "y": 2}]}, "", [])):
                e.prev, e.pending, e.notes = "prev", ("prior", []), []
                e.call = AsyncMock(return_value=reply)
                self.assertIsNone(await e.finish_lookahead(e.start_lookahead(MID), EVENT))
        self.run_async(simulate())

    def test_no_speculation(self):
        e = self.e
        for line in ("click 10,20", "hotkey ctrl+c", "type test", "press enter", "scroll 1,0"):
            e.step_lines[-1] = line
            self.assertFalse(e.lookahead_ready())

    @unittest.skipUnless(os.environ.get("ZURUF_TEST_PIPELINE") == "1", "Optionaler EXE-Trockenlauf")
    def test_native(self):
        e = self.e
        e.pending = e.prev = None
        e.extra_args = ["--dry-input", "--fake-screens", "1920x1080"]
        e.fokus_zurueck = AsyncMock()
        e.task_cursor = False
        e.busy = True
        spawn = e.spawn
        events = []

        async def dry(args, env):
            self.assertIn("--dry-input", args)
            self.assertIn("--fake-screens", args)
            return await spawn(args, env)

        async def fake(items):
            e.prev = "response"
            await asyncio.sleep(.2)
            if "Zwischenbild" in str(items):
                return arrows("left")
            return (None, "OK", []) if e.spur else arrows(*(["right"] * 6))

        e.spawn, e.call = dry, fake
        with patch.object(d.guard, "front_app", return_value="Test"), \
                patch.object(d, "engine_log", side_effect=lambda name, **data: events.append((name, data))):
            self.assertEqual(self.run_async(e.run("Test")), "OK")
        self.assertEqual(e.spur, ["press right"] * 6 + ["press left"])
        self.assertTrue(any(k == "lookahead.ende" and v["genutzt"] for k, v in events))

    @unittest.skipUnless(os.environ.get("ZURUF_TEST_PIPELINE") == "1", "Optionaler EXE-Trockenlauf")
    def test_native_mouse_observe(self):
        e = self.e
        e.pending = e.prev = None
        e.extra_args = ["--dry-input", "--fake-screens", "1920x1080"]
        e.fokus_zurueck = AsyncMock()
        e.task_cursor, e.busy = False, True
        e.vorlauf = {"G"}
        e.inspect = AsyncMock(return_value=TARGET)
        spawn, calls = e.spawn, []
        async def dry(args, env):
            self.assertIn("--dry-input", args)
            self.assertIn("--fake-screens", args)
            return await spawn(args, env)

        async def fake(items):
            e.prev = "response"
            calls.append("Zwischenbild" in str(items))
            if len(calls) == 1:
                return click((20, 30))
            if len(calls) == 2:
                return click((100, 200), (150, 300))
            if len(calls) == 3:
                return click((400, 350))
            if len(calls) == 4:
                return {"call_id": "see", "actions": [{"type": "screenshot"}]}, "", []
            return None, "OK", []

        e.spawn, e.call = dry, fake
        with patch.object(d.guard, "front_app", return_value="Test"):
            self.assertEqual(self.run_async(e.run("Test")), "OK")
        self.assertEqual(calls, [False, False, True, False, False])
        self.assertEqual(e.spur, ["click 20,30", "click 100,200", "click 150,300", "click 400,350"])
        logs = [json.loads(line) for p in (d.RUNS / "desktop").glob("run-*.jsonl")
                for line in p.read_text("utf-8").splitlines()]
        self.assertTrue(any(x["event"] == "observe" for x in logs))
        self.assertFalse(any(x.get("input_sent") for x in logs))


if __name__ == "__main__":
    unittest.main()
