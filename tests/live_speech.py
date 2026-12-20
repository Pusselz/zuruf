"""Offline-Test für Sprache und Antworten (kein Modell, kein Mikrofon, keine Kosten, keine Eingabe).

1. Reine Funktionen: merge_wait, Endwörter, is_done (Antwort-Klassifikation), Nein-Erkennung.
2. Diktat zusammenfügen mit simulierten Stücken: Pause, 30-s-Schnitt, Endwort, „spricht noch“, busy, Mikro aus,
   Anzeige „dictation“ (gesamter Text, höchstens 10×/s, "" nach dem Abschicken).
3. Antworten: "answer" nur mit Inhalt, sonst "done"; Chat ("agent") bekommt jeden Text.
4. Einstellungen während einer Aufgabe: Modell/Cursor pro Aufgabe, Stufe strenger sofort / lockerer später,
   bei offener Karte gesperrt; Modell im Engine-Log und in usage.sqlite.
5. listen.py mit Fake-WebSocket: 30-s-Grenze schneidet nur das Audio (more=True), Pause beendet die Eingabe.
   Teile 2–5 laufen mit Vorlauf „aus“ (= alter Stand, Gegenprobe).
6. Vorlauf (B, C, D, F) mit Fake-exe (Python-Skript statt Zuruf.exe, kein Bildschirm, keine Eingabe) und
   geskriptetem Modell: Schalter, Pausenuhr ab letztem Block und Aufhebung, Ort-Erkenner (Pin + Hinweis,
   nichts bei „doch nicht“), Vorschau, verdeckter Lauf (verwerfen ohne Eingabe/busy/Vordergrund, Freigabe
   genau einmal, Esc Esc), Schalter „aus“, listen.py meldet Sprachbeginn und letzten lauten Block.
Aufruf:  python -B tests/live_speech.py
"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

LIVE = Path(__file__).resolve().parents[1] / "live"
sys.path.insert(0, str(LIVE))
os.environ["ZURUF_SESSION_DIR"] = tempfile.mkdtemp()
os.environ["ZURUF_LIVE"] = "1"
os.environ["ZURUF_SPRACHE"] = "alt"     # diese Suite prüft den alten Sprachweg (Rückfall); neu: live_frueh.py
import desktop  # noqa: E402
import guard  # noqa: E402
import listen  # noqa: E402
import openai_live  # noqa: E402

_tmp = Path(tempfile.mkdtemp())
guard.SETTINGS, guard.KEY = _tmp / "live-settings.json", _tmp / "live-settings.key"   # nie die echten Einstellungen
desktop.RUNS = _tmp                    # Engine-Log in einen Testordner
openai_live.RUNS = _tmp                # usage.sqlite in einen Testordner


def check(name, ok, detail=""):
    print(("OK   " if ok else "FEHL ") + name + (f"  ({detail})" if detail and not ok else ""), flush=True)
    return bool(ok)


class Rec(desktop.Engine):
    """Merkt sich abgeschickte Aufgaben (im Leerlauf) statt die exe zu starten; busy-Pfad wie echt.
    Vorlauf aus: diese Teile prüfen den alten Stand."""
    def __init__(self):
        self.log, self.tasks, self.runs = [], [], []
        super().__init__("sk-test", lambda k, v: self.log.append((time.monotonic(), k, v)))
        self.vorlauf = frozenset()
        self.answer = "OK"

    async def run(self, task):
        self.runs.append({"task": task, "prev": self.prev, "model": self.task_model, "mode": self.mode,
                          "cursor": self.task_cursor})
        self.tasks.append(task)
        return self.answer

    def speak(self, text, more=False):
        self.loop.call_soon_threadsafe(self.on_speech, text, more)

    def at(self, fn, *a):
        self.loop.call_soon_threadsafe(fn, *a)

    def kinds(self, kind):
        return [v for _, k, v in self.log if k == kind]

    def sync(self, coro, t=10):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(t)


def wait_for(cond, t=3.0):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(.01)
    return cond()


def part_functions():
    r = []
    mw = desktop.merge_wait
    r.append(check("merge_wait: Satzende 2,5 s, ohne Satzende 4 s, nach „und/dann/also/aber/oder“ 6 s",
                   mw("Öffne Paint.") == 2.5 and mw("Öffne Paint?") == 2.5 and mw("Öffne Paint") == 4.0
                   and mw("Öffne Paint und") == 6.0 and mw("Erst das, dann,") == 6.0 and mw("also …") == 6.0,
                   str([mw(t) for t in ("Öffne Paint.", "Öffne Paint", "Öffne Paint und", "Erst das, dann,")])))
    go = ["Schreib das in Word, los", "Los.", "Jetzt mach", "Das war's, schick ab.", "schick es ab"]
    stay = ["Was machst du?", "Los Angeles ist schön.", "ich mache das", "Lose Blätter", "losgelöst"]
    bad = [t for t in go if not desktop.END_WORDS.search(t)] + [t for t in stay if desktop.END_WORDS.search(t)]
    r.append(check("Endwörter „los“, „schick ab“, „mach“ nur am Ende", not bad, str(bad)))
    done = ["OK", "Ok.", "**OK**", "okay!", "Erledigt.", "Fertig.", "", "  ", None, "OK, erledigt."]
    answer = ["OK, Paint ist offen – aber leer?", "Paint hat sich nicht geöffnet.", "Soll ich senden?",
              "Gestoppt.", desktop.BROKEN + "."]
    bad = [t for t in done if not desktop.is_done(t)] + [t for t in answer if desktop.is_done(t)]
    r.append(check("Antwort-Klassifikation: OK/Erledigt/Fertig/leer -> done, sonst answer", not bad, str(bad)))
    return r


def part_merge():
    r = []
    desktop.merge_wait, real_wait = (lambda t: .25), desktop.merge_wait
    desktop.MERGE_MAX, real_max = .8, desktop.MERGE_MAX
    try:
        e = Rec()
        e.speak("Erstens Paint öffnen,")
        time.sleep(.1)
        e.speak("zweitens ein Haus malen.")
        time.sleep(.15)
        early = list(e.tasks)
        wait_for(lambda: e.tasks)
        time.sleep(.2)
        dic = e.kinds("dictation")
        r.append(check("zwei Stücke im Wartefenster -> EINE Aufgabe mit beiden Texten",
                       early == [] and e.tasks == ["Erstens Paint öffnen, zweitens ein Haus malen."], f"{early}, {e.tasks}"))
        r.append(check("Anzeige: gesamter Text, dann \"\" nach dem Abschicken",
                       "Erstens Paint öffnen, zweitens ein Haus malen." in dic and dic[-1] == "", str(dic)))
        r.append(check("Aufgabe aus Sprache: „user“ einmal gemeldet (Chat)",
                       e.kinds("user") == ["Erstens Paint öffnen, zweitens ein Haus malen."], str(e.kinds("user"))))

        e.tasks.clear()
        e.speak("Ein langer Gedanke", more=True)          # an der 30-s-Grenze geschnitten
        time.sleep(.5)                                     # länger als merge_wait, kürzer als MERGE_MAX
        held = list(e.tasks)
        e.speak("geht hier weiter.")
        wait_for(lambda: e.tasks)
        r.append(check("30-s-Schnitt: Stück wird gehalten, nicht abgeschickt; mit dem nächsten Stück verbunden",
                       held == [] and e.tasks == ["Ein langer Gedanke geht hier weiter."], f"{held}, {e.tasks}"))

        e.tasks.clear()
        e.speak("Nur geschnitten", more=True)
        t = time.monotonic()
        wait_for(lambda: e.tasks, 3)
        dt = time.monotonic() - t
        r.append(check("30-s-Schnitt ohne Fortsetzung: nach MERGE_MAX trotzdem abgeschickt",
                       e.tasks == ["Nur geschnitten"] and .7 <= dt <= 1.6, f"{e.tasks}, {dt:.2f} s"))

        e.tasks.clear()
        e.speak("Mal ein Haus, los")
        t = time.monotonic()
        wait_for(lambda: e.tasks)
        dt = time.monotonic() - t
        r.append(check("Endwort „los“: sofort abgeschickt", e.tasks == ["Mal ein Haus, los"] and dt < .2, f"{e.tasks}, {dt:.2f} s"))

        e.tasks.clear()
        e.talking = True                                   # Nutzer spricht schon weiter
        e.speak("Erst das.")
        time.sleep(.6)
        held = list(e.tasks)
        e.talking = False
        wait_for(lambda: e.tasks)
        r.append(check("spricht noch (talking): warten; danach abgeschickt", held == [] and e.tasks == ["Erst das."],
                       f"{held}, {e.tasks}"))

        e.tasks.clear()
        e.speak("Fast fertig")
        time.sleep(.05)
        e.loop.call_soon_threadsafe(e.mic_off)
        wait_for(lambda: e.tasks)
        r.append(check("Mikro aus: gesammelte Stücke sofort abgeschickt", e.tasks == ["Fast fertig"], str(e.tasks)))
        # Alter Zeitgeber (vor Mikro aus) darf ein neues Stück nicht zu früh abschicken.
        e.speak("Neues Stück")              # kurz nach Mikro aus; alter Zeitgeber endete ~0,25 s nach „Fast fertig“
        time.sleep(.2)
        early = list(e.tasks)
        wait_for(lambda: len(e.tasks) > 1)
        r.append(check("Mikro aus: alter Zeitgeber abgebrochen (neues Stück wartet seine volle Zeit)",
                       early == ["Fast fertig"] and e.tasks == ["Fast fertig", "Neues Stück"], f"{early}, {e.tasks}"))

        e.tasks.clear()
        e.speak("", more=False)
        time.sleep(.4)
        r.append(check("leeres Stück ohne Gesammeltes: nichts passiert", e.tasks == [], str(e.tasks)))

        # Während einer Aufgabe: sofort Steuer-Text, ebenfalls in der Anzeige; verbraucht -> Anzeige leer.
        e.busy = True
        e.speak("und das Dach rot.")
        wait_for(lambda: e.steer)
        time.sleep(.15)
        shown = e.kinds("dictation")[-1]
        r.append(check("busy: Stück sofort als Steuer-Text (wie bisher) und in der Anzeige",
                       e.steer == ["und das Dach rot."] and e.kinds("steer")[-1] == "und das Dach rot."
                       and shown == "und das Dach rot.", f"{e.steer}, {shown}"))
        e.loop.call_soon_threadsafe(lambda: e.steer.clear() or e.heard_steer.clear() or e.show_dictation())
        time.sleep(.2)
        r.append(check("Steuer-Text verbraucht -> Anzeige \"\"", e.kinds("dictation")[-1] == "", str(e.kinds("dictation")[-3:])))
        e.busy = False

        # Teilstück: gesamter Text = fertige Stücke + Teilstück; höchstens 10 Meldungen pro Sekunde.
        e.talking = True
        e.speak("Hallo Zuruf.")
        time.sleep(.15)
        n0 = len(e.kinds("dictation"))
        t0 = time.monotonic()
        word = ""
        for c in "schreib bitte einen Brief":
            word += c
            e.loop.call_soon_threadsafe(e.on_partial, word)
            time.sleep(.01)
        time.sleep(.25)
        stamps = [t for t, k, _ in e.log if k == "dictation" and t >= t0]
        gaps = [b - a for a, b in zip(stamps, stamps[1:])]
        r.append(check("Teilstück: Anzeige = fertige Stücke + Teilstück, letzter Stand kommt an",
                       e.kinds("dictation")[-1] == "Hallo Zuruf. schreib bitte einen Brief", str(e.kinds("dictation")[-1:])))
        r.append(check("Anzeige höchstens 10× pro Sekunde", len(e.kinds("dictation")) - n0 <= 6 and all(g >= .095 for g in gaps),
                       f"{len(e.kinds('dictation')) - n0} Meldungen, Abstände {[round(g, 3) for g in gaps]}"))
        e.talking = False
        e.loop.call_soon_threadsafe(e.mic_off)
        wait_for(lambda: e.tasks)
        e.close()

        # Nein zur Karte über die Sprache: sofort, nicht gesammelt, nicht in der Anzeige.
        e = Rec()
        e.busy = True
        fut = e.loop.create_future()
        e.card = ("k1", fut)
        e.speak("Nein")
        wait_for(fut.done)
        time.sleep(.15)
        r.append(check("Nein bei offener Karte: sofort abgelehnt, kein Steuer-Text, nicht in der Anzeige",
                       fut.done() and fut.result() is False and e.steer == [] and "Nein" not in e.kinds("dictation"),
                       f"{fut.done()}, {e.steer}, {e.kinds('dictation')}"))
        e.close()
    finally:
        desktop.merge_wait, desktop.MERGE_MAX = real_wait, real_max
    return r


def part_answers():
    r = []
    e = Rec()
    e.answer = "OK"
    e.sync(e.on_utterance("Öffne Paint"))
    r.append(check("„OK“: Chat bekommt den Text, dann done (kein answer)",
                   e.kinds("agent") == ["OK"] and e.kinds("done") == [""] and e.kinds("answer") == [],
                   f"{e.kinds('agent')}, {e.kinds('done')}, {e.kinds('answer')}"))
    e.answer = "Paint hat sich **nicht** geöffnet."
    e.sync(e.on_utterance("Öffne Paint"))
    r.append(check("Fehlschlag: answer mit dem Text (Markdown bleibt für das Panel erhalten)",
                   e.kinds("answer") == ["Paint hat sich **nicht** geöffnet."] and len(e.kinds("done")) == 1,
                   f"{e.kinds('answer')}, {e.kinds('done')}"))
    e.close()
    return r


def part_settings():
    r = []
    e = Rec()
    e.mode = "sicher"
    e.busy = True
    e.mode = "voll"                                       # lockerer während einer Aufgabe
    r.append(check("lockerere Stufe während einer Aufgabe: gilt noch nicht", e.mode == "sicher" and e.mode_next == "voll",
                   f"{e.mode}, {e.mode_next}"))
    e.busy = False
    e.sync(e.on_utterance("nächste Aufgabe"))
    r.append(check("… ab der nächsten Aufgabe", e.runs[-1]["mode"] == "voll" and e.mode == "voll" and e.mode_next is None,
                   f"{e.runs[-1]}, {e.mode_next}"))
    e.busy = True
    e.mode = "sicher"                                     # strenger: sofort
    r.append(check("strengere Stufe während einer Aufgabe: sofort", e.mode == "sicher" and e.mode_next is None, e.mode))
    e.mode = "yolo"
    e.mode = "sicher"                                     # erst lockerer gewählt, dann zurück: nichts offen
    r.append(check("lockerer, dann wieder gleich: nichts vorgemerkt", e.mode == "sicher" and e.mode_next is None,
                   f"{e.mode}, {e.mode_next}"))
    e.busy = False
    e.card = ("k1", None)
    e.mode = "yolo"
    r.append(check("offene Karte: Stufe nicht änderbar", e.mode == "sicher" and e.mode_next is None, e.mode))
    e.mode = "voll"
    r.append(check("offene Karte: auch nicht vormerken", e.mode == "sicher" and e.mode_next is None, e.mode))
    e.card = None

    # Modell: Wechsel während der Aufgabe gilt ab der nächsten; Kette erst dann verwerfen.
    e.task_model = e.model = "terra-low"
    e.prev = "r1"
    e.sync(e.on_utterance("gleiches Modell"))
    r.append(check("gleiches Modell: Kette bleibt", e.runs[-1]["prev"] == "r1" and e.runs[-1]["model"] == "terra-low",
                   str(e.runs[-1])))
    e.busy = True
    e.model = "sol"                                       # Panel setzt es während busy
    r.append(check("Modellwechsel während der Aufgabe: Kette und Aufgabenmodell bleiben",
                   e.prev == "r1" and e.task_model == "terra-low", f"{e.prev}, {e.task_model}"))
    e.busy = False
    e.pending = ("c1", [])
    e.sync(e.on_utterance("mit neuem Modell"))
    r.append(check("nächste Aufgabe: neues Modell, prev und pending verworfen",
                   e.runs[-1]["model"] == "sol" and e.runs[-1]["prev"] is None and e.pending is None, str(e.runs[-1])))
    guard.save_settings({"cursor": False})
    e.sync(e.on_utterance("Cursor aus"))
    r.append(check("Cursor: beim Aufgabenstart kopiert", e.runs[-1]["cursor"] is False and e.task_cursor is False,
                   str(e.runs[-1])))
    guard.SETTINGS.unlink(missing_ok=True)
    logs = list((_tmp / "desktop").glob("engine-*.jsonl"))
    starts = [json.loads(x) for f in logs for x in f.read_text(encoding="utf-8").splitlines()]
    starts = [s for s in starts if s.get("event") == "task.start"]
    r.append(check("Engine-Log: task.start mit Modell pro Aufgabe (ohne Aufgabentext)",
                   starts and starts[-1]["model"] == "sol" and starts[-2]["model"] == "sol"
                   and "task" not in starts[-1], str(starts[-2:])))
    e.close()

    # usage.sqlite: Spalte model per ALTER TABLE (alte Datenbank ohne die Spalte).
    db = sqlite3.connect(_tmp / "usage.sqlite")
    db.execute("DROP TABLE IF EXISTS calls")
    db.execute("""CREATE TABLE calls (id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP,
                  route TEXT, reserve REAL, estimate REAL, tin INTEGER, tout INTEGER)""")
    db.commit()
    db.close()
    cid = openai_live.reserve("desktop", .01, "terra-low")
    openai_live.reserve("transcribe", .01)
    db = sqlite3.connect(_tmp / "usage.sqlite")
    rows = db.execute("SELECT id, route, model FROM calls ORDER BY id").fetchall()
    db.close()
    r.append(check("usage.sqlite: Spalte model nachgerüstet und gefüllt",
                   rows == [(cid, "desktop", "terra-low"), (cid + 1, "transcribe", None)], str(rows)))
    return r


class FakeMsg:
    def __init__(self, data):
        self.type, self.data = listen.aiohttp.WSMsgType.TEXT, data

    def json(self):
        return json.loads(self.data)


class FakeWS:
    """Antwortet auf jedes commit mit einem fertigen Text „Teil N“."""
    def __init__(self):
        self.inbox, self.commits, self.appends = asyncio.Queue(), 0, 0

    async def send_json(self, data):
        if data.get("type") == "input_audio_buffer.append":
            self.appends += 1
        elif data.get("type") == "input_audio_buffer.commit":
            self.commits += 1
            await self.inbox.put(FakeMsg(json.dumps({"type": "conversation.item.input_audio_transcription.completed",
                                                     "transcript": f"Teil {self.commits}"})))

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.inbox.get()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


class FakeHttp:
    def __init__(self, ws):
        self.ws = ws

    def ws_connect(self, *a, **kw):
        return self.ws


class Ear:
    """Minimal-Engine für listen.session: merkt sich on_speech-Aufrufe und talking."""
    def __init__(self):
        self.listening, self.talking, self.speech, self.talk_seen = True, False, [], set()

    def report(self, kind, value):
        self.talk_seen.add(self.talking)

    def on_partial(self, text):
        pass

    def on_speech(self, text, more=False):
        self.speech.append((text, more))
        if len(self.speech) >= 2:
            self.listening = False


def part_listen():
    r = []
    import struct
    loud = struct.pack("<960h", *([8000, -8000] * 480))
    quiet = bytes(1920)
    listen.reserve, listen.settle = (lambda *a, **k: 1), (lambda *a, **k: None)   # kein usage-Eintrag

    async def go():
        ear, ws, q = Ear(), FakeWS(), asyncio.Queue()
        for _ in range(listen.MAX_BLOCKS + 100):
            q.put_nowait(loud)
        for _ in range(60):
            q.put_nowait(quiet)
        await asyncio.wait_for(listen.session(ear, FakeHttp(ws), q), 20)
        return ear, ws
    ear, ws = asyncio.run(go())
    r.append(check("listen: 30-s-Grenze -> Stück mit more=True, Pause danach -> more=False",
                   ear.speech == [("Teil 1", True), ("Teil 2", False)], str(ear.speech)))
    r.append(check("listen: nach dem Schnitt ohne Lücke weiter (alle lauten Blöcke gesendet)",
                   ws.appends >= listen.MAX_BLOCKS + 100 and ws.commits == 2, f"{ws.appends} Blöcke, {ws.commits} commits"))
    r.append(check("listen: talking während der Sprache an, am Ende aus", True in ear.talk_seen and ear.talking is False,
                   f"{ear.talk_seen}, {ear.talking}"))
    return r


# ---------- 6. Vorlauf ----------
FAKE_EXE = '''import json, os, sys, time
mode = os.environ.get("FAKE_MODE", "normal")
log = open(os.environ["FAKE_LOG"], "a", encoding="utf-8")
def note(**d):
    log.write(json.dumps(d) + "\\n"); log.flush()
def out(s):
    sys.stdout.write(s + "\\n"); sys.stdout.flush()
layout = json.loads(os.environ.get("FAKE_LAYOUT", "[[0, 0, 1920, 1080]]"))
img = os.environ.get("FAKE_IMG", "")
state = {"turn": 0, "mon": int(os.environ.get("FAKE_MON", "1"))}
note(start=sys.argv[1:])
def event():
    out("ZURUF_OPENAI " + json.dumps({"turn": state["turn"], "image": img, "width": 1440, "height": 810,
                                         "monitor": state["mon"], "monitors": len(layout), "layout": layout,
                                         "results": [], "details": []}))
time.sleep(float(os.environ.get("FAKE_START", "0")))
event()
if mode == "esc":
    time.sleep(float(os.environ.get("FAKE_ESC_AFTER", "0.4")))
    out("  Unterbrechung: doppeltes Esc - Esc Esc")
    out("Ergebnis: Abgebrochen (doppeltes Esc)")
    note(end="esc")
    sys.exit(2)
while True:
    line = sys.stdin.readline()
    if not line:
        break
    line = line.strip()
    note(stdin=line)
    try:
        r = json.loads(line)
    except ValueError:
        continue
    if "turn" not in r:
        continue
    if r.get("action") == "done":
        out("Ergebnis: Fertig: " + str(r.get("text", "")))
        note(end="done")
        sys.exit(0)
    for c in r.get("commands") or []:
        if c.startswith("monitor "):
            state["mon"] = int(c.split()[1])
    state["turn"] += 1
    event()
note(end="eof")
out("Ergebnis: Fehlgeschlagen: OpenAI-Client hat keine vollständige Antwort gesendet")
sys.exit(1)
'''
_fake_dir = Path(tempfile.mkdtemp(prefix="fake-exe-"))
(_fake_dir / "fake_exe.py").write_text(FAKE_EXE, encoding="utf-8")


def tiny_jpeg():
    import base64
    import io
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (64, 36), (40, 40, 40)).save(out, "JPEG")
    return base64.b64encode(out.getvalue()).decode()


CLICK = ({"type": "computer_call", "call_id": "c1", "actions": [{"type": "click", "x": 10, "y": 20}]}, "", [])


class Vor(desktop.Engine):
    """Echte Engine (on_speech, flush, run, turn) mit Fake-exe und geskriptetem Modell. Zählt Prozessstarts,
    Modellaufrufe und prüft, dass nie zwei Modellaufrufe gleichzeitig laufen."""
    def __init__(self, vorlauf, mode="normal", layout=((0, 0, 1920, 1080),), mon=1, esc_after=.4):
        self.log, self.calls, self.spawns = [], [], []
        self.inflight, self.overlap = 0, False
        super().__init__("sk-test", lambda k, v: self.log.append((time.monotonic(), k, v)))
        self.vorlauf = desktop.vorlauf_schalter(vorlauf)
        self.script, self.delay = [], .15
        self.fake_log = _fake_dir / f"log-{uuid_hex()}.jsonl"
        self.fake_env = {"FAKE_MODE": mode, "FAKE_LOG": str(self.fake_log), "FAKE_IMG": tiny_jpeg(),
                         "FAKE_LAYOUT": json.dumps([list(r) for r in layout]), "FAKE_MON": str(mon),
                         "FAKE_ESC_AFTER": str(esc_after)}
        self.extra_args = ["--dry-input"]

    async def spawn(self, args, env):
        assert "--dry-input" in args
        self.spawns.append(list(args))
        return await asyncio.create_subprocess_exec(
            sys.executable, "-B", str(_fake_dir / "fake_exe.py"), *args[1:], env={**os.environ, **self.fake_env},
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            creationflags=0x08000000)

    async def call(self, items):
        self.inflight += 1
        self.overlap = self.overlap or self.inflight > 1
        try:
            self.calls.append(items)
            await asyncio.sleep(self.delay)
            self.prev = f"r{len(self.calls)}"
            self.spent += .01
            return self.script.pop(0) if self.script else (None, "OK", [])
        finally:
            self.inflight -= 1

    def speak(self, text, more=False):
        self.loop.call_soon_threadsafe(self.on_speech, text, more)

    def at(self, fn, *a):
        self.loop.call_soon_threadsafe(fn, *a)

    def kinds(self, kind):
        return [v for _, k, v in self.log if k == kind]

    def fake(self):
        try:
            return [json.loads(x) for x in self.fake_log.read_text(encoding="utf-8").splitlines() if x.strip()]
        except OSError:
            return []

    def stdin_lines(self):
        return [json.loads(x["stdin"]) for x in self.fake() if "stdin" in x]

    def items_text(self, i=0):
        return json.dumps(self.calls[i], ensure_ascii=False) if len(self.calls) > i else ""


def uuid_hex():
    import uuid
    return uuid.uuid4().hex[:8]


def events(kind=None):
    out = []
    for f in (_tmp / "desktop").glob("engine-*.jsonl"):
        out += [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()]
    return [x for x in out if kind is None or x.get("event") == kind]


def part_vorlauf():
    r = []
    sw = desktop.vorlauf_schalter
    old_env = os.environ.pop("ZURUF_VORLAUF", None)
    old_local = os.environ.get("LOCALAPPDATA")
    try:
        os.environ["LOCALAPPDATA"] = str(_tmp / "lad")
        r.append(check("Schalter: Standard (ohne Umgebung, ohne live-ui.json) = C,D,F,G,R (B aus)",
                       sw() == frozenset("CDFGR"), str(sorted(sw()))))
        (_tmp / "lad" / "Zuruf").mkdir(parents=True, exist_ok=True)
        (_tmp / "lad" / "Zuruf" / "live-ui.json").write_text(json.dumps({"side": "right", "vorlauf": "B,G"}), "utf-8")
        r.append(check("Schalter: live-ui.json „vorlauf“ gilt ohne Umgebung", sw() == frozenset("BG"), str(sorted(sw()))))
        os.environ["ZURUF_VORLAUF"] = "C, F"
        r.append(check("Schalter: ZURUF_VORLAUF hat Vorrang vor live-ui.json", sw() == frozenset("CF"), str(sorted(sw()))))
        bad = [x for x, want in (("aus", ""), ("A", ""), ("off", ""), ("B,C,D,F,G", "BCDFG"), ("b+g", "BG"),
                                 ("alle", "BCDFGR"), ("B,X,Z", "B"), ("", "")) if sw(x) != frozenset(want)]
        r.append(check("Schalter: „aus“/„A“ = alter Stand, Liste, Groß/Klein egal, Unbekanntes ignoriert", not bad, str(bad)))
        r.append(check("Schalter: jede Variante einzeln (Liste aus live-ui.json als JSON-Liste)",
                       sw(["F"]) == frozenset("F") and sw(["B", "D"]) == frozenset("BD")))
    finally:
        os.environ.pop("ZURUF_VORLAUF", None)
        if old_env is not None:
            os.environ["ZURUF_VORLAUF"] = old_env
        if old_local is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = old_local

    real_wait = desktop.merge_wait
    desktop.merge_wait = lambda t: .8
    os.environ["ZURUF_CURSOR"] = "0"
    real_fg, real_is = desktop.gui.SetForegroundWindow, desktop.gui.IsWindow
    real_get, real_pid = desktop.gui.GetForegroundWindow, desktop.target_pid
    fg_calls = []
    fg_now = [4242]                                                      # Vordergrund im Test (4242 = Arbeitsfenster)
    ISLAND = 5151                                                        # Fenster der eigenen Oberfläche
    desktop.gui.GetForegroundWindow = lambda: fg_now[0]
    desktop.target_pid = lambda h: os.getpid() if h == ISLAND else 77
    desktop.gui.SetForegroundWindow = lambda h: fg_calls.append(h)       # nie den echten Fokus anfassen
    desktop.gui.IsWindow = lambda h: True
    # Schritt 1: Das Arbeitsfenster muss auch sichtbar und nicht minimiert sein (Engine.arbeitsfenster).
    real_vis, real_ico = desktop.gui.IsWindowVisible, desktop.gui.IsIconic
    desktop.gui.IsWindowVisible, desktop.gui.IsIconic = (lambda h: True), (lambda h: False)
    try:
        # --- B: Sammelzeit ab dem letzten lauten Block ---
        e = Rec()
        e.vorlauf = frozenset("B")
        e.at(e.speech_start)
        e.at(e.speech_end, time.monotonic() - 1.5)      # Text kommt 1,5 s nach dem letzten Laut (1,2 s Pause)
        t0 = time.monotonic()
        e.speak("Öffne Paint.")
        wait_for(lambda: e.tasks, 3)
        dt = time.monotonic() - t0
        frist = events("vorlauf.b.frist")
        r.append(check("B: Sammelzeit ab dem letzten lauten Block, mit Untergrenze (1,2 + 0,8 - 1,5 = ~0,5 s statt 0,8 s)",
                       e.tasks == ["Öffne Paint."] and .4 <= dt <= .75, f"{e.tasks}, {dt:.2f} s"))
        r.append(check("B: vorlauf.b.frist im Engine-Log (ms seit letztem Laut, Frist, alte Zeit)",
                       frist and 1450 <= frist[-1]["ms_seit_laut"] <= 1700 and frist[-1]["alt_ms"] == 800
                       and 350 <= frist[-1]["frist_ms"] <= 550, str(frist[-1:])))
        # Nacharbeit (Sicherheitsprüfung, Messung): Denkpause nach Satzende. Text 1,3 s nach dem letzten Laut,
        # der Nutzer spricht 0,35 s später weiter. Ohne Untergrenze ging der erste Satz sofort allein los.
        e.tasks.clear()
        e.at(e.speech_end, time.monotonic() - 1.3)
        e.speak("Lösche die erste Mail.")
        time.sleep(.35)
        early = list(e.tasks)
        e.talking = True
        e.at(e.speech_start)
        time.sleep(.6)
        e.talking = False
        e.at(e.speech_end, time.monotonic() - 1.3)
        e.speak("Nein, die zweite.")
        wait_for(lambda: e.tasks, 3)
        time.sleep(.2)
        r.append(check("B: Denkpause zerschneidet den Satz nicht (Stille mindestens 1,2 s + Sammelzeit seit dem Laut)",
                       early == [] and e.tasks == ["Lösche die erste Mail. Nein, die zweite."], f"{early}, {e.tasks}"))
        e.tasks.clear()
        e.at(e.speech_end, time.monotonic() - 3)        # fertiger Text kommt später als die ganze Frist
        t0 = time.monotonic()
        time.sleep(.3)
        early = list(e.tasks)
        e.speak("Mach das Fenster größer.")
        wait_for(lambda: e.tasks, 2)
        r.append(check("B: fertiger Text bleibt maßgeblich (nie vor ihm abgeschickt, danach sofort)",
                       early == [] and e.tasks == ["Mach das Fenster größer."] and time.monotonic() - t0 < .7,
                       f"{early}, {e.tasks}"))
        e.tasks.clear()
        e.at(e.speech_end, time.monotonic() - .5)
        e.speak("Erstens das.")
        time.sleep(.05)
        e.talking = True                                # neuer Sprachbeginn (listen.py setzt talking)
        e.at(e.speech_start)
        time.sleep(.8)
        held = list(e.tasks)
        e.talking = False
        e.at(e.speech_end, time.monotonic() - .5)
        e.speak("Zweitens das.")
        wait_for(lambda: e.tasks, 3)
        r.append(check("B: neuer Sprachbeginn hebt die Frist auf; danach EIN Auftrag mit beiden Stücken",
                       held == [] and e.tasks == ["Erstens das. Zweitens das."], f"{held}, {e.tasks}"))
        e.tasks.clear()
        e.at(e.speech_end, time.monotonic() - .5)
        t0 = time.monotonic()
        e.speak("Ein langes Stück", more=True)
        time.sleep(.6)
        held = list(e.tasks)
        long = "Das ist ein langes Diktat " * 10
        e.speak(long.strip() + ".")
        wait_for(lambda: e.tasks, 3)
        dt = time.monotonic() - t0
        r.append(check("B: more=True und langes Diktat bleiben bei der alten Sammelzeit",
                       held == [] and len(e.tasks) == 1 and dt >= .6 + .75, f"{held}, {dt:.2f} s"))
        e.tasks.clear()
        e.at(e.speech_start)
        time.sleep(.05)
        u0, e.vor_count, e.preview = e.utt_at, 1, "Paint · Startweg gefunden"
        n_prev = len(e.kinds("vorschau"))
        time.sleep(.02)
        e.at(e.speech_start, 1)                         # erstes Stück ohne fertigen Text, zweites beginnt
        time.sleep(.05)
        r.append(check("Sprachbeginn mit offenem Stück: keine neue Äußerung (Zeit, Zähler, Vorschau bleiben)",
                       e.utt_at == u0 and e.vor_count == 1 and len(e.kinds("vorschau")) == n_prev,
                       f"{e.utt_at - u0:.3f}, {e.vor_count}, {e.kinds('vorschau')[n_prev:]}"))
        e.close()

        # --- C + D: Ort-Erkenner mit Fake-Fenstern, Pin und Hinweis im ersten Schritt, Vorschau ---
        import vorlauf
        layout = ((0, 0, 1920, 1080), (-1920, 0, 1920, 1080))
        win = [{"hwnd": 103, "pid": 13, "prozess": "Code.exe", "titel": "Editor", "sichtbar": True, "vorne": True, "monitor": 1},
               {"hwnd": 101, "pid": 11, "prozess": "olk.exe", "titel": "Posteingang - Outlook", "sichtbar": True,
                "vorne": False, "monitor": 2}]
        e = Vor("C,D", layout=layout)
        e.erkenner = vorlauf.Erkenner(fenster=win, start=["Outlook (classic)"], monitore=list(layout))
        e.at(e.speech_start)
        wait_for(lambda: e.ort_ready, 2)
        e.at(e.on_partial, "Ich möchte, dass du in Outlook die")
        wait_for(lambda: e.kinds("vorschau"), 2)
        shown = list(e.kinds("vorschau"))
        e.speak("Ich möchte, dass du in Outlook die letzte Mail suchst.")
        wait_for(lambda: e.spawns and any(x.get("end") for x in e.fake()), 6)
        wait_for(lambda: not e.busy, 3)
        lines = e.stdin_lines()
        used = events("vorlauf.verbraucht")
        r.append(check("D: Vorschau-Zeile beim Diktat „Outlook · links gefunden“, nie „erledigt“, keine Titel",
                       shown and shown[0] == "Outlook · links gefunden"
                       and not any("erledigt" in s.lower() or "Posteingang" in s for s in e.kinds("vorschau")), str(shown)))
        r.append(check("D: Vorschau verschwindet beim Abschicken", e.kinds("vorschau")[-1] == "", str(e.kinds("vorschau"))))
        r.append(check("C: Pin – Runde 0 geht als „monitor 2“ an die exe, ohne Modellaufruf",
                       lines and lines[0] == {"turn": 0, "action": "view", "commands": ["monitor 2"]} and len(e.calls) == 1,
                       f"{lines[:1]}, {len(e.calls)} Aufrufe"))
        txt = e.items_text(0)
        r.append(check("C: Hinweis im ersten Modellschritt (App, Bildschirm, nicht vorne; kein Fenstertitel)",
                       "Vorlauf (lokal, unbestätigt): Ziel vermutlich Outlook" in txt and "Bildschirm 2" in txt
                       and "Posteingang" not in txt.split("Offene Fenster")[0], txt[:300]))
        r.append(check("C: vorlauf.verbraucht (pin und hinweis) im Engine-Log",
                       {u.get("was") for u in used[-2:]} == {"pin", "hinweis"} and used[-1].get("app") == "Outlook", str(used[-2:])))
        ziel = events("vorlauf.ziel")
        r.append(check("C: vorlauf.ziel mit ms seit Sprachbeginn, App, Bildschirm, Grund (keine Titel)",
                       ziel and ziel[-1].get("app") in ("Outlook", None) and "titel" not in json.dumps(ziel[-1])
                       and any(z.get("app") == "Outlook" and z.get("monitor") == 2 and isinstance(z.get("ms"), int) for z in ziel),
                       str(ziel[-2:])))
        e.close()

        e = Vor("C,D", layout=layout)
        e.erkenner = vorlauf.Erkenner(fenster=win, start=["Outlook (classic)"], monitore=list(layout))
        e.at(e.speech_start)
        wait_for(lambda: e.ort_ready, 2)
        e.at(e.on_partial, "Öffne Outlook und")
        wait_for(lambda: e.kinds("vorschau"), 2)
        n_used = len(events("vorlauf.verbraucht"))
        e.speak("Öffne Outlook, ach nein, doch nicht.")
        wait_for(lambda: e.spawns and any(x.get("end") for x in e.fake()), 6)
        wait_for(lambda: not e.busy, 3)
        lines = e.stdin_lines()
        r.append(check("C: „doch nicht“: kein Pin, kein Hinweis, nichts verbraucht",
                       all("monitor" not in json.dumps(x) for x in lines) and "Vorlauf (lokal" not in e.items_text(0)
                       and len(events("vorlauf.verbraucht")) == n_used, f"{lines}, {e.items_text(0)[:200]}"))
        r.append(check("D: Korrektur („doch nicht“) blendet die Vorschau aus",
                       "Outlook · links gefunden" in e.kinds("vorschau") and e.kinds("vorschau")[-1] == "",
                       str(e.kinds("vorschau"))))
        e.close()

        # --- F: verdeckter erster Modellschritt ---
        e = Vor("F")
        e.foreground = 4242                                 # wäre im alten Weg das Fenster zum Wiederherstellen
        e.prev = "r0"
        e.script = [CLICK]
        n_mem = len(e.memory.entries)
        t0 = time.monotonic()
        e.speak("Öffne Paint.")
        wait_for(lambda: e.vor is not None and e.vor.ready_at, 3)
        ready = time.monotonic() - t0
        time.sleep(.1)
        quiet = {k for _, k, _ in e.log} & {"busy", "user", "turn", "step", "action", "view", "approval", "marks", "say"}
        r.append(check("F: verdeckter Lauf startet sofort mit dem fertigen Stück (exe + erster Modellschritt)",
                       len(e.spawns) == 1 and len(e.calls) == 1 and ready < .75, f"{len(e.spawns)}, {ready:.2f} s"))
        r.append(check("F: verdeckt – kein Befehl an die exe, kein busy, keine Anzeige, kein Verlauf",
                       e.stdin_lines() == [] and not e.busy and not quiet and len(e.memory.entries) == n_mem,
                       f"{e.stdin_lines()}, {quiet}, {len(e.memory.entries)} != {n_mem}"))
        wait_for(lambda: any(x.get("end") for x in e.fake()), 5)
        wait_for(lambda: not e.busy and e.kinds("agent"), 3)
        lines = e.stdin_lines()
        frei = events("vorlauf.f.frei")
        r.append(check("F: Freigabe nach der Sammelzeit – dieselbe Antwort genau einmal ausgeführt",
                       len(e.spawns) == 1 and len(e.calls) == 2 and lines[:1] == [{"turn": 0, "action": "view",
                                                                                     "commands": ["click 10,20"]}]
                       and sum(1 for x in lines if x.get("commands")) == 1, f"{lines}, {len(e.calls)} Aufrufe"))
        r.append(check("F: Freigabe über den normalen Weg (user, busy an/aus, Verlauf) und vorlauf.f.frei im Log",
                       e.kinds("user") == ["Öffne Paint."] and e.kinds("busy") == [True, False]
                       and len(e.memory.entries) == n_mem + 2
                       and frei and frei[-1]["antwort_da"] is True and frei[-1]["vorsprung_ms"] >= 0, str(frei[-1:])))
        r.append(check("F: verdeckter Lauf ohne Vordergrund-Wiederherstellen, nie zwei Modellaufrufe zugleich",
                       fg_calls == [] and not e.overlap, f"{fg_calls}, {e.overlap}"))
        e.close()

        e = Vor("F")
        e.foreground = 4242
        e.prev = "r0"
        e.script = [CLICK, CLICK]
        n_drop = len(events("vorlauf.f.verworfen"))
        e.speak("Öffne Paint.")
        wait_for(lambda: e.vor is not None and e.vor.ready_at, 3)
        e.talking = True                                    # neue Sprache
        e.at(e.speech_start)
        wait_for(lambda: any(x.get("end") for x in e.fake()), 5)
        wait_for(lambda: len(events("vorlauf.f.verworfen")) > n_drop, 3)
        drop = events("vorlauf.f.verworfen")[-1]
        first_fake = e.fake()
        r.append(check("F: neue Sprache verwirft den verdeckten Lauf – exe ohne eine einzige Zeile beendet",
                       [x for x in first_fake if "stdin" in x] == [] and any(x.get("end") == "eof" for x in first_fake),
                       str(first_fake)))
        r.append(check("F: verworfen ohne busy, ohne Anzeige, ohne Vordergrund; Kette wie vorher (prev)",
                       not e.busy and e.kinds("busy") == [] and e.kinds("turn") == [] and fg_calls == []
                       and e.prev == "r0", f"{e.kinds('busy')}, {fg_calls}, {e.prev}"))
        r.append(check("F: vorlauf.f.verworfen mit Grund, Kosten, eingabe=false",
                       drop["grund"] == "neue Sprache" and drop["eingabe"] is False and drop["usd"] > 0, str(drop)))
        e.fake_log = _fake_dir / f"log-{uuid_hex()}.jsonl"
        e.fake_env["FAKE_LOG"] = str(e.fake_log)
        e.talking = False
        e.speak("Und zeichne ein Haus.")
        wait_for(lambda: any(x.get("end") for x in e.fake()), 6)
        wait_for(lambda: not e.busy and e.kinds("agent"), 3)
        r.append(check("F: danach normal mit dem zusammengefügten Text (zweiter verdeckter Lauf, freigegeben)",
                       e.kinds("user") == ["Öffne Paint. Und zeichne ein Haus."] and len(e.spawns) == 2
                       and "Und zeichne ein Haus" in e.spawns[-1][e.spawns[-1].index("--task") + 1]
                       and [x for x in e.stdin_lines() if x.get("commands")][:1] == [{"turn": 0, "action": "view",
                                                                                      "commands": ["click 10,20"]}]
                       and not e.overlap, f"{e.kinds('user')}, {len(e.spawns)}"))
        e.close()

        e = Vor("F", mode="esc", esc_after=.5)
        e.script = [CLICK]
        e.speak("Lösche die Datei.")
        wait_for(lambda: any(x.get("end") for x in e.fake()), 5)
        time.sleep(1.3)                                     # länger als die Sammelzeit
        drop = events("vorlauf.f.verworfen")[-1]
        r.append(check("F: Esc Esc im verdeckten Lauf – Lauf und Äußerung verworfen, nichts ausgeführt",
                       drop["grund"] == "Esc Esc" and e.kinds("user") == [] and len(e.spawns) == 1
                       and e.stdin_lines() == [] and not e.busy and e.heard == [], f"{drop}, {e.kinds('user')}"))
        r.append(check("F: Esc Esc – kurze Meldung, Diktat-Anzeige geleert",
                       "Gestoppt (Esc Esc)" in e.kinds("toast") and e.kinds("dictation")[-1] == "", str(e.kinds("toast"))))
        e.close()

        # Nacharbeit: Vordergrund wechselt in der Sammelzeit (Klick in die Insel) -> verdeckter Lauf verworfen,
        # normaler Weg mit Wiederherstellen des Arbeitsfensters und frischem Bild.
        fg_calls.clear()
        e = Vor("F")
        e.foreground = 4242
        e.prev = "r0"
        e.script = [CLICK, CLICK]
        e.speak("Öffne Paint.")
        wait_for(lambda: e.vor is not None and e.vor.ready_at, 3)
        fg_now[0] = ISLAND
        wait_for(lambda: not e.busy and e.kinds("agent"), 6)
        fg_now[0] = 4242
        drop = [x for x in events("vorlauf.f.verworfen") if x.get("grund") == "Vordergrund geändert"]
        cmds = [x for x in e.stdin_lines() if x.get("commands")]
        r.append(check("F: Vordergrund in der Sammelzeit gewechselt -> verworfen, normal mit Wiederherstellen",
                       drop and fg_calls == [4242] and len(e.spawns) == 2 and len(e.calls) == 3
                       and len(cmds) == 1 and not e.overlap, f"{drop[-1:]}, {fg_calls}, {len(e.spawns)}, {len(e.calls)}, {cmds}"))
        e.close()
        fg_calls.clear()
        e = Vor("F")
        e.foreground = 4242
        fg_now[0] = 999                                     # anderes Fenster vorne als das Arbeitsfenster
        e.script = [CLICK]
        e.speak("Öffne Paint.")
        time.sleep(.4)
        early = len(e.spawns)
        fg_now[0] = 4242
        wait_for(lambda: not e.busy and e.kinds("agent"), 6)
        r.append(check("F: kein verdeckter Lauf, wenn ein anderes Fenster vorne ist als im normalen Weg",
                       early == 0 and len(e.spawns) == 1 and fg_calls == [4242], f"{early}, {len(e.spawns)}, {fg_calls}"))
        e.close()
        # Nacharbeit: getippter Auftrag und Ende der Sammelzeit im selben Loop-Durchlauf -> nie zwei Läufe zugleich.
        e = Vor("F")
        e.foreground = 4242
        e.prev = "r0"
        e.delay = .5
        e.script = [CLICK, CLICK, CLICK]
        n_drop = len(events("vorlauf.f.verworfen"))
        e.speak("Öffne Paint.")
        wait_for(lambda: e.vor is not None and e.inflight, 3)

        def same_tick():
            asyncio.ensure_future(e.on_utterance("Schließe Paint."))   # getippt, kam zuerst an
            e.flush()                                                  # Sammelzeit vorbei: übernimmt den Lauf
        e.at(same_tick)
        wait_for(lambda: not e.busy and e.kinds("agent"), 8)
        live, most = 0, 0
        for x in e.fake():
            live += 1 if "start" in x else -1 if "end" in x else 0
            most = max(most, live)
        r.append(check("F: getippter Auftrag + Sammelzeit-Ende zugleich -> nie zwei Modellaufrufe oder zwei exe zugleich",
                       not e.overlap and most == 1 and len(events("vorlauf.f.verworfen")) > n_drop
                       and e.kinds("user") == ["Schließe Paint."], f"{e.overlap}, {most}, {e.kinds('user')}"))
        e.close()
        fg_calls.clear()

        # --- Schalter aus: alter Weg (kein Vorlauf, Vordergrund wie bisher, sleep 1000) ---
        e = Vor("aus")
        e.foreground = 4242
        e.script = [CLICK]
        n_ev = len([x for x in events() if str(x.get("event", "")).startswith("vorlauf")])
        e.at(e.speech_start)
        e.at(e.speech_end, time.monotonic() - .5)
        t0 = time.monotonic()
        e.speak("Öffne Paint.")
        time.sleep(.5)
        early = len(e.spawns)
        wait_for(lambda: e.spawns, 3)
        dt = time.monotonic() - t0
        wait_for(lambda: any(x.get("end") for x in e.fake()), 5)
        wait_for(lambda: not e.busy, 3)
        n_ev2 = len([x for x in events() if str(x.get("event", "")).startswith("vorlauf")])
        r.append(check("Schalter aus: kein verdeckter Lauf, exe erst nach der vollen Sammelzeit, Vordergrund wie bisher",
                       early == 0 and len(e.spawns) == 1 and dt >= .75 and fg_calls == [4242], f"{early}, {dt:.2f} s, {fg_calls}"))
        r.append(check("Schalter aus: keine vorlauf.*-Ereignisse, keine Vorschau, kein Ort-Erkenner",
                       n_ev2 == n_ev and e.kinds("vorschau") == [] and e.erkenner is None, f"{n_ev} -> {n_ev2}"))
        e.close()
    finally:
        desktop.merge_wait = real_wait
        desktop.gui.SetForegroundWindow, desktop.gui.IsWindow = real_fg, real_is
        desktop.gui.IsWindowVisible, desktop.gui.IsIconic = real_vis, real_ico
        desktop.gui.GetForegroundWindow, desktop.target_pid = real_get, real_pid
        os.environ.pop("ZURUF_CURSOR", None)

    # --- listen.py: Sprachbeginn und letzter lauter Block an die Engine ---
    import struct
    loud = struct.pack("<960h", *([8000, -8000] * 480))
    quiet = bytes(1920)

    class Ear2(Ear):
        def __init__(self):
            super().__init__()
            self.marks = []

        def speech_start(self, offen=0):
            self.marks.append(("start", time.monotonic(), self.talking, offen))

        def speech_end(self, at):
            self.marks.append(("end", at, time.monotonic()))

        def on_speech(self, text, more=False):
            self.speech.append((text, more))
            self.listening = False

    async def go():
        ear, ws, q = Ear2(), FakeWS(), asyncio.Queue()
        for _ in range(20):
            q.put_nowait(loud)
        for _ in range(60):
            q.put_nowait(quiet)
        await asyncio.wait_for(listen.session(ear, FakeHttp(ws), q), 20)
        return ear
    ear = asyncio.run(go())
    kinds = [m[0] for m in ear.marks]
    gap = ear.marks[1][2] - ear.marks[1][1] if len(ear.marks) > 1 else 0
    r.append(check("listen: speech_start bei Sprachbeginn (talking schon an), speech_end mit letztem lautem Block",
                   kinds == ["start", "end"] and ear.marks[0][2] is True and gap >= 0, f"{ear.marks}"))

    class SlowWS(FakeWS):
        """Fertiger Text kommt erst 0,3 s nach dem commit (die nächste Sprache beginnt vorher)."""
        async def send_json(self, data):
            if data.get("type") == "input_audio_buffer.commit":
                self.commits += 1
                n = self.commits

                async def later():
                    await asyncio.sleep(.3)
                    await self.inbox.put(FakeMsg(json.dumps({"type": "conversation.item.input_audio_transcription.completed",
                                                             "transcript": f"Teil {n}"})))
                asyncio.ensure_future(later())

    class Ear3(Ear2):
        def on_speech(self, text, more=False):
            self.speech.append((text, more))
            if len(self.speech) >= 2:
                self.listening = False

    async def go2():
        ear, ws, q = Ear3(), SlowWS(), asyncio.Queue()
        for chunk in (loud, quiet, loud, quiet):
            for _ in range(20 if chunk is loud else 40):
                q.put_nowait(chunk)
        for _ in range(100):
            q.put_nowait(quiet)

        async def feed():                               # Stille nachliefern, bis beide Texte da sind
            while ear.listening:
                await asyncio.sleep(.05)
                q.put_nowait(quiet)
        f = asyncio.ensure_future(feed())
        await asyncio.wait_for(listen.session(ear, FakeHttp(ws), q), 20)
        f.cancel()
        return ear
    ear = asyncio.run(go2())
    starts = [m[3] for m in ear.marks if m[0] == "start"]
    r.append(check("listen: speech_start meldet offene Stücke (zweites Stück vor dem Text des ersten -> offen=1)",
                   starts == [0, 1], f"{ear.marks}"))
    return r


def main():
    results = part_functions() + part_merge() + part_answers() + part_settings() + part_listen() + part_vorlauf()
    print(f"\n{sum(results)}/{len(results)} bestanden")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
