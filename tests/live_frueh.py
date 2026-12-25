"""Sprache „neu“: früh vorläufig starten, spät festlegen (live/frueh.py, listen.Hoerer, Engine).

Ohne Mikrofon, ohne Netz, ohne echte Eingaben: Pegel-Folgen statt Ton, geskriptetes Modell, Fake-exe
(spricht das Protokoll der echten exe: ZURUF_OPENAI, ZURUF_GUARD mit retry, {"interrupt": true},
ZURUF_DONE, "admin"). Die Schwellen aus frueh.py laufen hier verkürzt (Faktor ~4), die Regeln sind dieselben.

    python -B tests/live_frueh.py
"""
import asyncio
import json
import os
import struct
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import live_speech as ls  # noqa: E402  (Testordner für Logs/Einstellungen, FakeWS, tiny_jpeg)

os.environ["ZURUF_SPRACHE"] = "neu"
os.environ["ZURUF_WEICHE"] = os.environ["ZURUF_CACHE_WARM"] = "0"
desktop, listen, guard = ls.desktop, ls.listen, ls.guard
import frueh  # noqa: E402

check, wait_for = ls.check, ls.wait_for
guard.front_app = lambda point=None: "Code.exe"
desktop.keys_down = lambda: False
desktop.open_windows = lambda limit=40, layout=(): "- Testbild"
desktop.front_title = lambda: "Test"

# Verkürzte Schwellen (echt: 1,5 / 3,0 / 3,0 / 1,2 / 60 / 3,5 s).
TIPPEN, SENDEN = .4, .8
frueh.RUHE_TIPPEN, frueh.RUHE_SENDEN, frueh.STUMM, frueh.ERSTTEXT = TIPPEN, SENDEN, .6, .2
frueh.HALT_MAX, frueh.WARTEN_KURZ = 6.0, .2
frueh.RUHE_OFFEN = TIPPEN                            # echt 3,0 s; eigener Test in part_nachpruefung
frueh.START_RUHE, frueh.START_WARTEN, frueh.WECK_ABSTAND = .15, .5, .3     # echt 0,8 / 2,0 / 4,0 s
frueh.WECK_FRUEH_ABSTAND = .1                        # echt 1,0 s
frueh.REIFE_MAX, frueh.HOER_AB, frueh.HOER_MAX = .15, .04, .6     # echt 1,5 / 0,15 / 2,5 s

FAKE_EXE = r'''import json, os, queue, sys, threading, time
sys.stdin.reconfigure(encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8")
print("READY", flush=True)
args = sys.stdin.readline()
if not args:
    sys.exit(0)
sys.argv[1:] = json.loads(args)
log = open(os.environ["FAKE_LOG"], "a", encoding="utf-8")
def note(**d):
    log.write(json.dumps({"at": time.monotonic(), **d}) + "\n"); log.flush()
def out(s):
    sys.stdout.write(s + "\n"); sys.stdout.flush()
img = os.environ.get("FAKE_IMG", "")
cmd_s = float(os.environ.get("FAKE_CMD_MS", "10")) / 1000
ask_type = "--guard-type" in sys.argv
st = {"turn": 0, "gid": 0, "stop": False, "admin": os.environ.get("FAKE_ADMIN") == "1"}
q = queue.Queue()
def reader():
    for line in sys.stdin:
        q.put(line.strip())
    q.put(None)
threading.Thread(target=reader, daemon=True).start()
note(start=sys.argv[1:])
def event(results=(), details=()):
    st["stop"] = False
    out("ZURUF_OPENAI " + json.dumps({"turn": st["turn"], "image": img, "width": 1440, "height": 810, "monitor": 1,
        "monitors": 1, "layout": [[0, 0, 1920, 1080]], "results": list(results), "details": list(details),
        "admin": st["admin"]}))
def drain():
    while True:
        try:
            l = q.get_nowait()
        except queue.Empty:
            return
        if l is None:
            sys.exit(1)
        note(stdin=l)
        try:
            if json.loads(l).get("interrupt"):
                st["stop"] = True
        except ValueError:
            pass
event()
while True:
    line = q.get()
    if line is None:
        break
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
    results, details, ended = [], [], False
    for c in r.get("commands") or []:
        op = c.split(" ", 1)[0]
        drain()
        if ended or st["stop"]:
            if not ended:
                note(interrupted=c)
            results.append("interrupted"); details.append("Neue Anweisung vom Nutzer"); ended = True
            continue
        if op in ("sleep", "settle", "wait"):
            time.sleep(.03); results.append("ok"); details.append(""); continue
        if st["admin"] and op in ("type", "press", "hotkey"):
            note(blocked=c)
            results.append("blocked"); details.append("Admin-Fenster vorne: keine Tasten dorthin"); ended = True
            continue
        kind = op if op in ("click", "double", "press", "hotkey", "drag") else ("type" if op == "type" and ask_type else None)
        if kind:
            st["gid"] += 1
            ask = {"id": st["gid"], "cmd": c, "kind": kind, "local": None, "window": "Test"}
            if op in ("press", "hotkey"):
                ask["keys"] = c.split(" ", 1)[1]
            if op in ("click", "double"):
                x, y = c.split(" ")[1].split(",")
                ask["x"], ask["y"] = int(x), int(y)
            out("ZURUF_GUARD " + json.dumps(ask))
            while True:
                l = q.get()
                if l is None:
                    sys.exit(1)
                note(stdin=l)
                a = json.loads(l)
                if a.get("interrupt"):
                    st["stop"] = True
                if a.get("guard") == st["gid"]:
                    break
            if not a.get("ok"):
                note(**{"held" if a.get("retry") else "declined": c})
                results.append("held" if a.get("retry") else "cancelled"); details.append(str(a.get("why", "")))
                ended = True
                continue
        time.sleep(cmd_s)
        drain()
        if st["stop"]:
            note(interrupted=c)
            results.append("interrupted"); details.append("Neue Anweisung vom Nutzer"); ended = True
            continue
        if st["admin"] and op in ("click", "double"):
            st["admin"] = False                 # Klick auf ein normales Fenster holt es nach vorne
        note(exec=c)
        out("ZURUF_DONE " + json.dumps({"id": len(results), "kind": op, "ms": time.monotonic() * 1000, "dry": True}))
        results.append("ok"); details.append("")
    st["turn"] += 1
    event(results, details)
note(end="eof")
sys.exit(1)
'''
_dir = Path(tempfile.mkdtemp(prefix="fake-frueh-"))
(_dir / "fake_exe.py").write_text(FAKE_EXE, encoding="utf-8")


class Fokus:
    """Fake-Inspector: fokussiertes Element (Name, Rolle), Element am Punkt immer ein harmloser Knopf."""
    def __init__(self, name="Dokument", control="Edit"):
        self.name, self.control = name, control

    def _f(self):
        return {"name": "", "control": self.control, "window": "Test", "target": True, "via": "focus",
                "focus": self.name, "aid": ""}

    def at_point(self, x, y, limit=None):
        return {"name": "Weiter", "control": "Button", "window": "Test", "target": True}

    def send_near_focus(self, limit=None):
        return self._f()

    def focused(self, limit=None):
        return self._f()

    def access(self, letter, limit=None):
        return {"name": "", "via": "access"}


class Neu(desktop.Engine):
    """Echte Engine (Sprachweg „neu“, run, turn, check) mit Fake-exe und geskriptetem Modell."""
    def __init__(self, mode="voll", cmd_ms=10, admin=False, exe=True):
        self.log, self.calls, self.spawns, self.tasks = [], [], [], []
        self.aborted = 0
        super().__init__("sk-test", lambda k, v: self.log.append((time.monotonic(), k, v)))
        assert self.sprache == "neu"
        self.vorlauf = frozenset()
        self.mode = mode
        self.inspector = Fokus()
        self.script, self.delay, self.exe = [], .05, exe
        self.fake_log = _dir / f"log-{ls.uuid_hex()}.jsonl"
        self.fake_env = {"FAKE_LOG": str(self.fake_log), "FAKE_IMG": ls.tiny_jpeg(), "FAKE_CMD_MS": str(cmd_ms),
                         "FAKE_ADMIN": "1" if admin else "0"}
        self.extra_args = ["--dry-input"]
        # Der Python-Kaltstart kann länger dauern als STUMM (600 ms). Nur den
        # Interpreter vorladen; Auftrag und erstes Bild warten weiter auf spawn().
        self.bereit = self.sync(self.fake_start(), 20) if exe and type(self).spawn is Neu.spawn else None

    async def fake_start(self):
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-ISB", str(_dir / "fake_exe.py"), env={**os.environ, **self.fake_env},
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            creationflags=0x08000000)
        try:
            if (await asyncio.wait_for(proc.stdout.readline(), 15)).strip() != b"READY":
                raise RuntimeError("Testprozess nicht bereit")
            return proc
        except BaseException:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
            raise

    def close(self):
        if self.bereit is not None:
            async def beenden():
                self.bereit.stdin.close()
                await self.bereit.stdin.wait_closed()
                await self.bereit.wait()
            self.sync(beenden())
            self.bereit = None
        super().close()
        self.thread.join(3)
        if not self.thread.is_alive():
            self.loop.close()

    async def socket(self):                 # nie eine echte Verbindung
        return None

    async def run(self, task):
        self.tasks.append((time.monotonic(), task))
        if not self.exe:
            return "OK"
        return await super().run(task)

    async def spawn(self, args, env):
        assert "--dry-input" in args
        self.spawns.append(list(args))
        proc, self.bereit = self.bereit or await self.fake_start(), None
        proc.stdin.write((json.dumps(args[1:]) + "\n").encode())
        return proc

    async def call(self, items):
        self.calls.append(json.dumps(items, ensure_ascii=False))
        try:
            await asyncio.sleep(self.delay)
        except asyncio.CancelledError:
            self.aborted += 1
            raise
        self.prev = f"r{len(self.calls)}"
        return self.script.pop(0) if self.script else (None, "OK", [])

    # --- was listen.py sonst meldet ---
    def at(self, fn, *a):
        self.loop.call_soon_threadsafe(fn, *a)

    def laut(self):
        def go():
            self.first_voice = time.monotonic()
            self.voice = self.talking = True
            self.speech_start(0)
        self.at(go)

    def teil(self, text):
        self.at(self.on_partial, text)

    def stueck(self, text, more=True):
        self.at(self.on_speech, text, more)

    def ruhe(self):
        def go():
            self.voice = self.talking = False
            self.speech_end(time.monotonic())
        self.at(go)

    def sag(self, text, more=True, teil=False):
        """Laut, (Teiltext,) fertiges Stück – der Nutzer spricht danach noch weiter (bis ruhe())."""
        self.laut()
        if teil:
            self.teil(text.split()[0])
        self.stueck(text, more)

    def sync(self, coro, t=10):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(t)

    # --- Auswertung ---
    def kinds(self, kind):
        return [v for _, k, v in self.log if k == kind]

    def fake(self, key=None):
        try:
            rows = [json.loads(x) for x in self.fake_log.read_text(encoding="utf-8").splitlines() if x.strip()]
        except OSError:
            rows = []
        return rows if key is None else [x[key] for x in rows if key in x]

    def at_of(self, key, value):
        return next((x["at"] for x in self.fake() if x.get(key) == value), None)

    def idle(self, t=8.0):
        return wait_for(lambda: not self.busy, t)


def comp(*actions, cid=None):
    return ({"type": "computer_call", "call_id": cid or "c" + ls.uuid_hex(), "actions": list(actions)}, "", [])


def click(x=10, y=20):
    return {"type": "click", "x": x, "y": y}


def typ(text):
    return {"type": "type", "text": text}


def keys(*k):
    return {"type": "keypress", "keys": list(k)}


def ev(kind, since=0):
    return [x for x in ls.events()[since:] if x.get("event") == kind]


# ---------- 1. Regeln (frueh.py) ----------
def part_regeln():
    r = []
    old = os.environ.get("ZURUF_SPRACHE")
    try:
        os.environ["ZURUF_SPRACHE"] = "alt"
        a = ls.Rec()
        alt = (a.sprache, a.rede)
        a.close()
        os.environ.pop("ZURUF_SPRACHE")
        n = desktop.Engine("sk-test", lambda k, v: None)
        neu = (n.sprache, sorted(n.vorlauf & set("BFR")))
        n.close()
    finally:
        os.environ["ZURUF_SPRACHE"] = old
    r.append(check("Schalter: ZURUF_SPRACHE=alt -> alter Weg; ohne Angabe „neu“ ohne Sammelzeit B, verdeckten Lauf F, R",
                   alt == ("alt", None) and neu == ("neu", []), f"{alt}, {neu}"))
    z = frueh.zurueck
    ja = ["doch nicht", "Nein.", "Stopp!", "ach nein, doch nicht", "Öffne Outlook, ach nee, doch nicht.", "lass es"]
    nein = ["Öffne Outlook", "Kannst du den Download abbrechen", "Schreib: bitte doch nicht", "Nein danke sagen und Teams öffnen",
            "ach nein, Teams"]
    bad = [t for t in ja if not z(t)] + [t for t in nein if z(t)]
    r.append(check("„nein/stopp/doch nicht“ nimmt zurück; Aufträge mit diesen Wörtern und Diktat nicht", not bad, str(bad)))
    k = frueh.korrektur
    bad = [t for t in ["ach nein, Teams", "Nee, ich meine Excel", "nein, nicht das, das andere"] if not k(t)] + \
          [t for t in ["und dann schreib Felix", "Teams öffnen", "nebenbei Musik an", "sondern wir sagen einfach",
                       "halt mit einer kurzen Liste", "ich meine das große Fenster", "nicht so schnell bitte"] if k(t)]
    r.append(check("Korrektur am Stückanfang erkannt; Fortsetzung und Satzmitte („sondern …“, „halt …“) nicht", not bad, str(bad)))
    f = frueh.nur_fuellwoerter
    sb = frueh.startbar
    bad = [t for t in ["Öffne", "Rechner", "Kannst du vielleicht mal Outlook"] if not sb(t)] + \
          [t for t in ["Hi, kannst du", "ähm, also doch nicht", "", "Vielen Dank.", "Untertitel im Auftrag des ZDF"] if sb(t)]
    r.append(check("Teiltext startbar ab dem ersten Wort mit Inhalt (keine Wortliste als Bedingung); nie bei Rücknahme "
                   "oder bekannter Fehlerkennung bei Geräusch", not bad, str(bad)))
    bad = [t for t in ["Hi,", "Ähm, also", "Kannst du vielleicht", ""] if not f(t)] + \
          [t for t in ["Hi, öffne Outlook", "Rechner", "Mach das Fenster zu"] if f(t)]
    r.append(check("nur Füllwörter starten nichts; jedes Stück mit Inhalt startet (keine Startwort-/App-Liste)", not bad, str(bad)))
    s = frueh.sperr_art
    said = "Öffne bitte Power Point und schreib Hallo Welt, viele Grüße"
    faelle = [
        ("Klick/Navigation frei", s("click", "click 5,5", None, 0, said, [], False, False), None),
        ("Diktat tippen gesperrt", (s("type", "type Hallo Welt, viele Grüße", None, 0, said, [], False, False) or [0])[0], "tippen"),
        ("Diktat nach Ruhe (Stufe 1) frei", s("type", "type Hallo Welt, viele Grüße", None, 1, said, [], False, False), None),
        ("Programmname nach Win frei", s("type", "type PowerPoint", None, 0, said, ["press win"], False, False), None),
        ("nicht gesprochener Text nach Win gesperrt", (s("type", "type format c:", None, 0, said, ["press win"], False, False) or [0])[0], "tippen"),
        ("Enter nach Win+Eingabe frei", s("press", "press enter", "enter", 0, said, ["press win", "type PowerPoint"], False, False), None),
        ("Enter im Suchfeld frei", s("press", "press enter", "enter", 0, said, [], True, False), None),
        ("Enter sonst gesperrt", (s("press", "press enter", "enter", 0, said, ["click 5,5"], False, False) or [0])[0], "senden"),
        ("Enter auch in Stufe 1 gesperrt", (s("press", "press enter", "enter", 1, said, [], False, False) or [0])[0], "senden"),
        ("Strg+Enter gesperrt", (s("hotkey", "hotkey ctrl+enter", "ctrl+enter", 0, said, [], False, False) or [0])[0], "senden"),
        ("Entf gesperrt", (s("press", "press delete", "delete", 0, said, [], False, False) or [0])[0], "loeschen"),
        ("Einfügen gesperrt", (s("hotkey", "hotkey ctrl+v", "ctrl+v", 0, said, [], False, False) or [0])[0], "tippen"),
        ("kartenpflichtiger Klick gesperrt", (s("click", "click 5,5", None, 1, said, [], False, True) or [0])[0], "karte"),
        ("Tab/Pfeile/Esc/Alt+Tab frei", [s("press", "press " + x, x, 0, said, [], False, False) for x in ("tab", "down", "esc")]
         + [s("hotkey", "hotkey alt+tab", "alt+tab", 0, said, [], False, False)], [None] * 4),
        ("alles frei nach voller Ruhe (Stufe 2)", [s("press", "press enter", "enter", 2, said, [], False, True),
                                                    s("type", "type x", None, 2, "", [], False, False)], [None, None]),
    ]
    bad = [(n, got) for n, got, want in faelle if got != want]
    r.append(check("Sperr-Regel: Umkehrbares frei; Diktat, Enter/Senden, Löschen, Kartenpflichtiges gesperrt; "
                   "Enter nur im Such-/Startkontext", not bad, str(bad)))
    return r


# ---------- 2. Schnitt (listen.Hoerer) ----------
def lauf(levels, text=lambda i: ""):
    h = listen.Hoerer()
    out = []
    for i, lv in enumerate(levels):
        steps, _ = h.block(lv, text(i))
        out += [(i, s) for s in steps if s != "senden"]
    return out, h


