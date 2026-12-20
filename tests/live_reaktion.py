"""Realer Engine-Loop, lokaler Erkenner, simuliertes Modell und Test-exe. Keine Eingaben, keine API."""
import asyncio
import time
import threading
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

from live_speech import CLICK, Vor, desktop, wait_for
import abbild
import reaktion
import vorlauf

SCREENSHOT = ({"type": "computer_call", "call_id": "bild", "actions": [{"type": "screenshot"}]}, "", [])
FOCUS = (None, "", [{"type": "function_call", "call_id": "wechsel", "name": "activate_window",
                     "arguments": '{"n":2}'}])


def auswahl():
    fs = (abbild.Fenster(101, 77, "Quelle.exe", "Start", vorne=True),
          abbild.Fenster(202, 77, "Werkbank.exe", "Sommerentwurf", tabs=("Mappe", "Skizzen")))
    ab = SimpleNamespace(_stand=SimpleNamespace(fenster=fs), _text=abbild.Abbild._text)
    text, targets = abbild.Abbild.fensterauswahl(ab, ())
    return text, targets, 101, 42


class Reaktion(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(desktop, "target_pid", return_value=77))
        stack.enter_context(patch.object(desktop, "windows_text", return_value="Testfenster"))
        stack.enter_context(patch.object(desktop.guard, "front_app", return_value="Test"))
        stack.enter_context(patch.object(desktop.guard, "Inspector"))
        self.gui = stack.enter_context(patch.object(desktop, "gui"))
        self.gui.GetForegroundWindow.return_value = 101
        self.gui.GetWindowRect.return_value = (10, 10, 1210, 710)
        self.gui.WindowFromPoint.return_value = 101
        self.gui.IsIconic.return_value = self.gui.IsChild.return_value = False
        self.e = Vor("C,D,F,G,R")
        self.e.cursor = True
        self.e.erkenner = vorlauf.Erkenner(
            fenster=[dict(hwnd=101, pid=77, prozess="olk.exe", sichtbar=True, monitor=1),
                     dict(hwnd=202, pid=77, prozess="ms-teams.exe", sichtbar=True, monitor=1)],
            start=["Outlook", "Teams"], monitore=[(0, 0, 1920, 1080)])
        self.start()

    def tearDown(self):
        e = self.e
        e.stop()
        wait_for(lambda: not e.vor and not e.vor_old and not e.busy and not e.inflight)
        e.close()
        e.thread.join(1)
        if not e.thread.is_alive():
            e.loop.close()
        self.gui.SetForegroundWindow.assert_not_called()
        self.assertFalse(e.overlap)

    def start(self):
        marked = threading.Event()
        self.e.talking = True
        self.e.at(self.e.speech_start)
        self.e.at(marked.set)
        self.assertTrue(marked.wait(1))
        self.assertTrue(wait_for(lambda: self.e.busy or self.e.ort_ready))

    def final(self, text):
        def finish():
            self.e.talking = False
            self.e.speech_end(time.monotonic() - 1.8)
            self.e.on_speech(text)
        self.e.at(finish)

    def test_frueh_aber_keine_eingabe(self):
        e = self.e
        e.script = [CLICK]
        t = time.monotonic()
        e.at(e.on_partial, "Öffne Outlook")
        self.assertTrue(wait_for(lambda: e.vor and e.vor.ready_at))
        self.assertEqual(e.kinds("pointer")[0]["x"], 410)
        self.assertEqual(e.stdin_lines(), [])
        self.assertFalse(e.busy or e.kinds("user"))
        print("Teiltext → Zielbewegung (Übergabe, ms):", round(1000 * (next(
            at for at, k, v in e.log if k == "pointer") - t)))
        self.final("Öffne Outlook.")
        self.assertTrue(wait_for(lambda: e.kinds("agent"), 1.5))
        self.assertEqual(len(e.spawns), 1)
        self.assertEqual(e.kinds("user"), ["Öffne Outlook."])
        self.assertEqual([x["commands"] for x in e.stdin_lines() if x.get("commands")], [["click 10,20"]])

    def test_durchreden_und_korrektur(self):
        e = self.e
        e.script = [CLICK]
        text = "Ich möchte gerne, dass du in Outlook"
        for i in range(10):
            text += " weiter"
            e.at(e.on_partial, text)
            time.sleep(.07)
        self.assertTrue(e.kinds("pointer"))
        self.assertTrue(wait_for(lambda: len(e.calls) == 1))
        text += ", ach nein, in Teams"
        self.gui.WindowFromPoint.return_value = 202
        e.at(e.on_partial, text)
        self.assertTrue(wait_for(lambda: any(p["kind"] == "zurueck" for p in e.kinds("pointer"))))
        self.assertTrue(wait_for(lambda: not e.vor and not e.vor_old))
        self.assertEqual(e.stdin_lines(), [])
        self.assertTrue(wait_for(lambda: len(e.kinds("pointer")) >= 3))
        self.final(text + ", los")
        self.assertTrue(wait_for(lambda: e.kinds("agent")))
        self.assertEqual(e.kinds("user"), [text + ", los"])
        self.assertIn("Teams", e.items_text(1))
        self.assertFalse(any(x.get("commands") for x in e.stdin_lines()))

    def test_weder_raten_noch_diktat_teilen(self):
        e = self.e
        for s in ("Kannst du bitte mal kurz", "Schreib: Öffne Outlook.", "Öffne Outlook bitte nicht."):
            e.at(e.on_partial, s)
            time.sleep(.32)
        self.assertFalse(e.kinds("pointer") or e.calls or e.busy)
        e.speak("Schreib: Öffne Outlook.", True)
        time.sleep(.3)
        self.assertFalse(e.kinds("user") or e.calls)
        self.final("Das ist nur ein Beispiel, los")
        self.assertTrue(wait_for(lambda: e.kinds("agent")))
        self.assertEqual(e.kinds("user"), ["Schreib: Öffne Outlook. Das ist nur ein Beispiel, los"])

    def test_freie_sprache_mit_echtem_bildwechsel_vor_final(self):
        e = self.e
        e.script = [SCREENSHOT, CLICK]
        text = "Die blaue Fläche rechts hätte ich gern"
        e.at(e.on_partial, text)
        self.assertTrue(wait_for(lambda: len(e.calls) == 1))
        e.at(e.on_partial, text + " ganz oben")
        self.assertTrue(wait_for(lambda: e.kinds("pointer")))
        self.assertIn("ganz oben", e.items_text(1))
        self.assertEqual(e.kinds("pointer")[0]["kind"], "move")
        self.assertEqual([x.get("commands") for x in e.stdin_lines()], [[]])
        self.assertFalse(e.busy or e.kinds("user"))
        self.final(text + " ganz oben, ach nein, doch nicht.")
        self.assertTrue(wait_for(lambda: not e.vor_old and not e.vor))
        self.assertFalse(any(x.get("commands") for x in e.stdin_lines()))

    def test_nicht_an_verdeckter_sicherheitspruefung_vorbei(self):
        e = self.e
        e.script = [({**SCREENSHOT[0], "pending_safety_checks": [{"id": "1"}]}, "", [])]
        e.at(e.on_partial, "Die blaue Fläche rechts hätte ich gern")
        self.assertTrue(wait_for(lambda: e.vor and e.vor.ready_at))
        self.assertFalse(e.stdin_lines() or e.card or e.kinds("pointer"))

    def test_neuer_teiltext_in_pause_ersetzt_alten_ohne_eingabe(self):
        e = self.e
        e.script = [CLICK, CLICK]
        e.at(e.on_partial, "Den ersten Eintrag oben")
        self.assertTrue(wait_for(lambda: e.vor and e.vor.ready_at))
        e.at(e.on_partial, "Den ersten Eintrag oben rechts auswählen")
        e.at(e.speech_quiet)
        self.assertTrue(wait_for(lambda: len(e.calls) == 2 and e.vor and e.vor.ready_at))
        self.assertIn("rechts auswählen", e.items_text(1))
        self.assertFalse(e.stdin_lines() or e.busy)
        self.final("Den ersten Eintrag oben rechts auswählen, los")
        self.assertTrue(wait_for(lambda: e.kinds("agent")))
        self.assertEqual(len(e.kinds("user")), 1)
        self.assertFalse(any(x.get("commands") for x in e.stdin_lines()))

    def test_fensterziel_erst_nach_final_und_im_trockenlauf_nie_aktivieren(self):
        e = self.e
        e.script = [FOCUS]
        e.window_choices = lambda layout: auswahl()
        self.gui.WindowFromPoint.return_value = 202
        text = "Zurück zu meinem Sommerentwurf bitte"
        e.at(e.on_partial, text)
        self.assertTrue(wait_for(lambda: any("Werkbank" in v for v in e.kinds("vorschau"))))
        self.assertIn("Fenster 2: Sommerentwurf", e.items_text())
        self.assertTrue(wait_for(lambda: e.kinds("pointer")))
        self.assertEqual(e.kinds("pointer")[0]["kind"], "move")
        self.assertFalse(e.stdin_lines() or e.kinds("user"))
        self.final(text + ".")
        self.assertTrue(wait_for(lambda: e.kinds("agent"), 1))
        self.assertIn("Testbetrieb", e.kinds("agent")[-1])
        self.assertEqual(len(e.calls), 1)

    def test_keine_eingabe_gleichzeitig_mit_fensterwechsel(self):
        e = self.e
        e.script = [(CLICK[0], "", FOCUS[2])]
        e.window_choices = lambda layout: auswahl()
        self.final("Zurück zu meinem Sommerentwurf, los")
        self.assertTrue(wait_for(lambda: e.kinds("agent")))
        self.assertIn("nicht zusammen", e.kinds("agent")[-1])
        self.assertFalse(any(x.get("commands") for x in e.stdin_lines()))

    def test_nach_bild_weiter_mit_aktueller_fensterliste(self):
        e = self.e
        e.script = [SCREENSHOT, FOCUS]
        e.window_choices = lambda layout: auswahl()
        self.final("Zurück zu meinem Sommerentwurf, los")
        self.assertTrue(wait_for(lambda: e.kinds("agent")))
        self.assertIn("Fenster 2: Sommerentwurf", e.items_text(1))
        self.assertIn("Testbetrieb", e.kinds("agent")[-1])

    def test_keine_zweite_pause_nach_verbrauchten_vorlaeufen(self):
        e = self.e
        e.vor_count = desktop.VOR_MAX
        self.final("Zum dritten Bereich rechts oben")
        self.assertTrue(wait_for(lambda: e.kinds("user"), .8))
        self.assertEqual(len(e.kinds("user")), 1)

    def test_denkpause_im_diktat_bleibt_erhalten(self):
        e = self.e
        text = "Schreib bitte als Überschrift den heutigen Stand."
        self.final(text)
        time.sleep(.55)
        self.assertFalse(e.kinds("user") or e.stdin_lines())
        self.start()
        self.final("Und darunter die Planung, los")
        self.assertTrue(wait_for(lambda: e.kinds("agent")))
        self.assertEqual(e.kinds("user"), [text + " Und darunter die Planung, los"])

    def test_fensterbindung_nur_im_simulierten_windows(self):
        e = self.e
        menu = auswahl()
        async def pruefen():
            e.busy, e.talking = True, False
            e.proc = SimpleNamespace(returncode=None)
            e.extra_args = []
            try:
                with patch.object(desktop, "gui") as g, patch.object(desktop, "keys_down", return_value=False), \
                        patch.object(desktop.win32api, "GetLastInputInfo", return_value=42) as last:
                    g.GetForegroundWindow.return_value = 101
                    g.GetWindowText.return_value = "Sommerentwurf"
                    g.IsIconic.return_value = False
                    for raw in ('{"n":0}', '{"n":202}', '{"n":true}', '[]', 'invalid'):
                        self.assertEqual((await e.activate_window(menu, raw))["action"], "done")
                    last.return_value = 43
                    await e.activate_window(menu, '{"n":2}')
                    last.return_value = 42
                    g.GetWindowText.return_value = "Geändert"
                    await e.activate_window(menu, '{"n":2}')
                    g.GetWindowText.return_value = "Sommerentwurf"
                    e.talking = True
                    await e.activate_window(menu, '{"n":2}')
                    e.talking = False
                    g.SetForegroundWindow.assert_not_called()
                    g.SetForegroundWindow.side_effect = lambda h: setattr(g.GetForegroundWindow, "return_value", h)
                    result = await e.activate_window(menu, '{"n":2}')
                    self.assertEqual(result, {"action": "view", "commands": []})
                    g.SetForegroundWindow.assert_called_once_with(202)
                    self.assertIsNone(e.prev)
            finally:
                e.busy, e.proc, e.extra_args = False, None, ["--dry-input"]
        asyncio.run_coroutine_threadsafe(pruefen(), e.loop).result(3)

    def test_stopp_verwirft_auch_spaetes_final(self):
        e = self.e
        e.at(e.on_partial, "Öffne Outlook")
        self.assertTrue(wait_for(lambda: e.vor and e.vor.ready_at))
        e.stop()
        self.assertTrue(wait_for(lambda: not e.vor and not e.vor_old))
        self.final("Öffne Outlook.")
        time.sleep(.35)
        self.assertFalse(e.kinds("user") or e.stdin_lines() or e.heard)

    def test_weiterreden_waehrend_modellantwort(self):
        e = self.e
        e.delay = .35
        e.script = [CLICK]
        self.final("Öffne Paint.")
        self.assertTrue(wait_for(lambda: e.busy and e.calls, 1))
        self.start()
        time.sleep(.5)
        self.assertFalse(any(x.get("commands") for x in e.stdin_lines()))
        self.final("Ach nein, lieber Teams.")
        self.assertTrue(wait_for(lambda: e.kinds("agent")))
        self.assertIn("lieber Teams", e.items_text(1))
        self.assertEqual(e.kinds("user"), ["Öffne Paint."])
        self.assertFalse(any(x.get("commands") for x in e.stdin_lines()))

    def test_nur_eindeutige_navigation(self):
        e = self.e
        for s in ("Öffne Paint", "Zeig mir den Explorer.", "Starte Teams!", "Wechsle zu Outlook",
                  "Mach mal den Explorer auf.", "Zeig mir auf dem linken Bildschirm den Explorer."):
            self.assertTrue(reaktion.navigation(s, e.erkenner.text(s, True)), s)
        for s in ("Öffne Paint und", "Öffne Outlook doch nicht.", "Öffne Peint", "Öffne Outlook?",
                  "Ich möchte, dass du in Outlook", "Schreib: Öffne Teams", "Öffne Outlook, ach nein, Teams"):
            self.assertFalse(reaktion.navigation(s, e.erkenner.text(s, True)), s)
        self.gui.WindowFromPoint.return_value = 909
        ort = e.erkenner.text("Öffne Outlook", True)
        self.assertIsNone(reaktion.fensterpunkt(ort, self.gui, desktop.target_pid))

    def test_suche_nur_mit_vollstaendigem_auftrag(self):
        e = self.e
        text = "Ich möchte gerne, dass du in Outlook die letzte Mail von Jana suchst."
        for s in (text[:-1], "Suche in Outlook und schick mir die Mail.", "Suche in Outlook: Öffne Teams.",
                  "Suche in Outlook, ach nein, in Teams.", "Schreib: Suche in Outlook."):
            self.assertFalse(reaktion.zielsuche(s, e.erkenner.text(s, True)), s)
        self.final(text)
        self.assertTrue(wait_for(lambda: e.kinds("user"), .5))

    def test_widerruf_vor_und_nach_der_freigabe(self):
        e = self.e
        e.script = [CLICK, CLICK]
        e.at(e.on_partial, "Öffne Outlook.")
        self.assertTrue(wait_for(lambda: e.vor and e.vor.ready_at))
        self.final("Öffne Outlook. Bitte doch nicht.")
        self.assertTrue(wait_for(lambda: e.kinds("toast") and not e.vor_old))
        self.assertFalse(e.kinds("user") or e.heard or e.stdin_lines())
        self.start()
        e.delay = .4
        self.final("Öffne Paint.")
        self.assertTrue(wait_for(lambda: e.busy and len(e.calls) == 2))
        self.start()
        self.final("Bitte doch nicht.")
        self.assertTrue(wait_for(lambda: e.kinds("agent")))
        self.assertFalse(any(x.get("commands") for x in e.stdin_lines()))
        self.assertEqual(len(e.calls), 2)


if __name__ == "__main__":
    unittest.main()