def part_schnitt():
    r = []
    B = 25                                           # Blöcke je Sekunde
    still, laut = 60, 6000
    # (a) Satzzeichen + Mikropause
    lv = [still] * 20 + [laut] * 40 + [still] * 9 + [laut] * 30 + [still] * 40
    got, _ = lauf(lv, lambda i: "Öffne Outlook." if 30 < i < 75 else "und dann")
    c = [(i, s[1]) for i, s in got if isinstance(s, tuple)]
    r.append(check("(a) Satzzeichen im Teiltext + Mikropause ~320 ms -> commit „satz“, die Äußerung läuft weiter",
                   c and c[0][1] == "satz" and c[0][0] <= 70 and ("weiter" in [s for _, s in got]), str(got)))
    ohne, _ = lauf(lv, lambda i: "Öffne Outlook und")
    c2 = [(i, s[1]) for i, s in ohne if isinstance(s, tuple)]
    r.append(check("    ohne Satzzeichen schneidet dieselbe Mikropause nicht", c2 and c2[0][1] != "satz" and c2[0][0] > 70, str(ohne)))
    # (b) 20 s flüssig, Atempausen ~240 ms alle 1,6 s
    lv = [still] * 20
    while len(lv) < 20 + 20 * B:
        lv += [laut] * 34 + [still] * 6
    lv += [still] * 40
    got, _ = lauf(lv)
    c = [(i, s[1]) for i, s in got if isinstance(s, tuple)]
    start = next(i for i, s in got if s == "start")
    erst = (c[0][0] - start) / B
    r.append(check("(b) 20 s flüssig: erstes Stück an der Mikropause nach ~3,5 s („takt“), spätestens ~6 s",
                   c[0][1] == "takt" and 3.4 <= erst <= 6.0, f"{erst:.2f} s, {c[:3]}"))
    gaps = [(b[0] - a[0]) / B for a, b in zip(c, c[1:])]
    r.append(check("    danach alle 3,5–8 s ein Stück, am Ende „pause“", c[-1][1] == "pause" and all(g <= 8.1 for g in gaps),
                   f"{gaps}, {c[-1]}"))
    # (c) ohne jede Lücke
    got, _ = lauf([still] * 20 + [7000, 7000, 7000, 900] * 125 + [still] * 40)   # Silbentäler von 40 ms, keine Pause
    c = [(i, s[1]) for i, s in got if isinstance(s, tuple)]
    start = next(i for i, s in got if s == "start")
    r.append(check("(c) ohne Lücke: harte Grenze 8 s („max“), ohne Unterbrechung weiter",
                   c[0][1] == "max" and (c[0][0] - start) / B <= 8.05 and c[1][0] - c[0][0] <= 201, str(c)))
    # (d) Pause 1,2 s
    got, _ = lauf([still] * 20 + [laut] * 30 + [still] * 40, lambda i: "Öffne den Rechner")
    c = [(i, s) for i, s in got if s != "start"]
    r.append(check("(d) kurze Äußerung: 1,2 s Pause -> commit „pause“ und Ende (wie bisher)",
                   [s for _, s in c] == [("commit", "pause"), "ende"] and c[0][0] == 20 + 30 + 29, str(c)))
    # Dauergeräusch: lernt den Boden, hält „spricht“ nicht fest; Sprache darüber wird erkannt und geschnitten.
    import random
    rnd = random.Random(7)
    rausch = [1800 + rnd.randint(-150, 150) for _ in range(40 * B)]
    got, h = lauf([still] * 20 + rausch)
    ende = [i for i, s in got if s == "ende"]
    r.append(check("Dauergeräusch (40 s): „spricht“ endet nach wenigen Sekunden, der Boden passt sich an",
                   ende and (ende[0] - 20) / B < 5 and not h.spricht, f"{got[:6]}, spricht={h.spricht}"))
    lv = [still] * 20 + rausch[:10 * B] + [7000 if i % 40 < 34 else rausch[i] for i in range(8 * B)] + rausch[:3 * B]
    got, h = lauf(lv)
    nach = [(i, s) for i, s in got if i >= 20 + 10 * B]
    c = [s[1] for _, s in nach if isinstance(s, tuple)]
    r.append(check("Sprache über Dauergeräusch: Beginn erkannt, Mikropausen (Tal über dem Boden) schneiden, Ende erkannt",
                   any(s in ("start", "weiter") for _, s in nach) and "takt" in c and not h.spricht, str(nach)))
    return r


# ---------- Nachprüfung (Befunde aus Messung, Angriff, Praxis): je ein Test, der vor dem Fix rot war ----------
def blk(level):
    return struct.pack("<960h", *([level, -level] * 480))


class PlanWS(ls.FakeWS):
    """Wie die echte API: Teiltexte und fertige Texte tragen eine item_id. plan: je Schnitt (item_id, Text, Verzug);
    deltas: {Schnitt-Nummer: (item_id, Teiltext)} – kommt 0,3 s nach dem ersten Block des Stücks."""
    def __init__(self, plan, deltas):
        super().__init__()
        self.plan, self.deltas, self.sent = plan, dict(deltas), set()

    def later(self, s, msg):
        async def go():
            await asyncio.sleep(s)
            await self.inbox.put(ls.FakeMsg(json.dumps(msg)))
        asyncio.ensure_future(go())

    async def send_json(self, data):
        t = data.get("type")
        if t == "input_audio_buffer.append":
            self.appends += 1
            if self.commits in self.deltas and self.commits not in self.sent:
                self.sent.add(self.commits)
                iid, text = self.deltas[self.commits]
                self.later(.3, {"type": "conversation.item.input_audio_transcription.delta", "item_id": iid, "delta": text})
        elif t == "input_audio_buffer.commit":
            self.commits += 1
            iid, text, verzug = self.plan[self.commits - 1]
            self.later(verzug, {"type": "conversation.item.input_audio_transcription.completed", "item_id": iid,
                                "transcript": text})


def hoer(seq, plan, deltas):
    listen.reserve, listen.settle = (lambda *a, **k: 1), (lambda *a, **k: None)

    class Ear(ls.Ear):
        voice, first_voice, sprache = False, None, "neu"

        def __init__(self):
            super().__init__()
            self.lost, self.partials, self.folge = 0, [], []

        def on_speech(self, text, more=False):
            self.speech.append((text, more))
            self.folge.append(("stueck", text))

        def on_partial(self, text):
            self.partials.append(text)
            self.folge.append(("teil", text))

        def speech_lost(self):
            self.lost += 1

    async def go():
        ear, ws, q = Ear(), PlanWS(plan, deltas), asyncio.Queue()

        async def feed():
            for lv in seq:
                await q.put(blk(lv))
                await asyncio.sleep(.04)
            ear.listening = False
            await q.put(None)
        f = asyncio.ensure_future(feed())
        err = None
        try:
            await asyncio.wait_for(listen.session(ear, ls.FakeHttp(ws), q), 25)
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
        f.cancel()
        return ear, err
    return asyncio.run(go())


def part_nachpruefung():
    r = []
    # --- Praxis 2+3: Husten (Laut ohne Text), 1,5 s still, dann ein Satz. Das leere Ergebnis des Geräusch-Stücks
    # darf dem Satz weder den Teiltext nehmen (item_id) noch Zuruf taub machen (kein gelernter Boden).
    seq = [100] * 75 + [6000] * 15 + [100] * 37 + [3000, 3000, 2500, 900] * 12 + [100] * 60
    ear, err = hoer(seq, [("A", "", .6), ("B", "Öffne bitte Paint.", .6)], {1: ("B", "Öffne bitte Paint")})
    r.append(check("Husten, dann Satz: Der Satz kommt an; kein „Spracherkennung nicht vollständig“, nichts verloren",
                   err is None and ear.lost == 0 and [t for t, _ in ear.speech if t] == ["Öffne bitte Paint."],
                   f"{err}, lost={ear.lost}, {ear.speech}"))
    h = listen.Hoerer()
    lv = [100] * 75 + [6000] * 13 + [100] * 75 + [2500, 2500, 2200, 900] * 10
    st = [i for i, x in enumerate(lv) if "start" in h.block(x)[0]]
    r.append(check("Pegel: Nach einem lauten Geräusch (6000) wird eine leisere Stimme (2500) sofort wieder erkannt",
                   len(st) == 2 and st[1] - (75 + 13 + 75) <= 4 and not hasattr(h.pegel, "lerne"), str(st)))
    # --- Praxis 6: Nach dem fertigen Text eines Stücks bleibt der Teiltext des nächsten Stücks sichtbar.
    seq = [100] * 20 + ([6000] * 34 + [100] * 6) * 5 + [100] * 60
    ear, err = hoer(seq, [("A", "Öffne Paint und", .9), ("B", "zeichne einen Kreis.", .5)], {1: ("B", "zeichne einen")})
    i = next((n for n, x in enumerate(ear.folge) if x == ("stueck", "Öffne Paint und")), None)
    r.append(check("fertiges Stück A, Stück B läuft schon: Der Teiltext von B wird danach wieder gemeldet (Text schrumpft nicht)",
                   err is None and i is not None and ear.folge[i + 1:i + 2] == [("teil", "zeichne einen")], f"{err}, {ear.folge}"))
    # --- Messung/Praxis: Takt-Schnitt nur an echter Stille, nicht im Pegel-Tal mitten im Wort.
    lv = [60] * 20 + ([6000] * 22 + [1500] * 3) * 12 + [60] * 40      # Täler von 120 ms bei 25 % Pegel, keine Stille
    got, _ = lauf(lv)
    c = [(i - 20, s[1]) for i, s in got if isinstance(s, tuple)]
    r.append(check("Schnitt: Ein kurzes Pegel-Tal (120 ms) schneidet nicht mehr nach 3,5–4,5 s; erst die 7-s-Regel greift",
                   c and c[0][0] >= listen.MAX_TAL_AB - 1, str(c[:3])))

    # --- Regeln ---
    z, nz, ta, s = frueh.zurueck, frueh.nur_zurueck, frueh.tasten_art, frueh.sperr_art
    bad = [t for t in ["Hör sofort auf!", "Sofort aufhören!", "Nicht senden!", "Stopp, stopp, nicht senden!", "Mach das nicht.",
                       "Nein, nicht abschicken!"] if not nz(t)] + \
          [t for t in ["Sag ihm, ich komme doch nicht.", "Kannst du mal kurz Outlook aufmachen, ich will doch nicht,",
                       "Bitte nicht senden, sondern nur speichern", "Hör dir das mal an"] if z(t)] + \
          [t for t in ["Öffne Outlook, ähm, bitte doch nicht", "Öffne Paint. Ach, lass es."] if not z(t) or nz(t)]
    r.append(check("Stopp-Sätze („Hör sofort auf!“, „Nicht senden!“) nehmen zurück; „… ich komme doch nicht“ mitten im Satz nicht",
                   not bad, str(bad)))
    want = {"ctrl+shift+enter": "senden", "alt+enter": "senden", "ctrl+alt+enter": "senden", "ctrl+s": "senden",
            "ctrl+shift+s": "senden", "ctrl+shift+v": "tippen", "ctrl+alt+v": "tippen", "shift+enter": "tippen",
            "h": "taste", "shift+m": "taste", "space": "taste", "7": "taste",
            "ctrl+c": None, "ctrl+a": None, "tab": None, "win": None, "f5": None, "alt+tab": None, "esc": None}
    bad = {k: ta(k) for k, v in want.items() if ta(k) != v}
    r.append(check("Tasten: jede Enter-Kombination und Speichern = senden; Einfügen-Varianten = tippen; Einzelzeichen = taste",
                   not bad, str(bad)))
    said = "Schreib Max hallo"
    folge = [s("press", "press " + k, k, 0, said, ["press h", "press a"][:n], False, False) for n, k in enumerate("hal")]
    r.append(check("Einzeltasten: zwei Kürzel laufen, eine Folge (Text Buchstabe für Buchstabe) wird als Tippen gehalten",
                   folge[:2] == [None, None] and (folge[2] or [0])[0] == "tippen"
                   and s("press", "press l", "l", 1, said, ["press h", "press a"], False, False) is None, str(folge)))
    rw = frueh.redet_weiter
    r.append(check("Enter im Startmenü: frei, wenn der Nutzer nach dem Begriff weiterredet; nicht bei Rücknahme oder Füllwörtern",
                   rw("Öffne mal Power Point und zeichne einen", "PowerPoint") and not rw("Öffne Outlook ähm bitte doch nicht", "Outlook")
                   and not rw("Öffne Outlook ähm bitte", "outlook") and not rw("Öffne Outlook nein Teams bitte öffnen", "outlook")))
    r.append(check("Denkpause: Text ohne Satzende („…heute“, „… und“) gilt als offen, „… Freitag.“ nicht",
                   frueh.satz_offen("ich schaff es heute") and frueh.satz_offen("Öffne Paint und") and frueh.satz_offen("Hallo,")
                   and not frueh.satz_offen("das Treffen ist am Freitag.") and not frueh.satz_offen("")))

    # --- Angriff 1: Esc Esc (die exe endet von selbst) ist ein harter Stopp ---
    def kill(e):
        async def k():
            e.proc.kill()
        e.sync(k())
    e = Neu(mode="sicher", cmd_ms=400)
    e.script = [comp(click(), click(30, 40), click(50, 60)), comp(click(70, 80)), (None, "OK", [])]
    e.sag("Öffne Outlook und schreib Max")
    wait_for(lambda: "click 10,20" in e.fake("exec"), 4)
    kill(e)
    wait_for(lambda: not e.busy, 3)
    e.stueck("dass ich heute später komme", more=False)      # Rest der Rede kommt nach Esc Esc an
    time.sleep(.6)
    eins = [t for _, t in e.tasks]
    e.ruhe()
    time.sleep(.2)
    e.sag("Öffne den Rechner", more=False)                     # neuer Sprechbeginn zählt wieder
    wieder = wait_for(lambda: len(e.tasks) == 2, 3)
    e.ruhe(); e.idle(); e.close()
    r.append(check("Esc Esc: Der Rest der laufenden Rede startet KEINEN neuen Auftrag; ein neuer Sprechbeginn zählt wieder",
                   eins == ["Öffne Outlook und schreib Max"] and wieder, f"{eins}, {wieder}"))
    e = Neu(mode="sicher")
    e.delay = .6
    e.script = [comp(click()), comp(click(30, 40)), (None, "OK", [])]
    e.sag("Öffne Outlook")
    wait_for(lambda: len(e.calls) == 1, 3)
    e.stueck("und schreib Max eine Mail", more=True)
    time.sleep(.05)
    kill(e)
    wait_for(lambda: not e.busy, 3)
    time.sleep(.6)
    r.append(check("Esc Esc: Auch eine wartende Fortsetzung wird nicht zum neuen Auftrag",
                   [t for _, t in e.tasks] == ["Öffne Outlook"] and not e.busy, str([t for _, t in e.tasks])))
    e.ruhe(); e.idle(); e.close()

    # --- Angriff 2+3: Tipp-Sperre über Einzeltasten und unbekannte Sende-/Einfüge-Tasten ---
    for mode in ("sicher", "yolo"):
        e = Neu(mode=mode)
        e.inspector = Fokus("Nachricht schreiben")
        e.script = [comp(*[keys(k) for k in "hallo"], keys("space"), keys("shift", "m"), keys("a"), keys("x")), (None, "OK", [])]
        e.sag("Schreib Max hallo und")
        wait_for(lambda: e.fake("held"), 5)
        ex, he = list(e.fake("exec")), list(e.fake("held"))
        e.ruhe(); e.idle(); e.close()
        r.append(check(f"{mode}: Text Buchstabe für Buchstabe über Einzeltasten wird gehalten, solange der Nutzer spricht",
                       ex == ["press h", "press a"] and he[:1] == ["press l"], f"exec={ex} held={he}"))
    bad = []
    for k in (("ctrl", "shift", "enter"), ("alt", "enter"), ("ctrl", "shift", "v"), ("ctrl", "s")):
        e = Neu(mode="yolo")
        e.inspector = Fokus("Nachricht schreiben")
        e.script = [comp(keys(*k)), (None, "OK", [])]
        e.sag("Schick das ab was da steht")
        wait_for(lambda: e.fake("exec") or e.fake("held"), 4)
        if e.fake("exec") or not e.fake("held"):
            bad.append(("+".join(k), e.fake("exec")))
        e.ruhe(); e.idle(); e.close()
    r.append(check("YOLO, Chatfeld, Nutzer spricht: Strg+Umschalt+Enter, Alt+Enter, Strg+Umschalt+V, Strg+S werden gehalten",
                   not bad, str(bad)))

    # --- Messung: Enter im Startmenü läuft nicht mehr in eine Rücknahme hinein ---
    e = Neu(mode="yolo")
    e.inspector = Fokus("Nachricht schreiben")
    e.delay = .05
    old = frueh.START_RUHE, frueh.START_WARTEN
    frueh.START_RUHE, frueh.START_WARTEN = .5, 1.2
    try:
        e.script = [comp(keys("win"), typ("outlook"), keys("enter")), (None, "OK", [])]
        e.laut()
        e.teil("Öffne Outlook")
        wait_for(lambda: "type outlook" in e.fake("exec"), 4)
        e.teil("Öffne Outlook ähm bitte")
        time.sleep(.25)
        vor = "press enter" in e.fake("exec")
        e.teil("Öffne Outlook ähm bitte doch nicht")
        e.stueck("Öffne Outlook, ähm, bitte doch nicht.", more=False)
        e.ruhe()
        done = e.idle()
        r.append(check("„Öffne Outlook, ähm, bitte doch nicht“: Win und der Name laufen, Enter nicht; Auftrag zurückgenommen",
                       done and not vor and e.fake("exec") == ["press win", "type outlook"]
                       and e.kinds("agent")[-1:] == ["Zurückgenommen."], f"{e.fake('exec')}, {e.kinds('agent')}"))
        e.close()
        e = Neu(mode="yolo")
        e.inspector = Fokus("Nachricht schreiben")
        e.delay = .05
        e.script = [comp(keys("win"), typ("outlook"), keys("enter")), (None, "OK", [])]
        e.laut()
        e.teil("Öffne Outlook und schreib Max eine")
        t = time.monotonic()
        ok = wait_for(lambda: "press enter" in e.fake("exec"), 3)
        dt = (e.at_of("exec", "press enter") or 9e9) - (e.at_of("exec", "type outlook") or 0)
        r.append(check("Nutzer redet erkennbar weiter („… und schreib Max eine“): Enter im Startmenü läuft ohne Wartezeit",
                       ok and dt < .4, f"{dt:.2f} s"))
        e.stueck("Öffne Outlook und schreib Max eine Mail.", more=False)
        e.ruhe(); e.idle(); e.close()
        del t
    finally:
        frueh.START_RUHE, frueh.START_WARTEN = old

    # --- Praxis 1: Wer länger als HALT_MAX am Stück redet, gilt nicht als „fertig“ ---
    since = len(ls.events())
    old = frueh.HALT_MAX
    frueh.HALT_MAX = .6
    try:
        e = Neu(exe=False)
        e.delay = 5
        e.laut()
        text = "Schreib in den Editor Hallo Welt"
        e.teil(text)
        t0, stufen, fertig = time.monotonic(), [], []
        while time.monotonic() - t0 < 2.2:                 # der Nutzer redet weiter, weit über HALT_MAX und das Doppelte
            text += " und noch mehr"
            e.teil(text)
            time.sleep(.15)
            stufen.append(e.sync(_stufe(e))[0])
            fertig.append(e.rede is not None and e.rede.fertig)
        e.stueck(text + ".", more=False)
        e.ruhe()
        frei = wait_for(lambda: e.rede is None or e.sync(_stufe(e))[0] >= 1, 3)
        r.append(check("lange Rede (länger als 2 × HALT_MAX): Sperre bleibt Stufe 0 und „fertig“ aus, solange Text kommt; danach frei",
                       set(stufen) == {0} and not any(fertig) and frei, f"{stufen}, {fertig}, {frei}"))
        time.sleep(.3)
        r.append(check("… und voice.end steht genau einmal im Log", len(ev("voice.end", since)) == 1, str(len(ev("voice.end", since)))))
        e.close()
    finally:
        frueh.HALT_MAX = old

    # --- Messung: Denkpause mitten im Satz gibt das Tippen noch nicht frei ---
    old = frueh.RUHE_OFFEN
    frueh.RUHE_OFFEN = 1.2
    try:
        e = Neu(exe=False)
        e.delay = 5
        e.sag("Schreib Jana: Ich schaffe es heute")
        e.ruhe()
        time.sleep(TIPPEN + .25)
        offen = e.sync(_stufe(e))[0]
        e.close()
        e = Neu(exe=False)
        e.delay = 5
        e.sag("Schreib Jana: Ich schaffe es heute nicht.")
        e.ruhe()
        time.sleep(TIPPEN + .25)
        zu = e.sync(_stufe(e))[0]
        e.close()
        r.append(check("Pause nach offenem Satz („… heute“): noch gesperrt (RUHE_OFFEN); nach „… nicht.“ ist Tippen frei",
                       offen == 0 and zu >= 1, f"offen={offen}, zu={zu}"))
    finally:
        frueh.RUHE_OFFEN = old

    # --- Praxis 4: früher Schnitt hinter „… ich will doch nicht,“ stoppt den Auftrag nicht ---
    e = Neu()
    e.delay = .2
    e.script = [comp(keys("win"), typ("outlook"), keys("enter"))] + [comp({"type": "wait"})] * 3 + [(None, "OK", [])]
    e.laut()
    e.teil("Kannst du mal kurz Outlook aufmachen")
    wait_for(lambda: e.tasks, 2)
    time.sleep(.4)
    e.stueck("Kannst du mal kurz Outlook aufmachen, ich will doch nicht,", more=True)
    time.sleep(.3)
    e.stueck("dass du da was schickst, nur schauen ob Jana geantwortet hat.", more=False)
    e.ruhe()
    done = e.idle()
    fin = [c for c in e.calls if "Nutzer ist fertig" in c]
    r.append(check("„… ich will doch nicht, | dass du da was schickst …“: EIN Auftrag, nicht zurückgenommen, ganzer Satz beim Modell",
                   done and len(e.tasks) == 1 and e.kinds("agent") == ["OK"]
                   and fin and "ich will doch nicht, dass du da was schickst, nur schauen ob Jana geantwortet hat." in fin[-1],
                   f"{[t for _, t in e.tasks]}, {e.kinds('agent')}"))
    e.close()
    e = Neu()
    e.delay = .2
    e.script = [comp(click())] + [comp({"type": "wait"})] * 3
    e.laut()
    e.teil("Öffne Outlook und such")
    wait_for(lambda: "click 10,20" in e.fake("exec"), 3)
    e.stueck("Öffne Outlook und such, ach nee, doch nicht.", more=True)      # früh geschnitten (Satzzeichen), dann Stille
    e.ruhe()
    done = e.idle()
    r.append(check("„…, ach nee, doch nicht.“ und danach wirklich Stille: Der Auftrag wird zurückgenommen",
                   done and e.kinds("agent")[-1:] == ["Zurückgenommen."], str(e.kinds("agent"))))
    e.close()

    # --- Angriff 8: Teiltext und fertiges Stück im selben Durchlauf starten EINEN Auftrag mit dem ganzen Satz ---
    e = Neu()
    e.script = [comp(click()), comp(click(30, 40)), (None, "OK", [])]
    e.laut()

    def both():
        e.on_partial("Öffne Paint")
        e.on_speech("Öffne Paint und mal einen roten Kreis.", True)
    e.at(both)
    wait_for(lambda: len(e.calls) >= 1, 3)
    time.sleep(.3)
    e.ruhe()
    done = e.idle()
    r.append(check("Teiltext + Stück gleichzeitig: ein Auftrag, ein exe-Start, der erste Modellschritt hat den ganzen Satz",
                   done and len(e.tasks) == 1 and len(e.spawns) == 1 and not any("hat Vorrang" in c for c in e.calls)
                   and "spricht noch – der Text kann mitten im Satz enden): Öffne Paint und mal einen roten Kreis." in e.calls[0],
                   f"{[t for _, t in e.tasks]}, {len(e.spawns)}"))
    e.close()

    # --- Angriff 8: getippter Zwischenruf geht auch in einem „ganzen“ Schritt (neue Kette) ans Modell ---
    e = Neu(cmd_ms=500)
    e.script = [comp(click()), comp(click(30, 40)), (None, "OK", [])]
    fut = asyncio.run_coroutine_threadsafe(e.on_utterance("Mal einen Kreis"), e.loop)
    wait_for(lambda: e.fake("stdin") and len(e.calls) == 1 and e.step_lines, 3)

    def zwischen():
        e.prev = None                                   # wie nach einem Fensterwechsel oder einer abgelehnten Karte
        asyncio.ensure_future(e.on_utterance("nimm Blau"))
    e.at(zwischen)
    fut.result(8)
    r.append(check("Zwischenruf vor einem Schritt mit neuer Kette: „nimm Blau“ steht in der Eingabe ans Modell",
                   len(e.calls) >= 2 and "hat Vorrang): nimm Blau" in e.calls[1], str([c[-160:] for c in e.calls[1:2]])))
    e.close()

    # --- Angriff 5: bekannte Fehlerkennung aus Geräusch startet nichts ---
    e = Neu(exe=False)
    e.laut()
    e.teil("Vielen Dank.")
    e.stueck("Vielen Dank.", more=False)
    e.ruhe()
    time.sleep(.3)
    r.append(check("„Vielen Dank.“ (bekannte Fehlerkennung bei Geräusch) startet keinen Auftrag – weder als Teiltext noch als Stück",
                   e.tasks == [], str(e.tasks)))
    e.close()

    # --- Angriff/Praxis: Kosten. Lange Rede, das Modell wartet nur: wenige Modellaufrufe ---
    since = len(ls.events())
    e = Neu()
    e.delay = .05
    e.script = [comp({"type": "wait"}) for _ in range(200)]
    e.laut()
    words = "bitte öffne danach Outlook suche Mail Felix Urlaub Antwort schreibe freundlich Termin Montag Büro".split()
    text, t0, i = [], time.monotonic(), 0
    while time.monotonic() - t0 < 4:                      # 4 s Rede; Stück alle ~0,5 s; Abstand im Test 0,3 s (echt 4 s)
        text.append(words[i % len(words)])
        i += 1
        e.teil(" ".join(text))
        if i % 5 == 0:
            e.stueck(" ".join(text[-5:]), more=True)
            text = []
        time.sleep(.1)
    n = len(e.calls)
    e.script = [(None, "OK", [])]
    e.ruhe()
    done = e.idle()
    ende = ev("task.ende", since)
    r.append(check("lange Rede, Modell wartet nur: höchstens 1 + WECK_MAX Modellaufrufe, solange gesprochen wird (vorher 41 in 12 s)",
                   n <= 1 + frueh.WECK_MAX and done and ende and ende[-1].get("geweckt") == frueh.WECK_MAX
                   and ende[-1].get("modellaufrufe") == len(e.calls), f"{n} Aufrufe, {ende[-1:]}"))
    e.close()

    # --- Praxis 8: Dauergeräusch (kein neuer Lautbeginn): Der nächste Auftrag startet trotzdem aus dem Teiltext ---
    e = Neu(exe=False)
    e.laut()
    e.teil("Öffne Paint")
    wait_for(lambda: e.tasks, 2)
    e.stueck("Öffne Paint.", more=True)
    wait_for(lambda: not e.busy, 3)
    time.sleep(1.5)
    n = len(e.tasks)
    e.teil("Kannst du Outlook öffnen")                    # kein speech_start: der Pegel war nie unten
    ok = wait_for(lambda: len(e.tasks) > n, 1.0)
    e.stueck("Kannst du Outlook öffnen?", more=False)
    time.sleep(.3)
    r.append(check("Dauergeräusch: zweiter Auftrag startet schon aus dem Teiltext, genau einmal",
                   ok and [t for _, t in e.tasks] == ["Öffne Paint", "Kannst du Outlook öffnen"], str([t for _, t in e.tasks])))
    e.close()

    # --- Praxis 9: Admin-Fenster vorn, Windows lehnt den Fensterwechsel ab: weiter statt aufgeben ---
    e = Neu(exe=False)
    e.busy = True
    a = [e.sync(e.activate_window(None, "{}", True)) for _ in range(3)]
    b = e.sync(e.activate_window(None, "{}"))
    r.append(check("Admin vorn, Fensterwechsel abgelehnt: zweimal neues Bild mit Hinweis (Klick-Weg), dann erst Ende; ohne Admin wie bisher",
                   [x["action"] for x in a] == ["view", "view", "done"] and b["action"] == "done"
                   and "abgelehnt" in " ".join(e.notes), f"{a}, {b}"))
    e.busy = False
    e.close()

    # --- Angriff (klein): Der Nutzer setzt neu an, der erste Teiltext fehlt noch: Sperre gilt schon ---
    e = Neu(exe=False)
    e.delay = 5
    e.sag("Schreib Max hallo.", more=False)
    e.ruhe()
    wait_for(lambda: e.rede is not None and e.sync(_stufe(e))[0] >= 2, 4)
    old = frueh.ERSTTEXT
    frueh.ERSTTEXT = 1.0
    try:
        e.laut()
        time.sleep(.5)
        st = e.sync(_stufe(e))[0]
    finally:
        frueh.ERSTTEXT = old
    r.append(check("neuer Lautbeginn ohne Teiltext: bis ERSTTEXT (echt 2,5 s) gilt wieder Stufe 0", st == 0, f"stufe={st}"))
    e.close()
    return r


class Ohr(ls.Rec):
    """Engine „neu“ ohne exe (merkt sich Aufgaben) für listen.session."""
    def __init__(self):
        super().__init__()
        self.at_task = []

    async def run(self, task):
        self.at_task.append(time.monotonic())
        return await super().run(task)


class TextWS(ls.FakeWS):
    """Wie FakeWS; merkt sich je commit die Zahl der bis dahin gesendeten Blöcke."""
    def __init__(self):
        super().__init__()
        self.cuts = []

    async def send_json(self, data):
        if data.get("type") == "input_audio_buffer.commit":
            self.cuts.append(self.appends)
        await super().send_json(data)


def part_session():
    r = []
    loud = struct.pack("<960h", *([8000, -8000] * 480))
    quiet = bytes(1920)
    listen.reserve, listen.settle = (lambda *a, **k: 1), (lambda *a, **k: None)
    blocks = [quiet] * 20
    while len(blocks) < 20 + 500:
        blocks += [loud] * 34 + [quiet] * 6
    n_rede = len(blocks) - 20
    blocks += [quiet] * 60
    since = len(ls.events())

    class Ear(ls.Ear):
        voice = False
        first_voice = None

        def __init__(self):
            super().__init__()
            self.starts, self.ends, self.logs = 0, 0, []

        def on_speech(self, text, more=False):
            self.speech.append((text, more))

        def speech_start(self, offen=0):
            self.starts += 1

        def speech_end(self, at):
            self.ends += 1
            self.listening = False

        def speech_log(self, phase, **d):
            self.logs.append((phase, d))

    async def go():
        ear, ws, q = Ear(), TextWS(), asyncio.Queue()
        ear.sprache = "neu"
        for b in blocks:
            q.put_nowait(b)
        await asyncio.wait_for(listen.session(ear, ls.FakeHttp(ws), q), 20)
        return ear, ws
    ear, ws = asyncio.run(go())
    gruende = [d.get("reason") for p, d in ear.logs if p == "commit"]
    r.append(check("listen (neu): 20 s flüssig -> mehrere Stücke (takt …, pause); more=True außer beim letzten",
                   len(ear.speech) >= 3 and all(m for _, m in ear.speech[:-1]) and not ear.speech[-1][1]
                   and gruende[0] == "takt" and gruende[-1] == "pause", f"{ear.speech}, {gruende}"))
    # Kein Ton geht am Schnitt verloren oder doppelt: Vorlauf (Ring) + jeder Block ab Lautbeginn genau einmal.
    r.append(check("listen (neu): am Schnitt geht kein Block verloren und keiner doppelt",
                   n_rede + 29 <= ws.appends <= n_rede + 30 + listen.PRE_BLOCKS if hasattr(listen, "PRE_BLOCKS")
                   else n_rede + 20 <= ws.appends <= n_rede + 50, f"{ws.appends} gesendet, Rede {n_rede} Blöcke, Schnitte {ws.cuts}"))
    r.append(check("listen (neu): erstes Stück <= 6 s nach dem ersten Laut abgeschickt, ein Start, ein Ende",
                   ws.cuts and ws.cuts[0] * .04 <= 6.0 and ear.starts == 1 and ear.ends == 1,
                   f"{ws.cuts[:2]}, {ear.starts}, {ear.ends}"))
    del since
    return r


# ---------- 3. Start (Engine ohne exe) ----------
def part_start():
    r = []
    since = len(ls.events())
    e = Neu(exe=False)
    t = time.monotonic()
    e.laut()
    e.teil("Hi, kannst du")
    e.stueck("Hi, kannst du vielleicht Outlook öffnen und dann", more=True)
    ok = wait_for(lambda: e.tasks, 1.0)
    dt = (e.tasks[0][0] - t) if ok else 9
    r.append(check("„Hi, kannst du vielleicht Outlook öffnen und dann …“: Auftrag startet sofort nach dem ersten Stück, "
                   "obwohl der Nutzer noch spricht", ok and dt < .3 and e.talking, f"{dt:.2f} s"))
    d = ev("utt.dispatch", since)
    ts = ev("task.start", since)
    r.append(check("Log: utt.dispatch und task.start mit ms_seit_voice_start und provisorisch=true, kein Text",
                   d and d[-1].get("provisorisch") is True and isinstance(d[-1].get("ms_seit_voice_start"), int)
                   and ts and ts[-1].get("provisorisch") is True and "Outlook" not in json.dumps(d + ts), f"{d}, {ts}"))
    e.ruhe()
    e.idle()
    e.close()

    e = Neu(exe=False)
    e.laut()
    e.stueck("Hi, ähm, also", more=True)
    time.sleep(.25)
    leer = list(e.tasks)
    e.stueck("öffne den Rechner", more=False)
    wait_for(lambda: e.tasks, 1.0)
    r.append(check("nur Füllwörter starten nichts; sie stehen dann vor dem nächsten Stück (ein Auftrag)",
                   leer == [] and [x for _, x in e.tasks] == ["Hi, ähm, also öffne den Rechner"], f"{leer}, {e.tasks}"))
    e.ruhe()
    e.idle()
    e.close()

    e = Neu(exe=False)
    e.laut()
    e.stueck("Ach nein, doch nicht.", more=False)
    e.ruhe()
    time.sleep(.3)
    r.append(check("„doch nicht“ im Leerlauf startet nichts", e.tasks == [] and "Zurückgenommen" in e.kinds("toast"),
                   f"{e.tasks}, {e.kinds('toast')}"))
    e.close()

    # Dauergeräusch: „talking“ bleibt an, es kommt aber kein Text mehr -> nichts wird aufgehalten.
    e = Neu(exe=False)
    e.laut()
    e.teil("Öffne")
    e.stueck("Öffne den Editor", more=True)
    wait_for(lambda: e.tasks, 1.0)
    time.sleep(.15)
    s0 = e.sync(_stufe(e))
    time.sleep(frueh.STUMM + SENDEN + .2)             # weiter „laut“ (Musik), kein neuer Text
    s2 = e.sync(_stufe(e))
    r.append(check("Dauergeräusch nach dem Auftrag: Sperre endet ohne Sprechende (Laut ohne Text zählt nicht)",
                   s0 == (0, True) and s2[0] == 2 and s2[1] is True, f"{s0}, {s2}"))
    e.close()

    # Dauergeräusch ohne jeden Text: getippter Auftrag läuft und endet normal.
    e = Neu(exe=False)
    e.laut()
    time.sleep(frueh.ERSTTEXT + .1)
    fut = asyncio.run_coroutine_threadsafe(e.on_utterance("Öffne den Rechner"), e.loop)
    fut.result(5)
    r.append(check("Dauergeräusch ohne Text: getippter Auftrag startet und endet trotzdem",
                   [x for _, x in e.tasks] == ["Öffne den Rechner"] and not e.busy, str(e.tasks)))
    e.close()
    return r


def part_teiltext():
    """Vorläufiger Start schon aus dem Teiltext (vor dem ersten fertigen Stück)."""
    r = []
    since = len(ls.events())
    e = Neu()
    e.delay = .3
    e.script = [comp(keys("win"), typ("paint"), keys("enter")), (None, "OK", [])]
    t = time.monotonic()
    e.laut()
    e.teil("Hi, kannst du")
    time.sleep(.1)
    eins = list(e.tasks)
    e.teil("Hi, kannst du mal Paint")
    ok = wait_for(lambda: e.tasks, 1.0)
    dt = e.tasks[0][0] - t if ok else 9
    r.append(check("Teiltext mit dem ersten Wort mit Inhalt startet den Auftrag sofort – vor dem ersten fertigen Stück",
                   eins == [] and ok and dt < .4 and e.tasks[0][1] == "Hi, kannst du mal Paint", f"{eins}, {e.tasks}, {dt:.2f}"))
    wait_for(lambda: len(e.calls) == 1, 2)
    time.sleep(.1)
    e.teil("Hi, kannst du mal Paint öffnen und einen")
    e.stueck("Hi, kannst du mal Paint öffnen und einen roten Kreis zeichnen.", more=False)
    wait_for(lambda: len(e.calls) >= 2, 3)
    e.ruhe()
    done = e.idle()
    d = ev("utt.dispatch", since)
    r.append(check("… das fertige Stück gehört zum selben Auftrag; der laufende Modellaufruf wird NICHT abgebrochen, "
                   "der nächste Schritt bekommt den ganzen Text",
                   done and len(e.tasks) == 1 and len(e.spawns) == 1 and e.aborted == 0 and len(e.calls) >= 2
                   and "Hi, kannst du mal Paint öffnen und einen roten Kreis zeichnen." in e.calls[1]
                   and "Paint öffnen und einen roten Kreis zeichnen. Hi" not in e.calls[1]
                   and len(d) == 1 and d[0].get("teiltext") is True, f"{e.tasks}, {e.calls[1][-300:] if len(e.calls) > 1 else ''}, {d}"))
    r.append(check("… Start-Abfolge läuft, nichts doppelt", e.fake("exec") == ["press win", "type paint", "press enter"],
                   str(e.fake("exec"))))
    e.close()

    e = Neu()
    e.delay = .25
    e.script = [comp(keys("win"), typ("paint"), keys("enter")), (None, "OK", [])]
    e.laut()
    e.teil("Öffne Paint")
    wait_for(lambda: len(e.calls) == 1, 2)
    e.stueck("Öffne Paint.", more=False)
    wait_for(lambda: "press enter" in e.fake("exec"), 3)
    e.ruhe()
    done = e.idle()
    r.append(check("fertiges Stück gleich dem Teiltext: keine „spricht weiter“-Zeile, kein zusätzlicher Modellaufruf dafür",
                   done and len(e.tasks) == 1 and not any("spricht weiter" in c for c in e.calls), f"{len(e.calls)}"))
    e.close()

    e = Neu(exe=False)
    e.laut()
    e.teil("Hi, kannst du vielleicht mal")
    time.sleep(.25)
    r.append(check("Teiltext nur aus Füllwörtern startet nichts", e.tasks == [], str(e.tasks)))
    e.close()

    e = Neu()
    e.delay = .5
    e.script = [comp(keys("win"), typ("outlook"), keys("enter"))]
    e.laut()
    e.teil("Öffne Outlook")
    wait_for(lambda: len(e.calls) == 1, 2)
    e.stueck("Öffne Outlook, ach nein, doch nicht.", more=False)
    done = e.idle(5)
    e.ruhe()
    r.append(check("Start aus Teiltext, dann „… doch nicht“ im fertigen Stück: sofort Stopp, nichts ausgeführt",
                   done and e.fake("exec") == [] and e.kinds("agent")[-1:] == ["Zurückgenommen."],
                   f"{e.fake('exec')}, {e.kinds('agent')}"))
    e.close()

    # Das Modell meldet auf einen kurzen Teiltext schon „fertig“; mehr Teiltext weckt den Auftrag wieder (am Anfang,
    # solange noch nichts ausgeführt ist). Danach weckt nur noch ein fertiges Stück.
    e = Neu()
    e.script = [(None, "Was soll ich öffnen?", []), comp(click(70, 80)), comp({"type": "wait"}), (None, "OK", [])]
    e.laut()
    e.teil("Öffne")
    wait_for(lambda: len(e.calls) == 1, 2)
    time.sleep(.3)
    still = e.busy and e.kinds("agent") == []
    e.teil("Öffne bitte den Rechner")
    ok = wait_for(lambda: "click 70,80" in e.fake("exec"), 4)
    wait_for(lambda: len(e.calls) == 3, 2)
    e.teil("Öffne bitte den Rechner und rechne dann zwölf mal zwölf")
    time.sleep(.5)
    spaeter = len(e.calls)                              # nach der ersten Aktion weckt Teiltext nicht mehr (Kosten)
    e.stueck("Öffne bitte den Rechner und rechne dann zwölf mal zwölf.", more=False)
    e.ruhe()
    done = e.idle()
    r.append(check("Antwort auf ein Bruchstück wird nicht gezeigt; mehr Teiltext weckt am Anfang sofort, nach der ersten Aktion nicht mehr",
                   still and ok and spaeter == 3 and done and len(e.spawns) == 1 and "Was soll ich öffnen?" not in e.kinds("agent")
                   and any("ganzer Text bis jetzt): Öffne bitte den Rechner" in c for c in e.calls),
                   f"{still}, {ok}, {spaeter}, {e.kinds('agent')}"))
    e.close()
    return r


async def _stufe(e):
    return e.sperrstufe(), e.talking


# ---------- 4. Ablauf mit exe ----------
def part_diktat():
    """Diktat mit Pause: nichts wird getippt, solange gesprochen wird; alles genau einmal."""
    r = []
    since = len(ls.events())
    e = Neu()
    e.delay = .12
    e.script = [comp(click(), typ("Hallo Welt,")), comp(typ("Hallo Welt,")),
                comp(typ(" viele Grüße.")), comp(typ(" viele Grüße.")), (None, "OK", [])]
    e.sag("Schreib in den Editor: Hallo Welt,")
    ok1 = wait_for(lambda: "type Hallo Welt," in e.fake("held"), 4)
    vorher = [c for c in e.fake("exec") if c.startswith("type")]
    r.append(check("Diktat: Klick ins Feld sofort, Tippen zurückgehalten, solange der Nutzer spricht",
                   ok1 and vorher == [] and "click 10,20" in e.fake("exec"), f"{e.fake('held')}, {e.fake('exec')}"))
    t_ruhe = time.monotonic()
    e.ruhe()                                             # Denkpause (echt 2,5 s > 1,5 s)
    ok2 = wait_for(lambda: "type Hallo Welt," in e.fake("exec"), 4)
    t_tipp = e.at_of("exec", "type Hallo Welt,") or 0
    r.append(check("Diktat: nach der Ruhe (RUHE_TIPPEN) plant das Modell neu und tippt – nicht früher",
                   ok2 and t_tipp - t_ruhe >= TIPPEN - .05, f"{t_tipp - t_ruhe:.2f} s"))
    fertig = next((c for c in e.calls if "Nutzer ist fertig. Ganzer Auftrag: Schreib in den Editor: Hallo Welt," in c), "")
    r.append(check("Diktat: Modell bekommt „Zurückgehalten …“ und „Nutzer ist fertig. Ganzer Auftrag: …“",
                   "Zurückgehalten und NICHT ausgeführt" in fertig, str(e.calls[1:2])[:300]))
    e.laut()                                             # der Nutzer diktiert weiter
    e.teil("viele")
    e.stueck("viele Grüße.", more=False)
    ok3 = wait_for(lambda: "type  viele Grüße." in e.fake("held"), 4)
    time.sleep(.1)
    e.ruhe()
    done = e.idle()
    typed = [c for c in e.fake("exec") if c.startswith("type")]
    r.append(check("Diktat mit Pause: beide Teile vollständig und genau einmal getippt, EIN Auftrag, ein exe-Start",
                   ok3 and done and typed == ["type Hallo Welt,", "type  viele Grüße."] and len(e.spawns) == 1
                   and len(e.tasks) == 1 and e.kinds("agent") == ["OK"], f"{typed}, {len(e.spawns)}, {e.tasks}, {e.kinds('agent')}"))
    spaet = next((c for c in e.calls if "viele Grüße." in c and "Schon getippt" in c), "")
    r.append(check("Diktat: Fortsetzung beim Modell mit „Schon getippt … Hallo Welt,“ (gegen doppeltes Tippen)",
                   "Hallo Welt," in spaet.split("Schon getippt", 1)[-1], str(e.calls[2:4])[:400]))
    h, rel = ev("gate.hold", since), ev("gate.release", since)
    r.append(check("Log: gate.hold / gate.release mit Art und Grund, --guard-type an die exe",
                   len(h) >= 2 and h[0].get("art") == "tippen" and any(x.get("grund") == "ruhe" for x in rel)
                   and "--guard-type" in e.spawns[0], f"{h}, {rel}"))
    e.close()
    return r


def part_korrektur():
    r = []
    since = len(ls.events())
    e = Neu(cmd_ms=250)
    e.delay = .05
    e.script = [comp(keys("win"), typ("outlook"), keys("enter")), comp(typ("teams"), keys("enter")), (None, "OK", [])]
    e.sag("Öffne Outlook")
    ok = wait_for(lambda: "press win" in e.fake("exec"), 4)
    e.teil("ach")
    e.stueck("ach nein, Teams", more=False)
    wait_for(lambda: "press enter" in e.fake("exec"), 4)
    e.ruhe()
    done = e.idle()
    ex = e.fake("exec")
    r.append(check("„Öffne Outlook … ach nein, Teams“: laufender Stapel sofort unterbrochen, Ergebnis ist Teams",
                   ok and done and ex == ["press win", "type teams", "press enter"] and "type outlook" in e.fake("interrupted") + e.fake("held")     # unterbrochen oder Prüffrage mit Nein beantwortet
                   and len(e.spawns) == 1, f"{ex}, {e.fake('interrupted')}, {e.fake('held')}, {len(e.spawns)}"))
    r.append(check("Korrektur: beim nächsten Schritt als „Nutzer (spricht weiter – ganzer Text bis jetzt): …“ beim Modell",
                   len(e.calls) >= 2 and "Nutzer (spricht weiter – ganzer Text bis jetzt): Öffne Outlook ach nein, Teams" in e.calls[1], str(e.calls[1:2])[:300]))
    r.append(check("Start-Abfolge Win -> kurze Eingabe -> Enter läuft, obwohl der Nutzer noch spricht (keine Sperre)",
                   ev("gate.hold", since) == [], f"{ev('gate.hold', since)}"))
    sd = ev("steer.delivered", since)
    r.append(check("Log: steer.interrupt und steer.delivered (Latenz in ms)",
                   ev("steer.interrupt", since) and sd and isinstance(sd[-1].get("latenz_ms"), int), f"{sd}"))
    e.close()

    # Korrektur, während das Modell rechnet: Die Befehle dieser Antwort gelten dem alten Ziel und laufen nicht.
    since = len(ls.events())
    e = Neu()
    e.delay = .4
    e.script = [comp(keys("win"), typ("outlook"), keys("enter")), comp(keys("win"), typ("teams"), keys("enter")), (None, "OK", [])]
    e.sag("Öffne Outlook")
    wait_for(lambda: len(e.calls) == 1, 3)
    time.sleep(.1)
    e.stueck("ach nein, Teams", more=False)
    wait_for(lambda: "press enter" in e.fake("exec"), 4)
    e.ruhe()
    done = e.idle()
    r.append(check("Korrektur während des Modellaufrufs: dessen Befehle (Outlook) werden verworfen, Kette bleibt, "
                   "nächster Schritt mit dem ganzen Text -> Teams",
                   done and len(e.calls) >= 2 and "Öffne Outlook ach nein, Teams" in e.calls[1] and "NICHT ausgeführt" in e.calls[1]
                   and e.fake("exec") == ["press win", "type teams", "press enter"] and ev("steer.verworfen", since)
                   and len(e.spawns) == 1, f"{e.calls[1][-300:] if len(e.calls) > 1 else ''}, {e.fake('exec')}"))
    e.close()
    return r


def part_fortsetzung():
    r = []
    since = len(ls.events())
    # Fortsetzung während des Modellaufrufs: kein Abbruch; sie geht beim nächsten Schritt mit (ganzer Text).
    e = Neu()
    e.delay = .35
    e.script = [comp(click()), comp(click(30, 40)), comp(click(50, 60)), (None, "OK", [])]
    e.sag("Hi, kannst du vielleicht Outlook öffnen und dann")
    wait_for(lambda: len(e.calls) == 1, 3)
    time.sleep(.08)
    e.stueck("eine Mail an Felix anfangen", more=True)
    wait_for(lambda: len(e.calls) == 2, 3)
    time.sleep(.08)
    e.stueck("mit dem Betreff Urlaub", more=False)
    wait_for(lambda: len(e.calls) >= 3, 4)
    e.ruhe()
    done = e.idle()
    c = e.calls
    p12 = "Hi, kannst du vielleicht Outlook öffnen und dann eine Mail an Felix anfangen"
    r.append(check("Fortsetzung im laufenden Modellaufruf: kein Abbruch, dessen (umkehrbare) Befehle laufen; "
                   "der nächste Schritt trägt den ganzen Text",
                   done and e.aborted == 0 and len(c) >= 3 and "click 10,20" in e.fake("exec")
                   and "Nutzer (spricht noch – der Text kann mitten im Satz enden): Hi, kannst du vielleicht Outlook öffnen und dann" in c[0]
                   and "Nutzer (spricht weiter – ganzer Text bis jetzt): " + p12 in c[1], f"{e.aborted}, {c[1][-260:] if len(c) > 1 else ''}"))
    fin = [x for x in c if p12 + " mit dem Betreff Urlaub" in x]
    r.append(check("weitere Fortsetzung kommt beim folgenden Schritt an; alles EIN Auftrag (ein exe-Start)",
                   fin and len(e.spawns) == 1 and len(e.tasks) == 1, f"{len(e.spawns)}, {len(e.tasks)}, {c[2][-260:] if len(c) > 2 else ''}"))
    r.append(check("Schlusssignal „Nutzer ist fertig. Ganzer Auftrag: …“ oder letzter Text schon vollständig beim Modell",
                   any("Nutzer ist fertig. Ganzer Auftrag: " + p12 + " mit dem Betreff Urlaub" in x for x in c)
                   or any("ganzer Text bis jetzt): " + p12 + " mit dem Betreff Urlaub" in x for x in c), ""))
    r.append(check("Log: steer.delivered (weg=schritt, Latenz in ms)",
                   ev("steer.delivered", since) and {x.get("weg") for x in ev("steer.delivered", since)} == {"schritt"},
                   str(ev("steer.delivered", since))))
    e.close()

    # „OK“ vom Modell, während der Nutzer noch spricht: Auftrag bleibt offen.
    since = len(ls.events())
    e = Neu()
    e.script = [(None, "OK", []), comp(click(50, 60)), (None, "OK", [])]
    e.sag("Öffne den Editor")
    ok = wait_for(lambda: ev("task.finish_held", since), 3)
    time.sleep(.3)
    offen = e.busy and "done" not in e.fake("end") and e.kinds("agent") == []
    e.stueck("und klick auf Datei", more=False)
    wait_for(lambda: "click 50,60" in e.fake("exec"), 4)
    e.ruhe()
    done = e.idle()
    r.append(check("task.finish gehalten: „OK“ beendet den Auftrag nicht, solange der Nutzer spricht",
                   ok and offen, f"{ok}, busy={e.busy}, {e.fake('end')}"))
    r.append(check("… die Fortsetzung läuft im selben Auftrag weiter und er endet erst nach dem Sprechende",
                   done and "click 50,60" in e.fake("exec") and len(e.spawns) == 1 and e.fake("end") == ["done"]
                   and any("ganzer Text bis jetzt): Öffne den Editor und klick auf Datei" in c for c in e.calls),
                   f"{e.fake('exec')}, {len(e.spawns)}, {e.fake('end')}"))
    e.close()

    # „doch nicht“ während des Auftrags: sofort Stopp, nichts wird ausgeführt.
    e = Neu()
    e.delay = .4
    e.script = [comp(keys("win"), typ("outlook"), keys("enter"))]
    e.sag("Öffne Outlook")
    wait_for(lambda: len(e.calls) == 1, 3)
    e.stueck("ach nein, doch nicht", more=False)
    done = e.idle(5)
    e.ruhe()
    r.append(check("„doch nicht“ während des Auftrags: stoppt sofort, kein Befehl ausgeführt, „Zurückgenommen.“",
                   done and e.fake("exec") == [] and e.kinds("agent")[-1:] == ["Zurückgenommen."],
                   f"{e.fake('exec')}, {e.kinds('agent')}"))
    e.close()
    return r


def part_sperre():
    r = []
    # Enter im Chat (Schutzstufe YOLO): gehalten bis Sprechende + RUHE_SENDEN.
    since = len(ls.events())
    e = Neu(mode="yolo")
    e.inspector = Fokus("Nachricht schreiben")
    e.script = [comp(click(), keys("enter")), comp(keys("enter")), (None, "OK", [])]
    e.sag("Schick Felix das, was da steht, ab")
    ok = wait_for(lambda: "press enter" in e.fake("held"), 4)
    time.sleep(.3)
    frueh_enter = "press enter" in e.fake("exec")
    e.teil("ja genau")                                   # der Nutzer redet bis jetzt (Ruhe zählt ab dem letzten Text)
    t = time.monotonic()
    e.ruhe()
    done = e.idle()
    t_enter = e.at_of("exec", "press enter") or 0
    h = ev("gate.hold", since)
    r.append(check("YOLO: Enter im Chatfeld zurückgehalten, solange gesprochen wird (dieselbe Sperre in allen Stufen)",
                   ok and not frueh_enter and h and h[0].get("art") == "senden" and h[0].get("mode") == "yolo", f"{h}"))
    r.append(check("… Enter erst nach Sprechende + RUHE_SENDEN, neu geplant (nicht blind wiederholt), genau einmal",
                   done and t_enter - t >= SENDEN - .05 and e.fake("exec").count("press enter") == 1 and len(e.calls) == 3,
                   f"{t_enter - t:.2f} s, {e.fake('exec')}, {len(e.calls)} Aufrufe"))
    e.close()

    # Enter im Suchfeld (UIA: Edit „Suchen“) und im Startmenü (Abfolge Win -> Eingabe): erlaubt.
    e = Neu(mode="sicher")
    e.inspector = Fokus("Suchen")
    e.script = [comp(typ("Urlaub"), keys("enter")), (None, "OK", [])]
    e.sag("Such nach Urlaub")
    ok = wait_for(lambda: "press enter" in e.fake("exec"), 4)
    r.append(check("Enter im Suchfeld (Rolle Edit, Name „Suchen“): kurze gesprochene Eingabe + Enter laufen sofort",
                   ok and e.fake("exec") == ["type Urlaub", "press enter"] and e.fake("held") == [], f"{e.fake('exec')}, {e.fake('held')}"))
    e.ruhe()
    e.idle()
    e.close()

    e = Neu(mode="sicher")
    e.inspector = Fokus("Nachricht schreiben")
    e.script = [comp(keys("win"), typ("outlook"), keys("enter")), (None, "OK", [])]
    e.sag("Öffne Outlook und dann")
    ok = wait_for(lambda: "press enter" in e.fake("exec"), 4)
    r.append(check("Enter im Startmenü (Win -> kurze Eingabe -> Enter): läuft sofort, ohne App-Liste",
                   ok and e.fake("exec") == ["press win", "type outlook", "press enter"] and e.fake("held") == [],
                   f"{e.fake('exec')}, {e.fake('held')}"))
    e.ruhe()
    e.idle()
    e.close()

    # Löschen: gehalten. Getippter Auftrag ohne Sprache: keine Sperre.
    e = Neu()
    e.script = [comp(click(), keys("ctrl", "a"), keys("delete")), comp(keys("delete")), (None, "OK", [])]
    e.sag("Lösch den ganzen Text da")
    ok = wait_for(lambda: "press delete" in e.fake("held"), 4)
    vor = list(e.fake("exec"))
    e.ruhe()
    done = e.idle()
    r.append(check("Entf zurückgehalten, solange gesprochen wird; Strg+A (umkehrbar) läuft; danach genau einmal",
                   ok and done and vor == ["click 10,20", "hotkey ctrl+a"] and e.fake("exec").count("press delete") == 1,
                   f"{vor}, {e.fake('exec')}"))
    e.close()

    e = Neu()
    e.script = [comp(click(), typ("Hallo"), keys("enter")), (None, "OK", [])]
    asyncio.run_coroutine_threadsafe(e.on_utterance("Schreib Hallo und Enter"), e.loop).result(8)
    r.append(check("getippter Auftrag (niemand spricht): keine Sperre; die exe fragt trotzdem vor dem Tippen (--guard-type, Nr. 7)",
                   e.fake("exec") == ["click 10,20", "type Hallo", "press enter"] and "--guard-type" in e.spawns[0]
                   and e.fake("held") == [],
                   f"{e.fake('exec')}"))
    e.close()

    # Ohne Sprechende (Dauergeräusch hält „talking“ an): die Sperre löst sich nach STUMM + Ruhe von selbst.
    e = Neu()
    e.script = [comp(click(), typ("Hallo Welt")), comp(typ("Hallo Welt")), (None, "OK", [])]
    e.sag("Schreib Hallo Welt")
    held = wait_for(lambda: "type Hallo Welt" in e.fake("held"), 4)
    done = e.idle(8)                                     # kein ruhe(): Musik läuft weiter, „talking“ bleibt an
    r.append(check("Dauergeräusch: zurückgehaltenes Tippen wird trotzdem frei und der Auftrag endet",
                   held and done and e.talking and e.fake("exec") == ["click 10,20", "type Hallo Welt"],
                   f"{e.fake('held')}, {e.fake('exec')}, busy={e.busy}"))
    e.close()
    return r


def part_admin():
    r = []
    since = len(ls.events())
    e = Neu(admin=True)
    e.script = [comp(keys("win")), comp(click(375, 600)), comp(keys("win")), (None, "OK", [])]
    asyncio.run_coroutine_threadsafe(e.on_utterance("Öffne den Rechner"), e.loop).result(8)
    c = e.calls
    r.append(check("Admin-Fenster vorne: klarer Hinweis ans Modell (erst normales Fenster nach vorne), auch beim Folgeschritt",
                   len(c) >= 3 and frueh.ADMIN in json.loads(json.dumps(c[0])).replace("\\n", "\n")
                   and "Admin-Rechten" in c[1] and "Admin-Rechten" not in c[2], f"{[x[:160] for x in c[:3]]}"))
    r.append(check("… keine Taste ins Admin-Fenster; nach dem Klick auf ein normales Fenster geht es weiter, Auftrag endet normal",
                   e.fake("blocked") == ["press win"] and e.fake("exec") == ["click 375,600", "press win"]
                   and e.fake("end") == ["done"], f"{e.fake('blocked')}, {e.fake('exec')}, {e.fake('end')}"))
    r.append(check("Log: admin.vorne", len(ev("admin.vorne", since)) == 2, str(ev("admin.vorne", since))))
    e.close()
    return r


def part_log():
    r = []
    since = len(ls.events())
    e = Neu()
    e.script = [comp(click()), (None, "OK", [])]
    e.sag("Klick auf Weiter", teil=True)
    wait_for(lambda: "click 10,20" in e.fake("exec"), 4)
    e.ruhe()
    e.idle()
    e.close()
    names = {x.get("event") for x in ls.events()[since:]}
    want = {"voice.start", "asr.first_partial", "utt.dispatch", "task.start", "cmd.first_visible", "voice.end"}
    fv = ev("cmd.first_visible", since)
    r.append(check("Log je Auftrag: voice.start, asr.first_partial, utt.dispatch, task.start, cmd.first_visible, voice.end",
                   want <= names and fv and 0 <= fv[0].get("ms_seit_voice_start", -1) < 5000 and fv[0].get("befehl") == "click",
                   f"fehlt {want - names}, {fv}"))
    alles = json.dumps(ls.events(), ensure_ascii=False)
    r.append(check("Log enthält keine gesprochenen Texte (nur Längen und Zeiten)",
                   not any(w in alles for w in ("Outlook", "Hallo Welt", "Felix", "Urlaub", "Teams")), ""))
    return r


class Echt(Neu):
    """Wie Neu, aber mit der echten Zuruf.exe im Trockenlauf (--dry-input, --fake-screens): keine Eingabe am PC."""
    def __init__(self, **kw):
        super().__init__(**kw)
        self.extra_args = ["--dry-input", "--fake-screens", "1920x1080"]
        self.results = []

    async def spawn(self, args, env):
        assert "--dry-input" in args and "--fake-screens" in args, "Test darf keine echte Eingabe auslösen"
        self.spawns.append(list(args))
        return await desktop.Engine.spawn(self, args, env)

    async def turn(self, n, event, task):
        self.results.append(list(event.get("results", [])))
        return await super().turn(n, event, task)


STOERUNG = ("Live-Ziel oder Freigabe verloren", "Eingabe durch Nutzer", "Nutzer hat Maus/Tastatur benutzt")


def echt_lauf(fn, tries=5):
    """Echte Maus-/Tastatureingaben am PC brechen die exe ab: dann nach Leerlauf wiederholen (wie live_guard)."""
    for attempt in range(tries):
        _idle()
        e, out = fn()
        text = json.dumps([e.kinds("agent"), e.calls], ensure_ascii=False)
        if not any(n in text for n in STOERUNG):
            return e, out, attempt
        e.close()
    return e, out, tries


def _idle(need_ms=1500, limit_s=20):
    import ctypes

    class LII(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
    info = LII(8, 0)
    end = time.time() + limit_s
    while time.time() < end:
        ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info))
        if (ctypes.windll.kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF >= need_ms:
            return
        time.sleep(.1)


def part_echt():
    """Protokoll mit der echten exe: Frage vor dem Tippen, „held“ beendet nur die Runde, Unterbrechung, ZURUF_DONE."""
    r = []
    if not (Path(desktop.__file__).resolve().parents[1] / "build" / "Zuruf.exe").exists():
        return [check("echte exe: build\\Zuruf.exe fehlt", False)]

    def diktat():
        since = len(ls.events())
        e = Echt()
        e.delay = .1
        e.script = [comp(click(), typ("Hallo Welt")), comp(typ("Hallo Welt")), (None, "OK", [])]
        e.sag("Schreib Hallo Welt")
        held = wait_for(lambda: ev("gate.hold", since), 10)
        time.sleep(.3)
        e.ruhe()
        done = e.idle(20)
        return e, (since, held, done)
    e, (since, held, done), n = echt_lauf(diktat)
    flat = [x for step in e.results for x in step]
    fv = ev("cmd.first_visible", since)
    r.append(check("echte exe (Trockenlauf): fragt vor dem Tippen (--guard-type); „held“ beendet die Runde, nicht den Lauf",
                   held and done and ["info", "held"] in e.results and len(e.spawns) == 1 and e.kinds("agent")[-1:] == ["OK"],
                   f"{e.results}, {e.kinds('agent')}, Störungen {n}"))
    r.append(check("echte exe: nach der Ruhe läuft das neu geplante Tippen; ZURUF_DONE -> cmd.first_visible (dry)",
                   flat.count("held") == 1 and flat.count("info") >= 2 and "cancelled" not in flat and fv and fv[0].get("dry") is True and fv[0].get("befehl") == "click",
                   f"{e.results}, {fv}"))
    e.close()

    def korrektur():
        e = Echt()
        e.delay = .1
        e.script = [comp(click(), {"type": "wait"}, {"type": "wait"}, click(30, 40)), comp(click(50, 60)), (None, "OK", [])]
        e.sag("Klick auf Outlook")
        wait_for(lambda: len(e.calls) >= 1, 10)
        time.sleep(.9)                                   # die exe ist im Stapel (wartet 1 s je wait)
        e.stueck("ach nein, das andere", more=False)
        wait_for(lambda: len(e.calls) >= 2, 10)
        e.ruhe()
        done = e.idle(20)
        return e, done
    e, done, n = echt_lauf(korrektur)
    erste = e.results[1] if len(e.results) > 1 else []
    r.append(check("echte exe: {\"interrupt\": true} beendet den laufenden Stapel vor dem nächsten Befehl, der Lauf geht weiter",
                   done and erste == ["info", "cancelled"] and len(e.spawns) == 1
                   and len(e.calls) >= 2 and "ganzer Text bis jetzt): Klick auf Outlook ach nein, das andere" in e.calls[1],
                   f"{e.results}, Störungen {n}"))
    e.close()
    return r


# ---------- Schritt 1: erster Schritt ohne Bild-Runde, Sofort-Rückmeldung, Zuruf selbst vorne ----------
class FakeGui:
    """Fenster-Zustand statt Windows: wer ist vorne, welche Fenster gibt es (Reihenfolge wie Alt+Tab)."""
    def __init__(self, wins, order, fg, fail=False):
        self.wins, self.order, self.fg, self.fail, self.sets = wins, order, fg, fail, []

    def GetForegroundWindow(self):
        return self.fg

    def SetForegroundWindow(self, h):
        self.sets.append(h)
        if self.fail:
            raise OSError("verweigert")
        self.fg = h

    def IsWindow(self, h):
        return h in self.wins and not self.wins[h].get("zu")

    def IsWindowVisible(self, h):
        return self.IsWindow(h) and self.wins[h].get("sichtbar", True)

    def IsIconic(self, h):
        return bool(self.wins.get(h, {}).get("mini"))

    def GetWindow(self, h, n):
        return 0

    def GetWindowLong(self, h, n):
        return self.wins.get(h, {}).get("ex", 0)      # nur GWL_EXSTYLE wird gefragt

    def GetWindowRect(self, h):
        return self.wins.get(h, {}).get("rect", (0, 0, 800, 600))

    def GetWindowText(self, h):
        return self.wins.get(h, {}).get("titel", "")

    def EnumWindows(self, fn, x):
        for h in self.order:
            fn(h, x)


def vorne_lauf(wins, order, fg, letztes, ui_pids=(), fail=False, text="Öffne Paint"):
    """Ein Sprach-Auftrag, während das Fenster fg vorne ist. Gibt (Engine, FakeGui, Vordergrund beim exe-Start,
    ms vom Teiltext bis zum exe-Start, fertig)."""
    g = FakeGui(wins, order, fg, fail)
    real = desktop.gui, desktop.target_pid, getattr(desktop, "cloaked", None)
    desktop.gui, desktop.target_pid = g, lambda h: wins.get(h, {}).get("pid", 0)
    desktop.cloaked = lambda h: bool(wins.get(h, {}).get("cloaked"))
    try:
        e = Neu(mode="yolo")
        e.ui_pids = [os.getpid(), *ui_pids]
        e.foreground = letztes
        e.script = [comp(keys("win"), typ("Paint")), (None, "OK", [])]
        seen = {}
        spawn = e.spawn

        async def spy(args, env):
            seen["fg"], seen["at"] = g.GetForegroundWindow(), time.monotonic()
            return await spawn(args, env)
        e.spawn = spy
        e.laut()
        t = time.monotonic()
        e.teil(text)
        wait_for(lambda: "at" in seen, 3)
        e.stueck(text + ".", more=False)
        e.ruhe()
        done = e.idle(8)
        ms = round((seen["at"] - t) * 1000) if "at" in seen else None
        return e, g, seen.get("fg"), ms, done
    finally:
        desktop.gui, desktop.target_pid, desktop.cloaked = real


def part_schritt1():
    r = []

    def fertig(e, n=1, t=8.0):
        """busy endet vor der Antwort. Erst nach deren Übergabe den Test auswerten."""
        return wait_for(lambda: len(e.tasks) >= n, 3) and wait_for(
            lambda: not e.busy and len(e.kinds("agent")) >= n, t)
    # --- 1. Erstes Bild: als Antwort auf einen screenshot-Aufruf (so erwartet es das computer-Werkzeug)
    bad = [t for t in ["Öffne Paint", "Kannst du vielleicht mal Outlook", "Schreib in den Editor", "den Explorer aufmachen"]
           if not frueh.reif(t)] + \
          [t for t in ["Öffne", "Öffne mal", "Schreib in den", "Ich möchte, dass du jetzt den", "Hi, kannst du", ""]
           if frueh.reif(t)]
    r.append(check("reif(): zwei tragende Wörter oder eins im Satz ab vier Wörtern; Füll- und Funktionswörter zählen nicht",
                   not bad, str(bad)))
    r.append(check("Schalter ZURUF_ERSTBILD: Standard „aufruf“, „nachricht“ = Stand davor",
                   frueh.erstbild("") == "aufruf" and frueh.erstbild("nachricht") == "nachricht"
                   and frueh.erstbild("quatsch") == "aufruf"))

    def erster(e):
        return json.loads(e.calls[0]) if e.calls and e.calls[0].startswith("[") else []

    e = Neu(mode="yolo")
    e.script = [comp(keys("win"), typ("Paint")), (None, "OK", [])]
    n0 = len(ls.events())
    e.laut()
    e.teil("Öffne Paint")
    ok = wait_for(lambda: "press win" in e.fake("exec"), 4)
    e.stueck("Öffne Paint.", more=False)
    e.ruhe()
    done = fertig(e)
    it = erster(e)
    typen = [i.get("type") or i.get("role") for i in it]
    ruf = next((i for i in it if i.get("type") == "computer_call"), {})
    aus = next((i for i in it if i.get("type") == "computer_call_output"), {})
    r.append(check("erster Modellaufruf: Nutzertext, dann eingefügter screenshot-Aufruf, dann das Bild als dessen Antwort "
                   "(kein input_image); das Modell handelt sofort, ein Aufruf bis zum ersten Befehl",
                   ok and done and typen == ["user", "computer_call", "computer_call_output"]
                   and ruf.get("actions") == [{"type": "screenshot"}] and ruf.get("status") == "completed"
                   and ruf.get("call_id", "").startswith("call_ff_") and aus.get("call_id") == ruf.get("call_id")
                   and aus.get("output", {}).get("type") == "computer_screenshot"
                   and aus["output"].get("detail") == "original"
                   and aus["output"].get("image_url", "").startswith("data:image/jpeg;base64,")
                   and "input_image" not in e.calls[0] and "Öffne Paint" in it[0]["content"][0]["text"]
                   and e.fake("exec")[:1] == ["press win"],
                   f"{typen}, {e.fake('exec')}, {e.calls[0][:200] if e.calls else None}"))
    antw = ev("model.antwort", n0)
    r.append(check("Log model.antwort: Art „befehl“ im ersten Schritt, Bildweg „aufruf“",
                   bool(antw) and antw[0].get("art") == "befehl" and antw[0].get("erstbild") == "aufruf"
                   and antw[0].get("schritt") == 0, str(antw[:1])))
    e.close()

    e = Neu(mode="yolo")
    e.erstbild = "nachricht"
    e.script = [comp(keys("win")), (None, "OK", [])]
    e.sag("Öffne Paint.", more=False)
    e.ruhe()
    fertig(e)
    it = erster(e)
    r.append(check("ZURUF_ERSTBILD=nachricht: wie vorher ein input_image in der Nutzernachricht, kein eingefügter Aufruf",
                   len(it) == 1 and it[0].get("role") == "user" and "input_image" in e.calls[0]
                   and "computer_call" not in e.calls[0], e.calls[0][:200] if e.calls else None))
    e.close()

    # laufende Kette (getippter Folgeauftrag): das Bild geht genauso mit, statt dass das Modell es erst anfordert
    e = Neu(mode="yolo")
    e.script = [comp(click(5, 5)), (None, "OK", [])]

    async def getippt():
        e.prev, e.pending = "r0", None
        await e.on_utterance("Klick oben links")
    e.sync(getippt(), 15)
    it = erster(e)
    r.append(check("laufende Kette: der erste Schritt bringt das Bild ebenfalls als Antwort auf den eingefügten Aufruf mit",
                   [i.get("type") or i.get("role") for i in it] == ["user", "computer_call", "computer_call_output"]
                   and "click 5,5" in e.fake("exec"), f"{e.calls[0][:160] if e.calls else None}, {e.fake('exec')}"))
    e.close()

    # Die API lehnt den eingefügten Aufruf ab: derselbe Schritt noch einmal mit dem Bild in der Nachricht
    e = Neu(mode="yolo")
    e.script = [comp(keys("win")), (None, "OK", [])]
    call = e.call
    abgelehnt = []

    async def streng(items):
        if any(isinstance(i, dict) and str(i.get("call_id", "")).startswith("call_ff_") for i in items):
            abgelehnt.append(1)
            raise desktop.ProviderError("HTTP 200 invalid_request_error:- field=input")
        return await call(items)
    e.call = streng
    n0 = len(ls.events())
    e.sag("Öffne Paint.", more=False)
    e.ruhe()
    done = fertig(e)
    r.append(check("API lehnt den eingefügten Aufruf ab: einmal versucht, dann für die Sitzung zurück auf „nachricht“; "
                   "der Auftrag läuft weiter (kein Abbruch)",
                   done and len(abgelehnt) == 1 and e.erstbild == "nachricht" and "press win" in e.fake("exec")
                   and bool(e.calls) and "input_image" in e.calls[0] and len(ev("model.erstbild_abgelehnt", n0)) == 1
                   and e.kinds("agent")[-1:] == ["OK"],
                   f"{abgelehnt}, {e.erstbild}, {e.fake('exec')}, {e.kinds('agent')}"))
    e.close()

    # anderer Fehler der API: bleibt ein Fehler (kein stilles Umschalten)
    e = Neu(mode="yolo")

    async def kaputt(items):
        raise desktop.ProviderError("HTTP 500 server_error:- field=-")
    e.call = kaputt
    e.sag("Öffne Paint.", more=False)
    e.ruhe()
    fertig(e)
    r.append(check("anderer API-Fehler: kein Umschalten, der Fehler wird gemeldet",
                   e.erstbild == "aufruf" and any("server_error" in str(a) for a in e.kinds("agent")), str(e.kinds("agent"))))
    e.close()

    # Fordert das Modell trotzdem ein screenshot an, antwortet Zuruf weiter sofort mit demselben Bild
    e = Neu(mode="yolo")
    e.script = [comp({"type": "screenshot"}, cid="m1"), comp(click(70, 80)), (None, "OK", [])]
    e.sag("Klick auf Weiter.", more=False)
    e.ruhe()
    fertig(e)
    zwei = json.loads(e.calls[1]) if len(e.calls) > 1 else []
    r.append(check("Modell fordert trotzdem ein screenshot an: sofort mit demselben Bild beantwortet (keine Runde der exe)",
                   bool(zwei) and zwei[0].get("type") == "computer_call_output" and zwei[0].get("call_id") == "m1"
                   and "click 70,80" in e.fake("exec")
                   and len([x for x in e.fake("stdin") if '"turn": 0' in x]) == 1, f"{e.calls[1][:120] if len(e.calls) > 1 else None}"))
    e.close()

    # --- 2. Reife: der erste Aufruf wartet kurz auf einen reifen Teiltext
    e = Neu(mode="yolo")
    e.script = [comp(keys("win"), typ("Paint")), (None, "OK", [])]
    n0 = len(ls.events())
    frueh.REIFE_MAX = 1.5                               # hier lang: der Test steuert, wann das zweite Wort kommt
    try:
        e.laut()
        e.teil("Öffne")
        wait_for(lambda: e.t_line > 0, 3)               # exe läuft, das erste Bild ist da
        time.sleep(.1)
        kein_ruf = len(e.calls) == 0 and e.busy and len(e.spawns) == 1
        e.teil("Öffne Paint")
        ok = wait_for(lambda: len(e.calls) == 1, 2)
    finally:
        frueh.REIFE_MAX = .15
    e.stueck("Öffne Paint.", more=False)
    e.ruhe()
    fertig(e)
    rf = ev("start.reife", n0)
    r.append(check("Start beim ersten Wort (exe läuft), der erste Modellaufruf wartet auf das zweite tragende Wort und "
                   "enthält es dann",
                   kein_ruf and ok and "Öffne Paint" in e.calls[0] and bool(rf) and rf[0].get("reif") is True
                   and 80 <= rf[0].get("gewartet_ms", 0) < 1400,
                   f"{kein_ruf}, {rf[:1]}, {e.calls[0][:140] if e.calls else None}"))
    e.close()

    e = Neu(mode="yolo")
    e.script = [comp({"type": "wait"}), comp(click(70, 80)), (None, "OK", [])]
    n0 = len(ls.events())
    e.laut()
    t = time.monotonic()
    e.teil("Öffne")
    ok1 = wait_for(lambda: len(e.calls) == 1, 2)
    dt = time.monotonic() - t
    wait_for(lambda: len(ev("gate.hold", n0)) + len(ev("model.antwort", n0)) >= 1, 2)
    time.sleep(.15)
    e.teil("Öffne Paint")                               # nur EIN neues Wort: weckt, weil der Text jetzt reif ist
    ok2 = wait_for(lambda: "click 70,80" in e.fake("exec"), 3)
    e.stueck("Öffne Paint.", more=False)
    e.ruhe()
    fertig(e)
    rf = ev("start.reife", n0)
    r.append(check("bleibt der Text unreif, geht der Aufruf nach REIFE_MAX trotzdem (kein Hängen); wartet das Modell, "
                   "weckt schon das eine Wort, das den Text reif macht",
                   ok1 and frueh.REIFE_MAX * .8 <= dt < frueh.REIFE_MAX + .5 and bool(rf) and rf[0].get("reif") is False
                   and ok2 and len(e.calls) >= 2 and "Öffne Paint" in e.calls[1],
                   f"{ok1}, {dt:.2f}, {rf[:1]}, {ok2}, {len(e.calls)}"))
    e.close()

    e = Neu(mode="yolo")
    e.script = [comp(keys("win")), (None, "OK", [])]
    n0 = len(ls.events())
    e.laut()
    e.teil("Kannst du vielleicht mal Outlook")
    wait_for(lambda: len(e.calls) == 1, 2)
    e.stueck("Kannst du vielleicht mal Outlook öffnen.", more=False)
    e.ruhe()
    fertig(e)
    rf = ev("start.reife", n0)
    e2 = Neu(mode="yolo")                               # fertiger Satz (ein Wort): nie warten
    e2.script = [comp(keys("win")), (None, "OK", [])]
    n1 = len(ls.events())
    e2.sag("Rechner.", more=False)
    e2.ruhe()
    wait_for(lambda: len(e2.calls) >= 1, 3)
    e2.idle()
    rf2 = ev("start.reife", n1)
    r.append(check("reifer Teiltext und getippter/fertiger Auftrag: kein Warten vor dem ersten Aufruf",
                   bool(rf) and rf[0].get("gewartet_ms", 99) <= 25 and all(x.get("gewartet_ms", 0) <= frueh.REIFE_MAX * 1000 + 60
                                                                            for x in rf2),
                   f"{rf[:1]}, {rf2[:1]}"))
    e.close()
    e2.close()

    # --- 3. Zurückgehaltener Befehl, danach ein Klick: Die Bildhöhe wurde durch den Halt überschrieben, jeder Klick
    # des Schritts danach fiel als „unvollständig“ weg.
    e = Neu(mode="yolo")
    e.script = [comp(typ("Hallo zusammen, das Treffen ist am Freitag")),
                comp(click(70, 80), typ("Hallo zusammen, das Treffen ist am Freitag")), (None, "OK", [])]
    e.sag("Schreib Hallo zusammen, das Treffen ist am Freitag")
    wait_for(lambda: e.halt is not None, 3)
    e.stueck("Schreib Hallo zusammen, das Treffen ist am Freitag.", more=False)
    e.ruhe()
    done = fertig(e, t=10)
    r.append(check("nach einem zurückgehaltenen Tippen läuft ein Klick im nächsten Schritt (Bildhöhe bleibt eine Zahl)",
                   done and "click 70,80" in e.fake("exec")
                   and e.fake("exec").count("type Hallo zusammen, das Treffen ist am Freitag") == 1
                   and not any("unvollständig" in c for c in e.calls),
                   f"{e.fake('exec')}, {[c[:120] for c in e.calls if 'unvollständig' in c]}"))
    e.close()

    # --- 4. Sofort-Rückmeldung: „Ich höre …“ ab dem ersten Laut, bis der erste Text da ist
    e = Neu(mode="yolo")
    e.script = [comp(keys("win")), (None, "OK", [])]
    e.laut()
    t = time.monotonic()
    an = wait_for(lambda: True in e.kinds("hoert"), 1)
    dt = time.monotonic() - t
    vor_text = an and not e.kinds("dictation") and not e.busy
    e.teil("Öffne Paint")
    wait_for(lambda: e.busy, 2)
    seq = [(k, v) for _, k, v in e.log if k in ("hoert", "busy", "user")]
    e.stueck("Öffne Paint.", more=False)
    e.ruhe()
    fertig(e)
    r.append(check("erster Laut: „Ich höre …“ nach höchstens HOER_AB + 0,1 s, vor jedem Text; mit dem ersten Text wieder "
                   "aus und der Auftrag startet (Reihenfolge an, aus, Auftrag)",
                   vor_text and dt <= frueh.HOER_AB + .1 and seq[:2] == [("hoert", True), ("hoert", False)]
                   and ("busy", True) in seq and e.kinds("hoert").count(True) == 1, f"{dt:.3f}, {seq}"))
    e.close()

    e = Neu(mode="yolo")
    frueh.HOER_AB = .2
    try:
        e.laut()                                        # Klacken: Laut endet vor HOER_AB
        time.sleep(.03)
        e.ruhe()
        time.sleep(.4)
        klack = e.kinds("hoert")
    finally:
        frueh.HOER_AB = .04
    e.laut()                                            # Geräusch ohne Sprache: nach HOER_MAX wieder aus
    an = wait_for(lambda: True in e.kinds("hoert"), 1)
    aus = wait_for(lambda: e.kinds("hoert")[-1:] == [False], frueh.HOER_MAX + 1)
    e.ruhe()
    r.append(check("ein kurzes Klacken zeigt nichts; Geräusch ohne Text: Anzeige endet von selbst (HOER_MAX), kein Auftrag",
                   klack == [] and an and aus and not e.tasks and not e.busy, f"{klack}, {e.kinds('hoert')}"))
    e.close()

    e = Neu(mode="yolo", cmd_ms=300)
    e.script = [comp(click(5, 5), click(6, 6), click(7, 7)), (None, "OK", [])]
    e.sag("Klick dreimal oben links.", more=False)
    e.ruhe()
    wait_for(lambda: bool(e.fake("exec")), 4)
    vorher = len(e.kinds("hoert"))
    e.laut()                                            # der Nutzer spricht während der Arbeit weiter
    time.sleep(.25)
    waehrend = len(e.kinds("hoert")) - vorher
    e.ruhe()
    fertig(e)
    r.append(check("während ein Auftrag läuft, zeigt ein neuer Laut kein „Ich höre …“ (die Insel zeigt die Arbeit)",
                   waehrend == 0, str(e.kinds("hoert"))))
    e.close()

    # Cursor-Vorschau zum erkannten Fenster beim Auftragsstart (nur Overlay, keine Eingabe)
    class Ort:
        app, art, sichtbar, hwnd, pid, sicher, monitor, grund, wort = "Paint", "fenster", True, 4711, 12, .9, 1, "ziel", "Paint"
    real = desktop.reaktion.fensterpunkt
    desktop.reaktion.fensterpunkt = lambda ort, gui, pid: (300, 400) if ort is not None and ort.hwnd == 4711 else None
    try:
        e = Neu(mode="yolo")
        e.delay = .3
        e.script = [comp(click(70, 80)), (None, "OK", [])]
        e.laut()
        e.at(lambda: setattr(e, "ort", Ort()))
        e.teil("Öffne Paint")
        wait_for(lambda: bool(e.kinds("pointer")), 2)
        zeiger = [(t, v) for t, k, v in e.log if k == "pointer"]
        erste_eingabe = wait_for(lambda: bool(e.fake("exec")), 4) and e.at_of("exec", "click 70,80")
        e.stueck("Öffne Paint.", more=False)
        e.ruhe()
        fertig(e)
        r.append(check("Auftragsstart mit erkanntem, sichtbarem Fenster: der gezeichnete Cursor gleitet sofort dorthin "
                       "(Vorschau, vor dem ersten Befehl, keine Eingabe dafür)",
                       bool(zeiger) and zeiger[0][1].get("vorschau") is True and (zeiger[0][1].get("x"), zeiger[0][1].get("y")) == (300, 400)
                       and zeiger[0][1].get("kind") == "move" and bool(erste_eingabe) and zeiger[0][0] < erste_eingabe
                       and e.fake("exec") == ["click 70,80"], f"{zeiger[:1]}, {e.fake('exec')}"))
        e.close()
        e = Neu(mode="yolo")
        e.cursor = False
        e.script = [(None, "OK", [])]
        e.laut()
        e.at(lambda: setattr(e, "ort", Ort()))
        e.teil("Öffne Paint")
        e.stueck("Öffne Paint.", more=False)
        e.ruhe()
        fertig(e)
        r.append(check("Cursor in den Einstellungen aus: keine Vorschau-Bewegung", e.kinds("pointer") == [], str(e.kinds("pointer"))))
        e.close()
    finally:
        desktop.reaktion.fensterpunkt = real

    # --- 5. Zuruf selbst ist vorne (Klick auf die Insel schaltet das Mikrofon ein)
    ich = os.getpid()
    INSEL, WORD, EDGE, OVERLAY = 100, 200, 300, 400
    wins = {INSEL: {"pid": ich, "titel": "Zuruf"}, WORD: {"pid": 71, "titel": "Brief - Word"},
            EDGE: {"pid": 72, "titel": "Edge"}, OVERLAY: {"pid": 4242, "titel": ""}}
    n0 = len(ls.events())
    e, g, fg, ms, done = vorne_lauf(wins, [INSEL, EDGE, WORD], INSEL, WORD)
    fz = ev("fokus.zurueck", n0)
    r.append(check("Insel vorne: Auftrag startet sofort (exe < 400 ms nach dem Teiltext), genau einer, nichts verworfen; "
                   "vor dem exe-Start ist das letzte fremde Arbeitsfenster vorne",
                   done and fg == WORD and g.sets == [WORD] and ms is not None and ms < 400 and len(e.spawns) == 1
                   and len(e.tasks) == 1 and e.fake("exec")[:2] == ["press win", "type Paint"]
                   and e.kinds("agent")[-1:] == ["OK"] and not ev("task.abbruch", n0)
                   and bool(fz) and fz[0].get("weg") == "letztes" and fz[0].get("ok") is True,
                   f"fg {fg}, sets {g.sets}, {ms} ms, spawns {len(e.spawns)}, {e.fake('exec')}, {e.kinds('agent')}, {fz[:1]}"))
    e.close()

    e, g, fg, ms, done = vorne_lauf(wins, [OVERLAY, INSEL, EDGE, WORD], OVERLAY, WORD, ui_pids=[4242])
    r.append(check("Overlay (eigener Prozess) vorne zählt wie die Insel: zurück ins letzte Arbeitsfenster",
                   done and fg == WORD and g.sets == [WORD] and len(e.tasks) == 1, f"fg {fg}, sets {g.sets}"))
    e.close()

    zu = {**wins, WORD: {"pid": 71, "titel": "Brief - Word", "zu": True}}
    n0 = len(ls.events())
    e, g, fg, ms, done = vorne_lauf(zu, [INSEL, EDGE], INSEL, WORD)
    fz = ev("fokus.zurueck", n0)
    r.append(check("letztes Arbeitsfenster inzwischen geschlossen: das nächste fremde Fenster (Reihenfolge von Windows), "
                   "nie Zuruf selbst",
                   done and fg == EDGE and g.sets == [EDGE] and len(e.tasks) == 1 and bool(fz) and fz[0].get("weg") == "naechstes",
                   f"fg {fg}, sets {g.sets}, {fz[:1]}"))
    e.close()

    mini = {**wins, WORD: {"pid": 71, "titel": "Brief - Word", "mini": True}}
    e, g, fg, ms, done = vorne_lauf(mini, [INSEL, WORD, EDGE], INSEL, WORD)
    r.append(check("letztes Arbeitsfenster minimiert: das nächste sichtbare fremde Fenster", done and fg == EDGE and g.sets == [EDGE],
                   f"fg {fg}, sets {g.sets}"))
    e.close()

    nur = {INSEL: wins[INSEL]}
    n0 = len(ls.events())
    e, g, fg, ms, done = vorne_lauf(nur, [INSEL], INSEL, 0)
    fz = ev("fokus.zurueck", n0)
    r.append(check("kein fremdes Fenster offen: Fokus auf den Desktop, der Auftrag startet trotzdem (nicht blockiert)",
                   done and len(g.sets) == 1 and g.sets[0] not in (0, INSEL) and fg == g.sets[0] and len(e.tasks) == 1
                   and "press win" in e.fake("exec") and bool(fz) and fz[0].get("weg") == "desktop",
                   f"fg {fg}, sets {g.sets}, {fz[:1]}"))
    e.close()

    n0 = len(ls.events())
    e, g, fg, ms, done = vorne_lauf(wins, [INSEL, EDGE, WORD], INSEL, WORD, fail=True)
    fz = ev("fokus.zurueck", n0)
    r.append(check("Windows verweigert den Wechsel: kein Hängen (höchstens ~150 ms), kein Abbruch, kein zweiter Start; "
                   "im Log steht ok=false",
                   done and ms is not None and ms < 600 and len(e.spawns) == 1 and len(e.tasks) == 1
                   and bool(fz) and fz[0].get("ok") is False and e.kinds("agent")[-1:] == ["OK"],
                   f"{ms} ms, {fz[:1]}, {e.kinds('agent')}"))
    e.close()

    e, g, fg, ms, done = vorne_lauf(zu, [EDGE, INSEL], EDGE, WORD)
    r.append(check("fremdes Fenster vorne (letztes gemerktes ist weg): Fokus bleibt, kein SetForegroundWindow",
                   done and fg == EDGE and g.sets == [] and len(e.tasks) == 1, f"fg {fg}, sets {g.sets}"))
    e.close()

    # Mikrofon per Klick auf die Insel, dann zwei Aufträge hintereinander: beide starten, je einer
    g = FakeGui(wins, [INSEL, WORD, EDGE], INSEL)
    real = desktop.gui, desktop.target_pid
    desktop.gui, desktop.target_pid = g, lambda h: wins.get(h, {}).get("pid", 0)
    try:
        e = Neu(mode="yolo")
        e.ui_pids, e.foreground = [ich], WORD
        e.script = [comp(keys("win")), (None, "OK", []), comp(click(9, 9)), (None, "OK", [])]
        e.sag("Öffne Paint.", more=False, teil=True)
        e.ruhe()
        wait_for(lambda: len(e.tasks) == 1, 3)
        e.idle()
        time.sleep(frueh.RUHE_TIPPEN + frueh.RUHE_SENDEN + .3)
        g.fg = INSEL                                    # der Nutzer klickt wieder auf die Insel
        e.sag("Klick oben links.", more=False, teil=True)
        e.ruhe()
        wait_for(lambda: len(e.tasks) == 2, 3)
        e.idle()
        r.append(check("zweimal hintereinander mit der Insel vorne: zwei Aufträge, je ein exe-Start, beide im Arbeitsfenster",
                       len(e.tasks) == 2 and len(e.spawns) == 2 and g.sets == [WORD, WORD]
                       and e.fake("exec") == ["press win", "click 9,9"], f"{len(e.tasks)}, {g.sets}, {e.fake('exec')}"))
        e.close()
    finally:
        desktop.gui, desktop.target_pid = real
    return r


# ---------- Nachprüfung Astra (Nr. 1–11, Startregel) und Schritt-1-Prüfer (S1–S5) ----------
class Ziel(Fokus):
    """Fake-Inspector mit wählbarem Element am Punkt und im Fokus (für Senden-Knopf, unlesbare Ziele)."""
    def __init__(self, punkt=None, fokus=None, name="Dokument", control="Edit"):
        super().__init__(name, control)
        self.punkt, self.fokus = punkt, fokus

    def at_point(self, x, y, limit=None):
        return dict(self.punkt) if self.punkt is not None else super().at_point(x, y, limit)

    def focused(self, limit=None):
        return dict(self.fokus) if self.fokus is not None else super().focused(limit)


class TauschWS(ls.FakeWS):
    """Wie die echte API: meldet jedes commit mit item_id (input_audio_buffer.committed). Der fertige Text von
    Stück 1 kommt aber erst NACH dem von Stück 2."""
    def __init__(self):
        super().__init__()
        self.held = None

    async def send_json(self, data):
        if data.get("type") == "input_audio_buffer.append":
            self.appends += 1
        elif data.get("type") == "input_audio_buffer.commit":
            self.commits += 1
            n = self.commits
            await self.inbox.put(ls.FakeMsg(json.dumps({"type": "input_audio_buffer.committed", "item_id": f"it{n}"})))
            msg = ls.FakeMsg(json.dumps({"type": "conversation.item.input_audio_transcription.completed",
                                         "item_id": f"it{n}", "transcript": f"Teil {n}"}))
            if n == 1:
                self.held = msg
            else:
                await self.inbox.put(msg)
                if self.held is not None:
                    await self.inbox.put(self.held)
                    self.held = None


def part_astra():
    r = []
    CHAT = "Nachricht schreiben"

    # --- Nr. 1: Erkennungsfehler öffnet die Sperre nicht (feste Lücke LUECKE, keine Dauersperre)
    alt_luecke = getattr(frueh, "LUECKE", None)
    frueh.LUECKE = 1.2
    try:
        e = Neu(mode="yolo")
        e.inspector = Fokus(CHAT)
        e.script = [comp(click(), keys("enter")), comp(keys("enter")), (None, "OK", [])]
        e.sag("Schreib Max ich komme später und schick es ab")
        ok = wait_for(lambda: "press enter" in e.fake("held"), 4)
        t = time.monotonic()
        e.at(e.speech_lost)
        time.sleep(SENDEN + .3)
        zu = "press enter" not in e.fake("exec") and e.busy
        done = e.idle(8)
        t_enter = e.at_of("exec", "press enter") or 0
        r.append(check("Nr. 1: Erkennungsfehler (speech_lost) gibt ein gehaltenes Enter nicht frei; es bleibt LUECKE lang gesperrt",
                       ok and zu, f"held={e.fake('held')}, exec={e.fake('exec')}, busy={e.busy}"))
        r.append(check("Nr. 1: keine Dauersperre – ohne Wiederholung läuft Enter nach LUECKE + Ruhe genau einmal",
                       done and e.fake("exec").count("press enter") == 1 and t_enter - t >= frueh.LUECKE,
                       f"{t_enter - t:.2f} s, {e.fake('exec')}"))
        e.close()
        e = Neu(mode="yolo")
        e.inspector = Fokus(CHAT)
        e.script = [comp(click(), keys("enter")), comp(keys("enter")), (None, "OK", [])]
        e.sag("Schreib Max ich komme später und schick es ab")
        wait_for(lambda: "press enter" in e.fake("held"), 4)
        e.at(e.speech_lost)
        time.sleep(.3)
        e.laut()
        e.teil("ach nein nicht senden")
        e.stueck("Ach nein, nicht senden.", False)
        e.ruhe()
        done = e.idle(8)
        r.append(check("Nr. 1: der wiederholte Satz („nicht senden“) stoppt; Enter wurde nie ausgeführt",
                       done and "press enter" not in e.fake("exec") and e.kinds("agent")[-1:] == ["Zurückgenommen."],
                       f"{e.fake('exec')}, {e.kinds('agent')}"))
        e.close()
    finally:
        if alt_luecke is None:
            del frueh.LUECKE
        else:
            frueh.LUECKE = alt_luecke

    # --- Nr. 2: Kartenpflicht vor der Einzeltasten-Ausnahme
    s = frueh.sperr_art
    r.append(check("Nr. 2 (Regel): kartenpflichtige Einzeltaste (Leertaste auf „Senden“) wartet in Stufe 0 und 1; ohne Karte frei",
                   (s("press", "press space", "space", 0, "x", [], False, True) or [0])[0] == "karte"
                   and (s("press", "press space", "space", 1, "x", [], False, True) or [0])[0] == "karte"
                   and s("press", "press space", "space", 0, "x", [], False, False) is None
                   and s("press", "press space", "space", 2, "x", [], False, True) is None, ""))
    since = len(ls.events())
    e = Neu(mode="yolo")
    e.inspector = Ziel(fokus={"name": "Senden", "control": "Button", "target": True, "window": "Test"})
    e.script = [comp(keys("space")), (None, "OK", [])]
    e.sag("Schick die Mail an Max und dann")
    ok = wait_for(lambda: e.fake("held") or e.fake("exec"), 4)
    h = ev("gate.hold", since)
    r.append(check("Nr. 2: Leertaste auf dem fokussierten „Senden“-Knopf während der Rede zurückgehalten (YOLO, Art karte)",
                   ok and e.fake("held") == ["press space"] and "press space" not in e.fake("exec")
                   and bool(h) and h[0].get("art") == "karte", f"held={e.fake('held')}, exec={e.fake('exec')}, {h[:1]}"))
    e.ruhe(); e.idle(); e.close()

    # --- Nr. 3: unlesbarer/namenloser Klick wartet erst, wenn in diesem Auftrag schon Text getippt wurde
    def klick(mode, punkt, spur):
        e = Neu(mode=mode)
        e.inspector = Ziel(punkt=punkt)
        e.delay = .3
        e.script = [comp(click()), (None, "OK", [])]
        e.sag("Klick auf den Knopf da unten und dann")
        wait_for(lambda: len(e.calls) == 1, 3)
        e.at(lambda: e.spur.extend(spur))
        wait_for(lambda: e.fake("held") or e.fake("exec"), 4)
        out = list(e.fake("exec")), list(e.fake("held"))
        e.ruhe(); e.idle(); e.close()
        return out
    zeit = {"error": "timeout"}
    namenlos = {"name": "", "control": "Button", "target": True, "window": "Test"}
    a = klick("yolo", zeit, ["click 5,5", "type Hallo Max"])
    b = klick("sicher", namenlos, ["click 5,5", "type Hallo Max"])
    r.append(check("Nr. 3: nach getipptem Text wird ein Klick auf ein unlesbares (YOLO) oder namenloses Ziel (sicher) "
                   "während der Rede gehalten", a == ([], ["click 10,20"]) and b == ([], ["click 10,20"]), f"{a}, {b}"))
    a = klick("yolo", zeit, [])
    b = klick("sicher", namenlos, ["click 5,5"])
    c = klick("yolo", zeit, ["press win", "type outlook", "press enter"])
    r.append(check("Nr. 3: Navigationsklicks davor bleiben frei (auch nach der Start-Abfolge Win → Begriff → Enter)",
                   a == (["click 10,20"], []) and b == (["click 10,20"], []) and c == (["click 10,20"], []), f"{a}, {b}, {c}"))

    # --- Nr. 4: Enter wartet schon in der Prüffrage, dann kommt noch Text -> neu planen statt freigeben
    kurz = frueh.WARTEN_KURZ
    frueh.WARTEN_KURZ = 2.0
    try:
        e = Neu(mode="yolo")
        e.inspector = Fokus(CHAT)
        e.script = [comp(click(), typ("Komme später")), comp(typ("Komme später"), keys("enter")), comp(keys("enter")),
                    (None, "OK", [])]
        zeiten = []
        call = e.call

        async def gestempelt(items):
            zeiten.append(time.monotonic())
            return await call(items)
        e.call = gestempelt
        e.sag("Schreib Max im Chat: Komme später.", more=False)
        e.ruhe()
        ok = wait_for(lambda: "type Komme später" in e.fake("exec"), 5)
        time.sleep(.05)
        e.stueck("Und zwar an Lisa statt an Max.", more=False)
        done = e.idle(8)
        t_enter = e.at_of("exec", "press enter")
        lisa = [t for t, c in zip(zeiten, e.calls) if "zwar an Lisa" in c]
        r.append(check("Nr. 4: Text kommt, während Enter auf die Freigabe wartet: Enter gehalten, das Modell plant mit dem "
                       "neuen Text neu, Enter genau einmal und erst danach",
                       ok and done and "press enter" in e.fake("held") and e.fake("exec").count("press enter") == 1
                       and bool(lisa) and t_enter is not None and lisa[0] < t_enter,
                       f"held={e.fake('held')}, exec={e.fake('exec')}, lisa={len(lisa)}"))
        e.close()
    finally:
        frueh.WARTEN_KURZ = kurz

    # --- Nr. 5: offene Karte, der Nutzer spricht wieder -> das Ja gilt nicht mehr (neu planen, neue Karte)
    e = Neu(mode="sicher")
    e.inspector = Ziel(punkt={"name": "Senden", "control": "Button", "window": "Test", "target": True})
    e.script = [comp(click()), comp(click()), (None, "OK", [])]
    asyncio.run_coroutine_threadsafe(e.on_utterance("Schick die Mail an Max ab"), e.loop)
    ok = wait_for(lambda: e.card is not None, 5)
    erste = e.card[0] if ok else None
    e.laut()
    e.teil("an Lisa statt")
    time.sleep(.15)
    e.resolve(erste, True)
    wait_for(lambda: e.fake("held") or e.fake("exec"), 3)
    ex, he = list(e.fake("exec")), list(e.fake("held"))
    e.stueck("an Lisa statt an Max", more=False)
    e.ruhe()
    neu_karte = wait_for(lambda: e.card is not None and e.card[0] != erste, 6)
    if e.card:
        e.resolve(e.card[0], False)
    e.idle()
    r.append(check("Nr. 5: Karte offen, der Nutzer spricht wieder, dann Ja per Hotkey: der Klick läuft nicht (retry); "
                   "nach dem Sprechende plant das Modell mit dem neuen Text neu und es kommt eine neue Karte",
                   ok and ex == [] and he == ["click 10,20"] and neu_karte and e.fake("exec") == []
                   and any("an Lisa statt an Max" in c for c in e.calls[1:]),
                   f"exec={ex}, held={he}, neue Karte={neu_karte}, {e.fake('exec')}"))
    e.close()
    # Gegenprobe: nur Geräusch ohne Text (Musik) entwertet die Karte nicht
    e = Neu(mode="sicher")
    e.inspector = Ziel(punkt={"name": "Senden", "control": "Button", "window": "Test", "target": True})
    e.script = [comp(click()), (None, "OK", [])]
    asyncio.run_coroutine_threadsafe(e.on_utterance("Schick die Mail an Max ab"), e.loop)
    ok = wait_for(lambda: e.card is not None, 5)
    e.laut()
    time.sleep(frueh.ERSTTEXT + .15)                 # laut, aber kein Text: kein Sprechen
    if ok:
        e.resolve(e.card[0], True)
    done = e.idle()
    r.append(check("Nr. 5: Geräusch ohne Text (Musik) während der Karte: das Ja gilt, der Klick läuft",
                   ok and done and e.fake("exec") == ["click 10,20"], f"{e.fake('exec')}, {e.fake('held')}"))
    e.close()

    # --- Nr. 6: An/Cc/Betreff sind keine Suchfelder
    sf = getattr(guard, "search_field", lambda *a: None)
    r.append(check("Nr. 6 (Regel): search_field – Suchen/Adressleiste ja; An, Cc, Betreff nein",
                   sf("Suchen") is True and sf("Adress- und Suchleiste") is True and sf("Betreff") is False
                   and sf("An") is False and sf("Cc:") is False and sf("Subject") is False and sf("Dokument") is False, ""))
    bad = []
    for feld in ("Betreff", "An", "Cc:"):
        e = Neu(mode="sicher")
        e.inspector = Fokus(feld)
        e.script = [comp(keys("backspace"), typ("Urlaub")), (None, "OK", [])]
        e.sag("Schreib als Betreff Urlaub und")
        wait_for(lambda: e.fake("held") or e.fake("exec"), 4)
        if e.fake("exec") or not e.fake("held"):
            bad.append((feld, e.fake("exec"), e.fake("held")))
        e.ruhe(); e.idle(); e.close()
    r.append(check("Nr. 6: Fokus in „Betreff“/„An“/„Cc“: Rücktaste und Tippen während der Rede gehalten", not bad, str(bad)))

    # --- Nr. 7: getippter Auftrag, der Nutzer spricht während des Stapels -> Tippen wartet
    text = "Hallo Max ich komme später"
    e = Neu(cmd_ms=600)
    e.script = [comp(click(), typ(text)), comp(typ(text)), (None, "OK", [])]
    f = asyncio.run_coroutine_threadsafe(e.on_utterance("Schreib Max: ich komme später"), e.loop)
    wait_for(lambda: len(e.calls) == 1, 5)
    time.sleep(.1)
    e.laut()
    worte = "ach und sag ihm noch dass ich den Schlüssel mitbringe und den Kuchen auch".split()
    for i in range(2, len(worte) + 1):
        e.teil(" ".join(worte[:i]))
        if e.fake("held") or text in " ".join(e.fake("exec")):
            break
        time.sleep(.1)
    wait_for(lambda: e.fake("held") or "type " + text in e.fake("exec"), 3)
    he, ex = list(e.fake("held")), list(e.fake("exec"))
    e.ruhe()
    try:
        f.result(8)
    except Exception:
        pass
    r.append(check("Nr. 7: getippter Auftrag, der Nutzer spricht während des Stapels: die exe fragt vor dem Tippen "
                   "(--guard-type) und das Tippen wartet", "--guard-type" in e.spawns[0] and he == ["type " + text]
                   and ex == ["click 10,20"], f"held={he}, exec={ex}"))
    r.append(check("Nr. 7: nach dem Sprechende genau einmal getippt", e.fake("exec").count("type " + text) == 1, str(e.fake("exec"))))
    e.close()

    # --- Nr. 8 / S1: Korrektur im selben Stück, schon im Teiltext
    k = getattr(frueh, "korrekturen", lambda s: -1)
    r.append(check("Nr. 8 (Regel): Korrektur am Stückanfang oder nach einem Satzzeichen zählt; mitten im Satz und im Diktat nicht",
                   k(["Öffne Outlook. Ach nein, Teams"]) == 1 and k(["Öffne Outlook, ach nein"]) == 1
                   and k(["Öffne Outlook", "ach nein, Teams"]) == 1 and k(["Öffne Outlook und sag ihm nein danke"]) == 0
                   and k(["Schreib Max: Hallo. Nein, ich komme nicht"]) == 0 and k(["Öffne Outlook und dann Teams"]) == 0, ""))
    since = len(ls.events())
    e = Neu(cmd_ms=250)
    e.script = [comp(keys("win"), typ("outlook"), keys("enter")), comp(keys("win"), typ("teams"), keys("enter")), (None, "OK", [])]
    e.laut()
    e.teil("Öffne Outlook")
    ok = wait_for(lambda: "press win" in e.fake("exec"), 4)
    e.teil("Öffne Outlook. Ach nein, Teams")
    e.stueck("Öffne Outlook. Ach nein, Teams.", more=False)
    e.ruhe()
    done = e.idle()
    ex = e.fake("exec")
    r.append(check("Nr. 8: „Öffne Outlook. Ach nein, Teams.“ in EINEM Stück: der Stapel wird beim Teiltext unterbrochen, "
                   "Outlook wird nicht gestartet, Ergebnis ist Teams",
                   ok and done and "type outlook" not in ex and ex[-2:] == ["type teams", "press enter"]
                   and ex.count("press enter") == 1 and "type outlook" in e.fake("interrupted") + e.fake("held")
                   and bool(ev("steer.interrupt", since)), f"{ex}, {e.fake('interrupted')}, {e.fake('held')}"))
    e.close()
    for name, teil in (("mit Komma", "Öffne Outlook, ach nein"), ("ohne Satzzeichen", "Öffne Outlook ach nein")):
        e = Neu(cmd_ms=250)
        # Modell: Outlook starten; nach der Korrektur erst warten (das neue Ziel ist noch nicht gesagt), dann Teams
        e.script = [comp(keys("win"), typ("outlook"), keys("enter")), comp({"type": "wait"}),
                    comp(keys("win"), typ("teams"), keys("enter")), (None, "OK", [])]
        e.laut()
        e.teil("Öffne Outlook")
        ok = wait_for(lambda: "press win" in e.fake("exec"), 4)
        e.teil(teil)
        time.sleep(frueh.START_WARTEN + .5)          # Pause mitten in der Korrektur (echt: > 0,8 s und > 2 s)
        pause = list(e.fake("exec"))
        e.teil(teil + " Teams")
        e.stueck(teil + ", Teams.", more=False)
        e.ruhe()
        done = e.idle()
        ex = e.fake("exec")
        r.append(check(f"S1: Teiltext „{teil}“, dann Pause: Enter für Outlook läuft nicht ({name}); am Ende startet nur Teams",
                       ok and done and "press enter" not in pause and ex.count("press enter") == 1
                       and ex[-2:] == ["type teams", "press enter"], f"Pause: {pause}, Ende: {ex}"))
        e.close()
    e = Neu(cmd_ms=250)
    e.script = [comp(click(), click(30, 40), click(50, 60)), (None, "OK", [])]
    e.laut()
    e.teil("Schreib Max: Hallo")
    wait_for(lambda: "click 10,20" in e.fake("exec"), 4)
    e.teil("Schreib Max: Hallo. Nein, ich komme nicht")
    e.stueck("Schreib Max: Hallo. Nein, ich komme nicht.", more=False)
    e.ruhe()
    e.idle()
    r.append(check("Nr. 8 Gegenprobe: „Nein“ im Diktat („Schreib Max: … Nein, ich komme nicht“) unterbricht nicht",
                   e.fake("interrupted") == [] and e.fake("exec")[:3] == ["click 10,20", "click 30,40", "click 50,60"],
                   f"{e.fake('exec')}, {e.fake('interrupted')}"))
    e.close()
    e = Neu(cmd_ms=150)
    e.script = [comp(click(), click(30, 40), click(50, 60)), (None, "OK", [])]
    e.laut()
    e.teil("Stopp die Musik")
    wait_for(lambda: "click 10,20" in e.fake("exec"), 4)
    e.teil("Stopp die Musik im Browser")
    e.stueck("Stopp die Musik im Browser.", more=False)
    e.ruhe()
    e.idle()
    r.append(check("Nr. 8 Gegenprobe: ein Auftrag, der mit „Stopp …“ beginnt, unterbricht sich nicht selbst",
                   e.fake("interrupted") == [] and len(e.tasks) == 1 and "click 50,60" in e.fake("exec"),
                   f"{e.fake('exec')}, {e.fake('interrupted')}"))
    e.close()

    # --- Nr. 9: „Stopp“ zwischen start() und dem Anlaufen des Auftrags
    e = Neu()
    e.script = [comp(click()), comp(click(30, 40)), (None, "OK", [])]

    def go():
        e.first_voice = time.monotonic()
        e.voice = e.talking = True
        e.speech_start(0)
        e.on_partial("Öffne Outlook")               # früher Start: on_utterance ist nur eingeplant
        e.on_speech("Stopp", False)                  # im selben Loop-Durchlauf (gepufferte Nachrichten)
    e.at(go)
    time.sleep(.6)
    e.ruhe()
    e.idle()
    r.append(check("Nr. 9: „Stopp“ direkt nach dem frühen Start (selber Durchlauf): kein Auftrag, keine exe, keine Eingabe",
                   e.tasks == [] and e.spawns == [] and e.fake("exec") == [] and "Zurückgenommen" in e.kinds("toast"),
                   f"{[t for _, t in e.tasks]}, {e.fake('exec')}, {e.kinds('toast')}"))
    time.sleep(frueh.RUHE_TIPPEN + frueh.RUHE_SENDEN + .3)
    e.script = [comp(click()), (None, "OK", [])]
    e.sag("Öffne den Rechner.", more=False)
    e.ruhe()
    wieder = wait_for(lambda: len(e.tasks) == 1, 3)
    e.idle()
    r.append(check("Nr. 9: danach startet ein neuer Auftrag normal", wieder and "click 10,20" in e.fake("exec"),
                   f"{[t for _, t in e.tasks]}, {e.fake('exec')}"))
    e.close()
    e = Neu()
    e.script = [comp(click()), (None, "OK", [])]

    def go2():
        e.first_voice = time.monotonic()
        e.voice = e.talking = True
        e.speech_start(0)
        e.on_partial("Öffne Outlook")
        e.stop()                                     # Stopp aus der Oberfläche, bevor der Auftrag anläuft
    e.at(go2)
    time.sleep(.6)
    e.ruhe()
    e.idle()
    r.append(check("Nr. 9: Stopp aus der Oberfläche direkt nach dem Start: ebenfalls keine Eingabe",
                   e.tasks == [] and e.fake("exec") == [], f"{[t for _, t in e.tasks]}, {e.fake('exec')}"))
    e.close()

    # --- Nr. 10a: fertige Texte kommen vertauscht an -> Reihenfolge und Schnittgrund bleiben richtig
    loud = struct.pack("<960h", *([8000, -8000] * 480))
    quiet = bytes(1920)
    listen.reserve, listen.settle = (lambda *a, **k: 1), (lambda *a, **k: None)
    blocks = [quiet] * 20
    for _ in range(3):
        blocks += [loud] * 34 + [quiet] * 6
    blocks += [loud] * 20 + [quiet] * 60

    class Ohr2(ls.Ear):
        voice = False
        first_voice = None
        sprache = "neu"

        def __init__(self):
            super().__init__()
            self.logs = []

        def on_speech(self, text, more=False):
            self.speech.append((text, more))

        def speech_start(self, offen=0):
            pass

        def speech_end(self, at):
            self.listening = False

        def speech_log(self, phase, **d):
            self.logs.append((phase, d))

    async def hoeren():
        ear, ws, q = Ohr2(), TauschWS(), asyncio.Queue()
        for b in blocks:
            q.put_nowait(b)
        try:
            await asyncio.wait_for(listen.session(ear, ls.FakeHttp(ws), q), 20)
        except Exception as exc:
            ear.logs.append(("ausnahme", {"reason": type(exc).__name__}))
        return ear
    ear = asyncio.run(hoeren())
    commits = [d.get("reason") for p, d in ear.logs if p == "commit"]
    finals = [d.get("reason") for p, d in ear.logs if p == "final"]
    r.append(check("Nr. 10a: Text von Stück 2 kommt vor Stück 1: die Engine bekommt sie in Sprechreihenfolge, jedes mit "
                   "seinem eigenen Schnittgrund (more nur beim ersten)",
                   ear.speech == [("Teil 1", True), ("Teil 2", False)] and commits == ["takt", "pause"]
                   and finals == ["pause", "takt"],
                   f"{ear.speech}, commits={commits}, finals={finals}"))

    # --- Nr. 10b: Esc Esc, neuer Sprechbeginn, der Text der verworfenen Äußerung kommt erst danach
    e = Neu(exe=False)
    e.laut()
    e.teil("Schreib Max")
    wait_for(lambda: len(e.tasks) >= 1, 2)
    e.idle(3)
    e.at(e.rede_verwerfen, "Esc Esc")

    def wieder_laut():
        e.first_voice = time.monotonic()
        e.voice = e.talking = True
        e.speech_start(1)                            # 1 Stück der alten Äußerung steht noch aus
    e.at(wieder_laut)
    e.teil("Schreib Max, dass ich später")           # Teiltext enthält noch das alte Stück
    e.stueck("Schreib Max, dass ich später komme", False)
    time.sleep(.4)
    eins = [t for _, t in e.tasks]
    e.teil("Öffne Teams")
    zwei = wait_for(lambda: len(e.tasks) == 2, 3)
    e.idle()
    e.stueck("Öffne Teams.", False)
    time.sleep(.2)
    zwei = zwei and len(e.tasks) == 2
    e.ruhe(); e.idle(); e.close()
    r.append(check("Nr. 10b: der verspätete Text der mit Esc Esc verworfenen Äußerung startet keinen Auftrag; das "
                   "nächste Stück der neuen Äußerung startet normal",
                   eins == ["Schreib Max"] and zwei and e.tasks[-1][1].startswith("Öffne Teams"),
                   f"{eins}, {[t for _, t in e.tasks]}"))

    # --- Nr. 11a: der Nutzer spricht nach einer Pause wieder, das Modell meldet „fertig“ vor dem ersten neuen Teiltext
    erst = frueh.ERSTTEXT
    frueh.ERSTTEXT = 1.5
    try:
        since = len(ls.events())
        e = Neu()
        e.delay = .6
        e.script = [comp(click()), (None, "OK", []), comp(click(30, 40)), (None, "OK", [])]
        e.sag("Öffne Outlook.", more=False)
        e.ruhe()
        wait_for(lambda: len(e.calls) == 2 and e.rede is not None and e.rede.fertig, 5)
        e.laut()                                     # spricht wieder; „fertig“ des Modells kommt ~0,6 s später
        time.sleep(.9)
        e.teil("und schreib Max eine Mail")
        e.stueck("und schreib Max eine Mail.", more=False)
        e.ruhe()
        done = e.idle(8)
        r.append(check("Nr. 11a: Sprechbeginn nach einer Pause hält das „fertig“ des Modells auf: EIN Auftrag, der neue "
                       "Text kommt beim Modell an",
                       done and len(e.tasks) == 1 and any("schreib Max eine Mail" in c for c in e.calls[2:])
                       and bool(ev("task.finish_held", since)) and "click 30,40" in e.fake("exec"),
                       f"{[t for _, t in e.tasks]}, {len(e.calls)} Aufrufe, {e.fake('exec')}"))
        e.close()
    finally:
        frueh.ERSTTEXT = erst

    # --- Nr. 11b: geänderte Endfassung nach „Nutzer ist fertig“ kommt beim Modell an (keine Aufruf-Schleife)
    e = Neu()
    e.delay = .25
    e.script = [comp(click()), comp(click(30, 40)), comp(click(50, 60)), comp(click(70, 80))]
    e.laut()
    e.teil("Schreib Max Hallo")
    e.ruhe()
    wait_for(lambda: e.rede is not None and e.rede.gemeldet, 5)
    e.stueck("Schreib Mark Hallo", False)
    done = e.idle(6)
    n = len(e.calls)
    r.append(check("Nr. 11b: Endfassung „Mark“ statt „Max“ nach „Nutzer ist fertig“: geht als ganzer Auftrag ans Modell, "
                   "der Auftrag endet (keine Schleife bezahlter Aufrufe)",
                   done and any("Ganzer Auftrag: Schreib Mark Hallo" in c for c in e.calls) and n <= 7,
                   f"fertig={done}, {n} Aufrufe"))
    if not done:
        e.stop()
        e.idle(3)
    e.close()

    # --- Startregel: „Untertitel einschalten“ ist ein Auftrag; nur die bekannten Abspann-Formen sind Fehlerkennung
    sb, ph = frueh.startbar, frueh.phantom
    r.append(check("Startregel (Regel): „Untertitel einschalten“ startbar; Abspann-Formen („Untertitel im Auftrag des ZDF“, "
                   "„Untertitel der Amara.org-Community“, „Untertitel.“) bleiben Fehlerkennung",
                   sb("Untertitel einschalten") and sb("Untertitel auf Deutsch stellen") and ph("Untertitel im Auftrag des ZDF")
                   and ph("Untertitel der Amara.org-Community") and ph("Untertitel.") and ph("Untertitelung des ZDF, 2020")
                   and ph("Vielen Dank."), ""))
    e = Neu(exe=False)
    e.laut()
    e.stueck("Untertitel einschalten", False)
    ok = wait_for(lambda: len(e.tasks) == 1, 1.5)
    e.ruhe(); e.idle(); e.close()
    r.append(check("Startregel: „Untertitel einschalten“ startet genau einen Auftrag", ok and len(e.tasks) == 1, str(e.tasks)))

    # --- S2: arbeitsfenster() nimmt nur, was Alt+Tab zeigt (nicht ausgeblendet/cloaked, kein Werkzeugfenster, nicht leer)
    ich = os.getpid()
    INSEL, WORD, EDGE, SETZ, TOOL, LEER, NOACT = 100, 200, 300, 500, 600, 700, 800
    wins = {INSEL: {"pid": ich, "titel": "Zuruf"}, WORD: {"pid": 71, "titel": "Brief - Word", "zu": True},
            EDGE: {"pid": 72, "titel": "Edge"}, SETZ: {"pid": 73, "titel": "Einstellungen", "cloaked": 2},
            TOOL: {"pid": 74, "titel": "Palette", "ex": 0x80}, LEER: {"pid": 75, "titel": "Leer", "rect": (0, 0, 0, 0)},
            NOACT: {"pid": 76, "titel": "Leiste", "ex": 0x08000000}}
    e, g, fg, ms, done = vorne_lauf(wins, [INSEL, SETZ, TOOL, LEER, NOACT, EDGE], INSEL, WORD)
    r.append(check("S2: ausgeblendetes (cloaked) Fenster, Werkzeugfenster, NOACTIVATE und leeres Rechteck werden übersprungen: "
                   "das nächste echte Fenster kommt nach vorne", done and fg == EDGE and g.sets == [EDGE], f"fg {fg}, sets {g.sets}"))
    e.close()
    e, g, fg, ms, done = vorne_lauf(wins, [INSEL, SETZ, EDGE], INSEL, SETZ)
    r.append(check("S2: auch das gemerkte letzte Fenster zählt nicht, wenn es ausgeblendet ist",
                   done and fg == EDGE and g.sets == [EDGE], f"fg {fg}, sets {g.sets}"))
    e.close()

    # --- S4: Rückfall auf den alten Bildweg nur, wenn der Fehler auf die Eingabe (das eingefügte Element) zeigt
    e = Neu(mode="yolo")

    async def anderes_feld(items):
        raise desktop.ProviderError("HTTP 200 invalid_request_error:- field=tools[0].display_width")
    e.call = anderes_feld
    e.sag("Öffne Paint.", more=False)
    e.ruhe()
    wait_for(lambda: e.kinds("agent"), 5)
    r.append(check("S4: invalid_request zu einem anderen Feld (nicht input): kein Umschalten auf „nachricht“, Fehler gemeldet",
                   e.erstbild == "aufruf" and any("invalid_request" in str(a) for a in e.kinds("agent")),
                   f"{e.erstbild}, {e.kinds('agent')}"))
    e.close()

    # --- S5: Desktop als Fokus-Rückfall steht im ersten Modellaufruf
    nur = {INSEL: wins[INSEL]}
    e, g, fg, ms, done = vorne_lauf(nur, [INSEL], INSEL, 0)
    r.append(check("S5: kein fremdes Fenster offen (Fokus auf dem Desktop): der erste Modellaufruf sagt es dem Modell",
                   done and bool(e.calls) and "Desktop hat den Fokus" in e.calls[0], e.calls[0][:300] if e.calls else ""))
    e.close()
    e, g, fg, ms, done = vorne_lauf(wins, [INSEL, EDGE], INSEL, EDGE)
    r.append(check("S5: mit Arbeitsfenster kein Desktop-Hinweis", done and bool(e.calls) and "Desktop hat den Fokus" not in e.calls[0], ""))
    e.close()
    return r


def part_runde2():
    """Befunde der zweiten Prüfung: Kostenschleife (B1), Korrektur zu breit (B2), „Ja.“ bei offener Karte (B3),
    Lücke im Leerlauf (B4)."""
    r = []
    senden = {"name": "Senden", "control": "Button", "window": "Test", "target": True}

    def karte(gesagt, pause=.3, klicks=2):
        """Getippter Auftrag, Karte offen; der Nutzer sagt etwas und gibt dann per Hotkey frei."""
        since = len(ls.events())
        e = Neu(mode="sicher")
        e.inspector = Ziel(punkt=senden)
        e.script = [comp(click())] * klicks + [(None, "OK", [])]
        asyncio.run_coroutine_threadsafe(e.on_utterance("Schick die Mail an Max ab"), e.loop)
        ok = wait_for(lambda: e.card is not None, 5)
        erste = e.card[0] if ok else None
        if gesagt:
            e.laut(); e.teil(gesagt.split()[0]); time.sleep(.05); e.stueck(gesagt, False); e.ruhe()
            time.sleep(pause)
        e.resolve(erste, True)
        t = time.monotonic()
        while time.monotonic() - t < 6 and e.busy and len(e.calls) < 20:
            if e.card is not None and e.card[0] != erste:     # jede weitere Karte freigeben
                e.resolve(e.card[0], True)
            time.sleep(.02)
        ende = not e.busy
        res = dict(karte=ok, exec=e.fake("exec"), held=e.fake("held"), calls=len(e.calls), ende=ende,
                   weiter=len(ev("task.finish_weiter", since)))
        e.close()
        return res

    # --- B1: zurückgehaltene Karte in einer Äußerung ohne Auftragstext darf das Modell nicht endlos neu rufen
    a = karte("An Lisa bitte.")
    r.append(check("B1: Karte offen, Nutzer sagt etwas Neues, Freigabe per Hotkey: zurückgehalten, neu geplant, der Auftrag "
                   "endet mit höchstens 4 Modellaufrufen", a["karte"] and a["ende"] and a["calls"] <= 4 and a["held"] == ["click 10,20"],
                   str(a)))
    e = Neu(mode="yolo", exe=False)
    e.busy = True
    e.rede = frueh.Rede(time.monotonic())
    e.rede.fertig, e.rede.gehalten, e.rede.stimme = True, 1, time.monotonic() - 60
    e.rede.teile = ["Schick es ab"]
    n = 0
    for _ in range(frueh.WECK_MAX + 5):
        e.rede.gemeldet = False                 # so, als käme „Nutzer ist fertig“ nie beim Modell an
        got = e.sync(e.fertig_halten({"action": "done", "text": "OK"}, type("P", (), {"returncode": None})()))
        n += got.get("action") == "view"
    e.close()
    r.append(check("B1: „fertig“ wird je Auftrag höchstens WECK_MAX-mal in einen neuen Modellschritt verwandelt",
                   n == frueh.WECK_MAX, f"{n} von {frueh.WECK_MAX + 5}"))

    # --- B3: reine Zustimmung bei offener Karte macht die Freigabe nicht ungültig
    # (ein Klick: Ein zweiter, neu geplanter Klick kurz nach dem „Ja“ wartet zu Recht auf RUHE_SENDEN.)
    still = karte("", klicks=1)
    for gesagt in ("Ja.", "Ja, passt so.", "Okay, mach.", "Genau, gut."):
        a = karte(gesagt, klicks=1)
        r.append(check(f"B3: „{gesagt}“ bei offener Karte, dann Hotkey: der Klick läuft, nichts zurückgehalten, keine Extra-Aufrufe",
                       a["karte"] and a["ende"] and a["held"] == [] and a["exec"] == still["exec"] and a["calls"] == still["calls"],
                       f"{a} / still {still}"))
    for t, soll in (("Ja.", True), ("ja passt so", True), ("Okay, mach", True), ("Genau", True), ("Gut", True), ("", True),
                    ("Ja, aber an Lisa", False), ("Passt nicht", False), ("An Lisa", False), ("Ja, schick es an Lisa", False)):
        r.append(check(f"B3-Regel: nur_zustimmung({t!r}) = {soll}", frueh.nur_zustimmung(t) == soll, ""))

    # --- B2: Korrektur mitten im Stück nur als Wendeform, nicht nach einem Diktat-/Sprechverb
    for t, soll in (("Öffne Word und schreib, nein danke", 0), ("Öffne Word und schreib nein danke", 0),
                    ("Öffne Word und schreib: Nein danke.", 0), ("Öffne Word. Schreib nein danke.", 0),
                    ("Antworte Max, nein, ich komme nicht.", 0),
                    ("Antworte auf die Mail von Max. Nein, ich habe morgen keine Zeit.", 0),
                    ("Schreib Lisa, nein, das passt nicht.", 0), ("Sag Max, nein danke.", 0),
                    ("Öffne Spotify, stopp die Musik", 0), ("Öffne Spotify, stopp die Musik und spiel Jazz.", 0),
                    ("Such nach Nein Danke Aufkleber.", 0), ("Öffne Word, falsch geschrieben ist egal", 0),
                    ("Öffne Outlook, ach nein, Teams", 1), ("Öffne Outlook. Ach nein, Teams.", 1),
                    ("Öffne Outlook, nein, Teams", 1), ("Öffne Paint, nee, lieber Word", 1),
                    ("Stell einen Timer auf fünf Minuten, nein, zehn.", 1), ("Öffne Paint, stopp, Paint 3D", 1),
                    ("Öffne Outlook, doch lieber Teams", 1), ("Öffne Word und schreib. Ach nein, Excel.", 1),
                    ("Ach nein, Teams", 1), ("Stopp die Musik", 1)):
        n = frueh.korrekturen([t])
        r.append(check(f"B2: korrekturen({t!r}) = {soll}", n == soll, str(n)))
    for t, g, soll in (("Öffne Outlook, nein, Teams", "Outlook", True), ("Öffne Outlook ach nein Teams", "Outlook", True),
                       ("Öffne Paint, nee, lieber Word", "Paint", True), ("Öffne Word und schreib nein danke", "Word", False)):
        r.append(check(f"B2: korrigiert_danach({t!r}, {g!r}) = {soll}", frueh.korrigiert_danach(t, g) == soll, ""))

    def diktat(teil, voll):
        since = len(ls.events())
        e = Neu(mode="yolo")
        e.delay = .4
        e.script = [comp(keys("win"), typ("Word"), keys("enter")), comp(typ("x")), (None, "OK", [])]
        e.laut()
        e.teil(teil)
        wait_for(lambda: e.busy, 3)
        time.sleep(.1)
        e.teil(voll)
        time.sleep(.3)
        e.stueck(voll, False)
        e.ruhe()
        e.idle(10)
        n = len(ev("steer.interrupt", since))
        e.close()
        return n
    n = diktat("Öffne Word und schreib", "Öffne Word und schreib, nein danke.")
    r.append(check("B2: laufender Auftrag, Diktat „… schreib, nein danke.“ unterbricht den Stapel nicht", n == 0, str(n)))
    n = diktat("Öffne Word und schreib", "Öffne Word und schreib. Ach nein, Excel.")
    r.append(check("B2: echte Korrektur „… Ach nein, Excel.“ unterbricht weiter", n >= 1, str(n)))

    # --- B4: Erkennungsfehler im Leerlauf bremst den frühen Start der nächsten Äußerung nicht
    e = Neu(exe=False)
    e.laut(); e.teil("Öffne Paint"); time.sleep(.05); e.stueck("Öffne Paint.", False); e.ruhe()
    wait_for(lambda: len(e.tasks) == 1 and not e.busy, 5)
    time.sleep(.2)
    e.at(e.speech_lost)
    time.sleep(.3)
    e.laut(); e.teil("Öffne Word und zeichne")
    frueh_da = wait_for(lambda: len(e.tasks) >= 2, 1.0)
    e.stueck("Öffne Word und zeichne einen Kreis.", False); e.ruhe()
    e.idle(); e.close()
    r.append(check("B4: speech_lost im Leerlauf, danach neue Äußerung: Start schon aus dem Teiltext",
                   bool(frueh_da) and e.tasks[1][1] == "Öffne Word und zeichne", str([x[1] for x in e.tasks])))
    e = Neu(mode="yolo")
    e.delay = .5
    e.script = [comp(keys("win")), (None, "OK", [])]
    e.laut(); e.teil("Öffne Paint")
    wait_for(lambda: e.busy, 3)
    e.at(e.speech_lost)
    time.sleep(.05)
    lue = e.rede is not None and e.rede.stimme > time.monotonic() + frueh.LUECKE / 2
    e.at(e.stop)
    e.close()
    r.append(check("B4: speech_lost während eines Auftrags hält die Lücke weiter (Nutzer gilt als sprechend)", lue, ""))
    return r


def part_runde3():
    """Befunde der dritten Prüfung: Empfänger-Korrektur nach Sprechverb (K1), Sprechverb nur als Verbform (K2),
    Wendeform mit ganzem Satz als Wortlaut (K3), Zustimmung „Ja, schick.“ (K4)."""
    r = []
    faelle = [
        ("K1", "Schick die Mail an Max, nein, an Lisa.", 1), ("K1", "Schreib Max eine Mail, nein, Lisa.", 1),
        ("K1", "Schreib eine Mail an Max, nein, an Lisa.", 1), ("K1", "Frag Max, nein, Lisa, ob sie morgen kommt.", 1),
        ("K1", "Öffne Word und schreib, nein danke", 0), ("K1", "Antworte Max, nein, ich komme nicht.", 0),
        ("K1", "Sag Max, nein danke.", 0), ("K1", "Antworte auf die Mail von Max. Nein, ich habe morgen keine Zeit.", 0),
        ("K1", "Öffne Spotify, stopp die Musik", 0), ("K1", "Schreib Lisa, nein, das passt nicht.", 0),
        ("K2", "Öffne den Schreibtisch, nein, die Downloads.", 1), ("K2", "Öffne Tipps, nein, Einstellungen.", 1),
        ("K2", "Öffne Sage, nein, Lexware.", 1), ("K2", "Öffne die Fragebogen-Datei, nein, die Rechnung.", 1),
        ("K2", "Öffne die Antwortvorlagen, nein, die Entwürfe.", 1),
        ("K3", "Antworte Max, oh nein, das tut mir leid.", 0), ("K3", "Schreib Lisa, ach nee, wie schade.", 0),
        ("K3", "Öffne Word und schreib. Ach nein, Excel.", 1), ("K3", "Öffne Outlook, ach nein, Teams", 1),
        ("alt", "Öffne Outlook, nein, Teams.", 1), ("alt", "Mach Paint auf, äh nee, Word.", 1),
        ("alt", "Öffne Paint, nee, lieber Word.", 1), ("alt", "Öffne Paint, stopp, Word.", 1),
        ("alt", "Öffne Word, falsch, Excel.", 1), ("alt", "Öffne Word, quatsch, Excel.", 1),
    ]
    for k, t, soll in faelle:
        ist = frueh.korrekturen([t])
        r.append(check(f"{k}-Regel: korrekturen({t!r}) = {soll}", ist == soll, f"ist {ist}"))
    for t, soll in [("Ja, schick.", True), ("Ja, senden.", True), ("Ja, abschicken.", True), ("Ja, mach weiter.", True),
                    ("Ja, ausführen.", True), ("Moment.", False), ("Warte mal.", False), ("Ja.", True),
                    ("Okay, mach", True), ("Ja, aber an Lisa", False), ("Ja, schick das an Lisa", False),
                    ("Nicht senden", False), ("passt nicht", False)]:
        r.append(check(f"K4-Regel: nur_zustimmung({t!r}) = {soll}", frueh.nur_zustimmung(t) == soll, ""))
    return r


def main():
    sys.stdout.reconfigure(encoding="utf-8")      # Ausgabe auch ohne PYTHONIOENCODING (umgeleitet: cp1252)
    parts = [part_regeln, part_schnitt, part_session, part_start, part_teiltext, part_diktat, part_korrektur, part_fortsetzung,
             part_sperre, part_admin, part_log, part_nachpruefung, part_schritt1, part_astra, part_runde2, part_runde3, part_echt]
    only = sys.argv[1:]
    res = []
    for p in parts:
        if only and p.__name__[5:] not in only:
            continue
        print(f"--- {p.__name__[5:]}", flush=True)
        try:
            res += p()
        except Exception as exc:
            import traceback
            traceback.print_exc()
            res.append(check(f"{p.__name__}: Ausnahme {type(exc).__name__}", False, str(exc)[:300]))
    print(f"\n{sum(res)}/{len(res)} bestanden")
    return 0 if all(res) else 1


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)
