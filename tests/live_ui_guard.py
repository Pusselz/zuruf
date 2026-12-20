"""Offline-Test der Oberfläche für Schutzstufen und Freigabe-Karten (kein Modell, keine Kosten,
keine echte Eingabe, kein Fenster auf dem echten Bildschirm).

Prüft: Freigabe-Taste (ApproveKey, auch das zweite Esc von „Esc Esc“), Zusammenspiel mit Strg+Alt
fürs Mikrofon, Bridge.setMode/setCursor (Einstellungen in einem Temp-Ordner), Ablehnen ohne Overlay,
Overlay._apply("approval"/"mode"), Karte (Aktion-Zeile, Bild, Hinweis „Bild“, Zielpunkt, Lage, PlainText, Countdown,
gleiche id nach „keine Karte“), Platz auf dem Laptop (1366 × 768: Karte nie über dem Zielpunkt), Overlay-Prozess
(UTF-8 von stdin, kaputte Zeilen, PYTHONUTF8),
Turn-Pille („Wartet auf dich“, Voll), Insel (Vorschau der Karte, YOLO-Marke, Voll) und dass
Island.qml und Overlay.qml in allen Zuständen ohne QML-Warnung laden. Vorlauf D: Vorschau-Zeile unter dem Diktat.
Aufruf:  python -B tests/live_ui_guard.py
"""
import json
import os
import sys
import tempfile
import types
from pathlib import Path

LIVE = Path(__file__).resolve().parents[1] / "live"
sys.path.insert(0, str(LIVE))
os.environ["LOCALAPPDATA"] = tempfile.mkdtemp()          # Einstellungen nie im echten Profil
os.environ["QT_QPA_PLATFORM"] = "offscreen"               # nichts auf dem echten Bildschirm
os.environ["QT_QUICK_BACKEND"] = "software"
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Basic")

if not (LIVE / "guard.py").exists():                      # Engine-Teil fehlt noch: Stub nur für diesen Test
    _store = {"mode": "sicher", "cursor": True}
    sys.modules["guard"] = types.SimpleNamespace(load_settings=lambda: dict(_store),
                                                 save_settings=lambda d: _store.update(d))

from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer, QUrl, qInstallMessageHandler  # noqa: E402
from PySide6.QtGui import QColor, QGuiApplication  # noqa: E402
from PySide6.QtQml import QQmlApplicationEngine, QQmlEngine, QQmlExpression  # noqa: E402

WARN = []
qInstallMessageHandler(lambda mode, ctx, msg: WARN.append(msg))

import guard  # noqa: E402
import overlay  # noqa: E402
import panel  # noqa: E402

results = []


def check(name, ok, detail=""):
    print(("OK   " if ok else "FEHL ") + name + (f"  ({detail})" if detail and not ok else ""))
    results.append(bool(ok))


def wait(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


CTRL_L, CTRL_R, ALT_L, ALT_R, ENTER, ESC, KEY_A = 0xA2, 0xA3, 0xA4, 0xA5, 0x0D, 0x1B, 0x41


def press(k, seq, t, injected=False):
    """seq: [(vk, down)]; gibt [(ergebnis, geschluckt)] zurück."""
    out = []
    for vk, down in seq:
        out.append((k.feed(vk, down, injected, t), k.swallow))
    return out


def chord(*vks):
    return [(v, True) for v in vks] + [(v, False) for v in reversed(vks)]


def test_keys():
    k = panel.ApproveKey()
    k.open("c1", 1000)
    r = press(k, chord(CTRL_L, ALT_L, ENTER), 1500)
    check("Strg+Alt+Enter gibt frei und wird geschluckt", r[2] == ("approve", True) and k.last == "c1", r)
    check("Loslassen von Enter auch geschluckt, Strg/Alt nicht", r[3] == (None, True) and r[4] == (None, False)
          and r[5] == (None, False), r)
    r = press(k, chord(CTRL_L, ALT_L, ENTER), 1600)
    check("nur einmal: zweites Strg+Alt+Enter tut nichts", all(x == (None, False) for x in r), r)

    k.open("c2", 2000)
    r = press(k, chord(CTRL_L, ALT_R, ENTER), 2500)          # AltGr = Strg links + Alt rechts
    check("AltGr+Enter gibt frei", r[2] == ("approve", True) and k.last == "c2", r)
    k.open("c2b", 2600)
    r = press(k, chord(ALT_R, ENTER), 3100)                   # rechte Alt ohne Strg (US-Layout)
    check("rechte Alt-Taste + Enter gibt frei", r[1] == ("approve", True), r)

    k.open("c3", 3000)
    r = press(k, chord(CTRL_L, ALT_L, ENTER), 3500, injected=True)
    check("eingespeiste Tasten (Agent) tun nichts und werden nicht geschluckt", all(x == (None, False) for x in r), r)
    press(k, [(CTRL_L, True), (ALT_L, True)], 3600, injected=True)
    r = press(k, [(ENTER, True), (ENTER, False)], 3600)
    press(k, [(ALT_L, False), (CTRL_L, False)], 3600, injected=True)
    check("eingespeistes Strg+Alt + echtes Enter gibt nicht frei", r == [(None, False), (None, False)], r)
    r = press(k, [(ENTER, True), (ENTER, False)], 3700)
    check("Enter allein gibt nicht frei", r == [(None, False), (None, False)], r)
    r = press(k, chord(CTRL_L, ESC), 3700)
    check("Strg+Esc bricht nicht ab", all(x == (None, False) for x in r), r)
    r = press(k, [(ESC, True), (ESC, False)], 3800)
    check("Esc bricht ab und wird geschluckt", r == [("deny", True), (None, True)] and k.last == "c3", r)

    k.open("c3b", 4000)
    press(k, [(CTRL_L, True), (ALT_L, True)], 4100)       # Loslassen verpasst (z. B. Strg+Alt+Entf)
    k.pressed = lambda vk: False                             # Tasten sind in Wahrheit oben
    r = press(k, [(ENTER, True), (ENTER, False)], 4600)
    check("verpasstes Loslassen von Strg/Alt: Enter gibt nicht frei", r == [(None, False), (None, False)], r)
    k.pressed = lambda vk: True

    k.close()
    r = press(k, chord(CTRL_L, ALT_L, ENTER), 9000) + press(k, [(ESC, True), (ESC, False)], 9000)
    check("ohne offene Karte: nichts ausgelöst, nichts geschluckt", all(x == (None, False) for x in r), r)

    k.open("c4", 10_000)
    r = press(k, chord(CTRL_L, ALT_L, ENTER), 10_399)
    check("vor 400 ms: nichts ausgelöst, nichts geschluckt", all(x == (None, False) for x in r), r)
    r = press(k, [(ESC, True)], 10_200)
    check("vor 400 ms: Esc geht an das Fenster", r == [(None, False)], r)
    r = press(k, chord(CTRL_L, ALT_L, ENTER), 10_400)
    check("ab 400 ms: freigegeben", r[2] == ("approve", True), r)

    # Strg+Alt fürs Mikrofon darf bei Strg+Alt+Enter nicht auslösen (Hook füttert beide)
    tap, k = panel.CtrlAltTap(), panel.ApproveKey()
    k.open("c5", 0)
    mic = []
    for vk, down in chord(CTRL_L, ALT_L, ENTER):
        mic.append(tap.feed(vk, down, 1000))
        k.feed(vk, down, False, 1000)
    check("Strg+Alt+Enter schaltet das Mikrofon nicht", not any(mic), mic)
    mic = [tap.feed(vk, down, 2000) for vk, down in chord(CTRL_L, ALT_L)]
    check("Strg+Alt allein schaltet das Mikrofon weiter", mic[-1] is True, mic)

    # Esc Esc zum Stoppen: das erste Esc lehnt ab, das zweite darf nicht an die Ziel-App gehen
    k = panel.ApproveKey()
    k.open("e1", 0)
    r = press(k, [(ESC, True), (ESC, False)], 1000)
    r2 = press(k, [(ESC, True), (ESC, False)], 1300)
    check("zweites Esc bis 600 ms nach dem Abbrechen wird geschluckt",
          r == [("deny", True), (None, True)] and r2 == [(None, True), (None, True)], (r, r2))
    r = press(k, [(ESC, True), (ESC, False)], 1400)
    check("ein drittes Esc geht wieder an das Fenster", r == [(None, False), (None, False)], r)
    k.open("e2", 2000)
    press(k, [(ESC, True), (ESC, False)], 2500)
    r = press(k, [(ESC, True), (ESC, False)], 3100)
    check("Esc nach 600 ms geht an das Fenster", r == [(None, False), (None, False)], r)
    k.open("e3", 4000)
    press(k, chord(CTRL_L, ALT_L, ENTER), 4500)
    r = press(k, [(ESC, True), (ESC, False)], 4600)
    check("nach einer Freigabe wird Esc nicht geschluckt", r == [(None, False), (None, False)], r)


class FakeEngine:
    def __init__(self):
        self.mode, self.cursor, self.resolved, self.foreground = "sicher", True, [], 0
        self.model, self.prev, self.pending, self.card, self.busy, self.ui_pids = "terra-low", None, None, None, False, []

    def resolve(self, card_id, ok):
        self.resolved.append((card_id, ok))


class FakePipe:
    def __init__(self, fail=False):
        self.lines, self.fail = [], fail

    def write(self, data):
        if self.fail:
            raise BrokenPipeError("Overlay weg")
        self.lines.append(data)

    def flush(self):
        pass


class FakeOverlay:
    def __init__(self, fail=False, dead=False):
        self.stdin, self.dead = FakePipe(fail), dead

    def poll(self):
        return 1 if self.dead else None


CARD = {"id": "k1", "title": "Freigabe: Senden", "source": "modell", "hotkey": "Strg+Alt+Enter", "timeout": 120,
        "subtitle": "Zuruf fragt vor dem Ausführen",
        "rows": [["Aktion", "Video „urlaub.mp4“ an Felix senden"], ["Empfänger", "Felix"], ["Datei", "urlaub.mp4"],
                 ["Fenster", "WhatsApp"]], "thumb": "", "point": None}


def test_bridge():
    b = panel.Bridge()
    e = b.engine = FakeEngine()
    check("Start: Stufe aus den Einstellungen", b.mode == guard.load_settings()["mode"] == "sicher", b.mode)
    b.setMode("voll")
    check("setMode speichert und setzt die Engine", guard.load_settings()["mode"] == "voll" and e.mode == "voll"
          and b.mode == "voll", (guard.load_settings(), e.mode, b.mode))
    b.setMode("quatsch")
    check("unbekannte Stufe wird ignoriert", b.mode == "voll" and guard.load_settings()["mode"] == "voll")
    # S4: Einstellungen auch während der Arbeit; strenger sofort, sonst Hinweis „gilt ab der nächsten Aufgabe“
    hints = []
    b.toast.connect(lambda t: hints.append(t))
    e.prev, e.pending = "resp_1", ("call_1", [])
    b.set(busy=True)
    b.setMode("sicher")
    check("während der Arbeit: strengere Stufe gilt sofort, ohne Hinweis",
          b.mode == "sicher" and e.mode == "sicher" and guard.load_settings()["mode"] == "sicher" and not hints,
          (b.mode, e.mode, hints))
    b.setMode("voll")
    b.setCursor(False)
    b.setModel("sol")
    check("während der Arbeit: lockerere Stufe, Cursor und Modell angenommen, je ein Hinweis",
          b.mode == "voll" and e.mode == "voll" and not b.cursorOn and e.cursor is False and e.model == "sol"
          and b.model == "sol" and len(hints) == 3 and all("gilt ab der nächsten Aufgabe" in h for h in hints),
          (b.mode, e.mode, b.cursorOn, e.model, hints))
    check("Modellwechsel lässt prev/pending stehen (die Engine verwirft sie beim nächsten Start)",
          e.prev == "resp_1" and e.pending == ("call_1", []), (e.prev, e.pending))
    b.set(approval=CARD)
    b.setMode("sicher")
    blocked_ui = b.mode == "voll"
    b.set(approval={})
    e.card = ("k9", None)
    b.setMode("sicher")
    check("Karte offen (Insel oder Engine): setMode gesperrt", blocked_ui and b.mode == "voll" and e.mode == "voll",
          (blocked_ui, b.mode))
    e.card = None
    b.setCursor(True)
    b.setModel("terra-low")
    b.set(busy=False)
    hints.clear()
    b.setModel("terra")
    b.setModel("terra-low")
    check("ohne Arbeit: kein Hinweis", not hints, hints)
    b.setMode("yolo")
    raw = json.loads(guard.SETTINGS.read_text(encoding="utf-8")) if hasattr(guard, "SETTINGS") else {"mode": "yolo"}
    check("YOLO gesetzt und gespeichert", raw.get("mode") == "yolo" and e.mode == "yolo" and b.mode == "yolo", raw)
    check("YOLO gilt nur bis zum Neustart (Laden ergibt nie YOLO)", guard.load_settings()["mode"] != "yolo",
          guard.load_settings())
    b.setCursor(False)
    check("setCursor speichert und setzt die Engine", guard.load_settings()["cursor"] is False and e.cursor is False
          and b.cursorOn is False)
    b.setMode("sicher")
    b.setCursor(True)
    b.pump()
    notes, toasts, beeps = [], [], []
    b.messageAdded.connect(lambda kind, text: notes.append((kind, text)))
    b.toast.connect(toasts.append)
    panel.beep = lambda: beeps.append(1)

    # ohne Overlay: nie scharf schalten, sofort ablehnen, Notiz
    for name, ov in (("Overlay fehlt", None), ("Pipe kaputt", FakeOverlay(fail=True)),
                     ("Prozess beendet", FakeOverlay(dead=True))):
        b.overlay = ov
        e.resolved.clear()
        notes.clear()
        b.report("approval", dict(CARD, id="x1"))
        b.pump()
        check(f"{name}: Taste nicht scharf, Karte sofort abgelehnt, Notiz",
              not b.keys.active.is_set() and e.resolved == [("x1", False)] and b.approval == {}
              and ("note", "Freigabe-Anzeige fehlt – abgelehnt") in notes and b.overlay is None and not beeps,
              (b.keys.active.is_set(), e.resolved, notes, b.overlay, beeps))

    b.overlay = FakeOverlay()
    e.resolved.clear()
    b.report("approval", CARD)
    check("Karte schaltet die Freigabe-Taste sofort scharf", b.keys.active.is_set() and b.keys.card == "k1")
    check("Karte geht ans Overlay, ein Warnton", b.overlay.stdin.lines and b"approval" in b.overlay.stdin.lines[-1]
          and beeps == [1], (b.overlay.stdin.lines[-1:], beeps))
    b.pump()
    check("Karte als Property, Status wartet", b.approval.get("id") == "k1" and b.status == "Wartet auf Freigabe",
          (b.approval, b.status))
    b.events.append(("approve", "k1"))
    b.pump()
    check("Taste -> engine.resolve(id, True)", e.resolved == [("k1", True)], e.resolved)
    b.events.append(("deny", "k2"))
    b.pump()
    check("Esc -> engine.resolve(id, False)", e.resolved[-1] == ("k2", False), e.resolved)
    b.report("approval", None)
    b.pump()
    check("Karte weg: Taste aus, Property leer", not b.keys.active.is_set() and b.approval == {} and b.status == "Bereit",
          (b.approval, b.status))
    check("Karte weg geht ans Overlay", b'["approval", null]' in b.overlay.stdin.lines[-1], b.overlay.stdin.lines[-1:])
    b.report("mode", "yolo")
    b.pump()
    check("Engine meldet Stufe -> Property", b.mode == "yolo")
    check("approval und mode gehen auch ans Overlay", {"approval", "mode"} <= panel.Bridge.OVERLAY)

    notes.clear()
    toasts.clear()
    b.report("msg", "Freigegeben: Freigabe: Senden – Klick auf „Senden“")
    b.report("toast", "Freigeben geht nur mit Strg+Alt+Enter")
    b.pump()
    check("msg -> Notiz im Gespräch + Toast; toast -> nur Toast",
          notes == [("note", "Freigegeben: Freigabe: Senden – Klick auf „Senden“")]
          and toasts == ["Freigegeben: Freigabe: Senden – Klick auf „Senden“", "Freigeben geht nur mit Strg+Alt+Enter"],
          (notes, toasts))
    notes.clear()
    b.set(mode="sicher")
    b.announce_mode()
    quiet = not notes
    b.set(mode="voll")
    b.announce_mode()
    check("Start: Hinweis nur, wenn die Stufe nicht „Sicher“ ist", quiet and notes and "Voller Zugriff ist an" in notes[0][1],
          notes)
    b.overlay = None
    return b


def find(item, name):
    """Sucht ein QML-Element per objectName (auch in Repeater-Kindern)."""
    if item.objectName() == name:
        return item
    for c in item.childItems():
        hit = find(c, name)
        if hit is not None:
            return hit
    return None


def texts(item):
    """Alle Text-Elemente unter item (QQuickText, keine Eingabefelder)."""
    name = item.metaObject().className()
    out = [item] if name.startswith("QQuickText") and "Input" not in name and "Edit" not in name else []
    for c in item.childItems():
        out += texts(c)
    return out


def text_format(item, ctx):
    """textFormat als Zahl (0 = PlainText); PySide kann das Enum nicht direkt lesen."""
    return QQmlExpression(QQmlEngine.contextForObject(item) or ctx, item, "textFormat").evaluate()[0]


def test_overlay(app):
    import time
    WARN.clear()
    ov = overlay.Overlay(app)
    ok = all(v.status().name == "Ready" for v in ov.views)
    check("Overlay.qml lädt", ok, [e.toString() for v in ov.views for e in v.errors()])
    check("ohne alles: Fenster unnötig", not ov.needed())
    root = ov.views[0].rootObject()
    H = root.height()
    frames = []
    ov.previewFrame.connect(frames.append)
    ov._apply("pointer", {"kind": "move", "x": 180, "y": 120, "ms": 100,
                          "vorschau": True, "start": time.monotonic()})
    wait(350)
    check("Vorschau: genau ein Cursor-Frame, keine laufende Aufgabe",
          len(frames) == 1 and 0 <= frames[0] < 350 and ov.cursorAlive and not ov.busy, frames)
    ov._apply("pointer", {"kind": "zurueck"})
    check("Vorschau: Widerruf blendet nur den Agenten-Cursor aus", not ov.cursorAlive and not ov.needed())
    ov._apply("busy", True)
    ov._apply("view", [0, 0, int(root.width()), int(H)])
    ov._apply("action", "Klickt „Senden“")
    ov._apply("approval", dict(CARD, thumb=overlay._fake_thumb(), point=[int(root.width() * .8), int(H * .85)]))
    check("_apply(approval) setzt Property und macht das Fenster nötig", ov.approval.get("id") == "k1" and ov.needed(),
          ov.approval)
    ov._apply("mode", "yolo")
    check("_apply(mode) setzt Property", ov.mode == "yolo")
    wait(400)
    card = find(root, "card")
    check("Karte zeigt Titel und Countdown", card.property("open") and card.property("secs") == 120
          and card.property("visible"), (card.property("open"), card.property("secs")))
    lead = find(root, "cardLead")
    check("Aktion-Zeile groß unter dem Titel (15 px), nicht noch einmal in den Zeilen",
          lead.property("text") == "Video „urlaub.mp4“ an Felix senden" and lead.property("font").pixelSize() == 15
          and [r[0] for r in card.property("rest").toVariant()] == ["Empfänger", "Datei", "Fenster"],
          (lead.property("text"), card.property("rest").toVariant()))
    check("Untertitel aus der Karte", find(root, "cardSubtitle").property("text") == "Zuruf fragt vor dem Ausführen")
    thumb = find(root, "cardThumb")
    check("Bildausschnitt sichtbar, höchstens so breit wie die Karte", thumb.property("visible") and 0 < thumb.width() <= 440
          and thumb.height() > 0, (thumb.property("visible"), thumb.width(), thumb.height()))
    ring = find(root, "pointRing")
    check("Zielpunkt unten -> Ring dort, Karte in der oberen Hälfte",
          ring.property("visible") and abs(ring.x() - root.width() * .8) < 2 and card.y() < H / 4,
          (ring.property("visible"), ring.x(), card.y()))
    fmts = {text_format(t, ov.views[0].rootContext()) for t in texts(card)}
    check("alle Texte der Karte als PlainText", fmts == {0} and len(texts(card)) >= 10, (fmts, len(texts(card))))
    check("Turn-Pille: „Wartet auf dich“, coral Punkt, kein „Esc Esc“",
          find(root, "pillText").property("text") == "Wartet auf dich" and find(root, "pillDot").property("visible")
          and not find(root, "pillEsc").property("visible")
          and find(root, "pillDot").property("color") == QColor("#FF6E5E"))

    ov._apply("approval", dict(CARD, id="k2", point=[int(root.width() * .5), int(H * .1)], source="klick", subtitle=""))
    wait(300)
    check("Zielpunkt oben -> Karte unten (über der Taskleiste)", card.y() > H / 2 and card.y() + card.height() <= H - 15,
          (card.y(), card.height(), H))
    check("ohne Untertitel: Text nach Quelle", find(root, "cardSubtitle").property("text") == "Erkannt vor der Eingabe")
    check("ohne Bild: kein Bildausschnitt", not find(root, "cardThumb").property("visible"))

    ov._apply("approval", dict(CARD, id="k3", timeout=12, rows=[["Fenster", "<font color=\"#1C1C1E\">x</font>"]]))
    wait(300)
    cd = find(root, "cardCountdown")
    check("letzte 15 s: Countdown coral; ohne Punkt kein Ring, Karte oben",
          cd.property("color") == QColor("#FF6E5E") and not find(root, "pointRing").property("visible") and card.y() < H / 2,
          (cd.property("color"), card.y()))
    check("ohne Zeile „Aktion“: erste Zeile wird groß gezeigt", card.property("lead") == "<font color=\"#1C1C1E\">x</font>")

    # Zeile „Bild“ (Vorschau nicht frisch): klein in coral unter dem Bild, nicht in der Liste
    stale = CARD["rows"] + [["Bild", "Stand vor diesem Schritt"]]
    ov._apply("approval", dict(CARD, id="k5", thumb=overlay._fake_thumb(), rows=stale))
    wait(300)
    note = find(root, "cardThumbNote")
    check("Zeile „Bild“: Hinweis unter dem Bild in coral, nicht in den Zeilen",
          note.property("visible") and note.property("text") == "Stand vor diesem Schritt"
          and note.property("color") == QColor("#FF6E5E") and note.y() > find(root, "cardThumb").y()
          and [r[0] for r in card.property("rest").toVariant()] == ["Empfänger", "Datei", "Fenster"],
          (note.property("visible"), note.property("text"), card.property("rest").toVariant()))
    ov._apply("approval", dict(CARD, id="k6", thumb="", rows=stale))
    wait(200)
    check("ohne Bild: kein Hinweis und keine Zeile „Bild“",
          not note.property("visible") and "Bild" not in [r[0] for r in card.property("rest").toVariant()])

    # dieselbe id nach „keine Karte“ (z. B. neue Engine nach Key-Wechsel) wird neu übernommen
    ov._apply("approval", dict(CARD, id="k7", title="Freigabe: Alt"))
    wait(50)
    title, t_old = find(root, "cardTitle"), card.property("t0")
    ov._apply("approval", dict(CARD, id="k7", title="Freigabe: Neu"))      # Karte noch offen: bleibt
    wait(50)
    kept = title.property("text") == "Freigabe: Alt" and card.property("t0") == t_old
    ov._apply("approval", None)
    wait(50)
    ov._apply("approval", dict(CARD, id="k7", title="Freigabe: Neu"))
    wait(50)
    check("gleiche id nach „keine Karte“: neuer Inhalt und Countdown; ohne Lücke bleibt die Karte",
          kept and title.property("text") == "Freigabe: Neu" and card.property("t0") > t_old,
          (kept, title.property("text"), card.property("t0"), t_old))

    ov._apply("view", [99999, 0, 800, 800])                  # Bildschirm gibt es nicht (mehr)
    ov._apply("approval", dict(CARD, id="k4"))
    check("Arbeitsbereich auf keinem Bildschirm: Karte auf dem Hauptbildschirm", ov.rect == [0, 0, 0, 0], ov.rect)
    ov._apply("approval", None)
    ov._apply("mode", "voll")
    wait(300)
    check("ohne Karte: Pille zeigt die Aktion, Voll-Marke bei Stufe voll",
          find(root, "pillText").property("text") == "Klickt „Senden“" and find(root, "pillVoll").property("visible")
          and find(root, "pillEsc").property("visible"))
    ov._apply("busy", False)
    check("_apply(approval, None) leert", ov.approval == {})
    wait(400)
    check("keine QML-Warnungen im Overlay", not WARN, WARN[:5])
    for v in ov.views:
        v.close()


LONG_ROWS = [["Aktion", "Video „urlaub.mp4“ an Felix in WhatsApp senden und danach den Chat mit Felix archivieren, "
                        "damit er nicht mehr oben in der Liste steht"],
             ["Empfänger", "Felix Mustermann (demo), zuletzt online heute um 09:12"],
             ["Datei", "urlaub.mp4"], ["Fenster", "WhatsApp"], ["Bild", "Stand vor diesem Schritt"]]


def halo_gap(card, px, py):
    """Abstand des Punkts zur Karte samt dunklem Hof (4 px), logische Pixel."""
    x0, y0 = card.x() - 4, card.y() - 4
    x1, y1 = card.x() + card.width() + 4, card.y() + card.height() + 4
    dx, dy = max(x0 - px, 0, px - x1), max(y0 - py, 0, py - y1)
    return (dx * dx + dy * dy) ** .5


def polish(item):
    """Positioner (Column) rechnen erst vor dem nächsten Bild: hier sofort, Kinder zuerst."""
    for c in item.childItems():
        polish(c)
    item.ensurePolished()


def test_card_layout(app):
    """Laptop 1366 × 768 (logisch), Taskleiste 48 px: die Karte überdeckt den Zielpunkt nie."""
    WARN.clear()
    ov = overlay.Overlay(app)
    v = ov.views[0]
    v.setGeometry(0, 0, 1366, 768)
    root = v.rootObject()
    root.setProperty("bottomInset", 48)
    wait(100)
    card, shot = find(root, "card"), find(root, "cardThumb")
    thumb = overlay._fake_thumb()
    ov._apply("busy", True)
    n = [0]

    def show(dpr, x, y, rows):
        n[0] += 1
        root.setProperty("dpr", dpr)
        ov._apply("view", [0, 0, round(1366 * dpr), round(768 * dpr)])
        ov._apply("approval", None)
        ov._apply("approval", dict(CARD, id=f"L{n[0]}", thumb=thumb, rows=rows,
                                   point=None if x is None else [round(x * dpr), round(y * dpr)]))
        QCoreApplication.processEvents()
        polish(card)

    show(1, None, None, CARD["rows"])
    wait(300)
    full = shot.height() if shot.property("visible") else 0
    check("Laptop ohne Zielpunkt: Bild in voller Größe", full > 200, full)
    show(1, 683, 384, CARD["rows"] + [["Bild", "Stand vor diesem Schritt"]])
    wait(100)
    check("Laptop, Ziel in der Mitte: Karte mindestens 24 px weg, Bild kleiner oder weggelassen",
          card.property("visible") and halo_gap(card, 683, 384) >= 24
          and (not shot.property("visible") or shot.height() < full),
          (halo_gap(card, 683, 384), card.y(), card.height(), shot.property("visible"), shot.height()))
    show(1, 683, 560, CARD["rows"])
    wait(100)
    check("Laptop, Ziel weiter unten: Bild verkleinert statt weggelassen",
          shot.property("visible") and 72 <= shot.height() < full and halo_gap(card, 683, 560) >= 24,
          (shot.property("visible"), shot.height(), halo_gap(card, 683, 560)))
    show(1, 900, 384, LONG_ROWS)
    wait(100)
    check("Laptop, lange Karte passt weder darüber noch darunter: neben dem Punkt, mit Bild",
          card.property("beside") and halo_gap(card, 900, 384) >= 24 and shot.property("visible"),
          (card.property("beside"), halo_gap(card, 900, 384), shot.property("visible")))

    # Regel über viele Lagen: nie über dem Punkt, immer ganz auf dem Bildschirm über der Taskleiste
    bad = []
    for dpr in (1, 1.25):
        for rows in (CARD["rows"], LONG_ROWS):
            for x in (60, 400, 683, 1000, 1300):
                for y in range(20, 760, 20):
                    show(dpr, x, y, rows)
                    gap = halo_gap(card, x, y)
                    inside = card.x() >= 0 and card.x() + card.width() <= 1366 and card.y() >= 0 \
                        and card.y() + card.height() <= 768 - 48
                    if gap < 24 or not inside:
                        bad.append((dpr, len(rows), x, y, round(gap), card.x(), card.y(), card.height()))
    check("1 520 Lagen (2 Skalierungen, kurz/lang): Karte nie näher als 24 px am Punkt, ganz sichtbar",
          not bad, bad[:5])
    ov._apply("approval", None)
    ov._apply("busy", False)
    wait(300)
    check("keine QML-Warnungen bei der Platzierung", not WARN, WARN[:5])
    for w in ov.views:
        w.close()


def test_overlay_pipe():
    """Overlay-Prozess: liest UTF-8 unabhängig von der Windows-Kodierung, kaputte Zeilen beenden das Lesen nicht."""
    import subprocess
    check("parse_line: UTF-8 mit „“, → und Emoji",
          overlay.parse_line('["action", "„Datei“ → 😀"]\n'.encode()) == ("action", "„Datei“ → 😀"))
    check("parse_line: kaputte Bytes werden ersetzt", overlay.parse_line(b'["action", "\x81\x8d"]') == ("action", "\ufffd\ufffd"))
    seen, real = {}, subprocess.Popen
    subprocess.Popen = lambda *a, **kw: seen.update(kw)
    try:
        overlay.start_process(sys.executable, {"PATH": os.environ.get("PATH", "")})
    finally:
        subprocess.Popen = real
    env = seen.get("env", {})
    check("start_process setzt PYTHONUTF8=1 (und Software-Grafik)",
          env.get("PYTHONUTF8") == "1" and env.get("QT_QUICK_BACKEND") == "software", env)
    # echter Overlay-Prozess, unsichtbar (offscreen), ohne UTF-8-Modus: erst Müll, dann stdin zu.
    # Stirbt der Lese-Thread an einer Zeile, sieht er das Ende nie und der Prozess läuft weiter.
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
    env.update(QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software")
    p = subprocess.Popen([sys.executable, "-B", str(LIVE / "overlay.py"), "--serve"], stdin=subprocess.PIPE,
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env, cwd=str(LIVE),
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    lines = [b"\x81\x8d\x8f\x90\x9d\n", b"kein json\n", b"[1]\n", b"null\n", b'{"a": 1}\n', b'["action", "\x81\x8d"]\n',
             '["action", "Öffnet „Datei“ → 😀"]\n'.encode()]
    p.stdin.write(b"".join(lines))
    p.stdin.close()
    try:
        code = p.wait(30)
    except subprocess.TimeoutExpired:
        p.kill()
        code = None
    err = p.stderr.read().decode("utf-8", "replace")
    check("Lese-Thread überlebt kaputte Bytes und Zeilen (liest bis zum Ende, Prozess endet sauber)", code == 0 and "Traceback" not in err,
          (code, err[-300:]))


def test_island(app, b):
    WARN.clear()
    eng = QQmlApplicationEngine()
    eng.rootContext().setContextProperty("bridge", b)
    eng.load(QUrl.fromLocalFile(str(LIVE / "ui" / "Island.qml")))
    check("Island.qml lädt", bool(eng.rootObjects()), WARN)
    if not eng.rootObjects():
        return
    w = eng.rootObjects()[0]
    w.setGeometry(0, 0, 440, 900)
    root = w.contentItem()
    b.set(hasKey=True, forceOpen=True, mode="sicher")
    seen = {}
    steps = [lambda: w.setProperty("settingsOpen", True), lambda: w.setProperty("yoloAsk", True),
             lambda: (w.setProperty("yoloAsk", False), b.set(mode="yolo")),
             lambda: seen.__setitem__("until", find(root, "yoloUntil").property("visible")),
             lambda: w.setProperty("settingsOpen", False),
             lambda: b.set(forceOpen=False), lambda: b.set(listening=True, level=.5),
             lambda: seen.__setitem__("badge", [i.property("visible") for i in all_named(root, "yoloBadge")]),
             lambda: b.set(listening=False, busy=True, action="Tippt"),
             lambda: b.set(approval=CARD),
             lambda: (seen.__setitem__("peek", w.property("peekText")),
                      seen.__setitem__("keys", find(root, "peekKeys").property("visible"))),
             lambda: b.set(approval=dict(CARD, title="Freigabe: Löschen", rows=[["Fenster", "Outlook"]])),
             lambda: seen.__setitem__("peek2", w.property("peekText")),
             lambda: b.set(approval=dict(CARD, rows=[["Aktion", "x" * 300]])),
             lambda: seen.__setitem__("peek3", w.property("peekText")),
             lambda: b.set(approval={}, mode="voll", action="Tippt"),
             lambda: seen.__setitem__("voll", find(root, "peekVoll") is None and w.property("peek")),
             lambda: b.set(busy=False, approval={}, mode="voll", forceOpen=True)]
    for s in steps:
        s()
        wait(250)
    check("YOLO-Abfrage schließt beim Einklappen", w.property("yoloAsk") is False)
    check("Einstellungen YOLO: „Gilt bis zum Neustart.“", seen.get("until") is True, seen)
    check("YOLO beim Zuhören: gefüllte Blitz-Marke sichtbar", True in seen.get("badge", []), seen)
    check("Vorschau bei Karte: Titel ohne „Freigabe:“, Aktion, darunter die Tasten",
          seen.get("peek") == "Senden: Video „urlaub.mp4“ an Felix senden" and seen.get("keys") is True, seen)
    check("Vorschau ohne Zeile „Aktion“: erste Zeile", seen.get("peek2") == "Löschen: Outlook", seen.get("peek2"))
    check("Vorschau kürzt lange Aktionen", len(seen.get("peek3", "")) <= 100 and seen.get("peek3", "").endswith("…"),
          seen.get("peek3"))
    check("Vorschau bei Stufe voll: keine Zeile „Voll · Voller Zugriff“ mehr (der Kopf zeigt die Stufe)",
          seen.get("voll") is True, seen)
    check("keine QML-Warnungen in allen Zuständen", not WARN, WARN[:5])
    w.close()


def test_styled():
    """C6: Markdown sicher (erst escapen, dann nur fett/kursiv/Code/Aufzählung/Umbruch; Links -> Linktext)."""
    s = panel.styled
    check("styled: **a** -> <b>a</b>", s("**a**") == "<b>a</b>", s("**a**"))
    check("styled: <img src=x> bleibt escaped", s("<img src=x>") == "&lt;img src=x&gt;", s("<img src=x>"))
    check("styled: [t](http://x) -> t", s("[t](http://x)") == "t", s("[t](http://x)"))
    out = s("*kursiv* und `a*b*c`\n- eins\n* zwei\n# Kopf\n<a href=\"http://x\">klick</a> & <b>roh</b>")
    check("styled: kursiv, Code unverändert, Aufzählung, Kopf fett, Umbrüche; kein <a>, kein rohes <b>",
          out.startswith("<i>kursiv</i> und <font") and "a*b*c" in out and "<br>• eins<br>• zwei<br><b>Kopf</b><br>" in out
          and "<a" not in out and "&lt;a href" in out and "&lt;b&gt;roh&lt;/b&gt;" in out and "&amp;" in out, out)
    check("styled: Dateinamen mit _ und 2*3*4 bleiben", s("mein_datei_name.txt 2*3*4") == "mein_datei_name.txt 2*3*4",
          s("mein_datei_name.txt 2*3*4"))
    check("Anzeigedauer: max(6 s, 4 s + 300 ms pro Wort)",
          panel.answer_ms("OK") == 6000 and panel.answer_ms(" ".join(["w"] * 20)) == 10000)


def test_hook_speed():
    """C1: ein Hook für Strg+Alt und Freigabe-Taste; Callback-Dauer p99 (ohne fremde Last auf dem GIL)."""
    import ctypes
    import time
    from collections import deque
    events, keys, tap = deque(), panel.ApproveKey(), panel.CtrlAltTap()
    passed = []
    proc = panel.hook_proc(events, keys, tap, lambda h, c, w, l: passed.append(w) or 0)
    s = panel.KBDLLHOOKSTRUCT()
    addr = ctypes.addressof(s)

    def key(vk, down, injected=False):
        s.vk, s.flags, s.time = vk, 0x10 if injected else 0, s.time + 7
        t0 = time.perf_counter_ns()
        r = proc(0, 0x100 if down else 0x101, addr)
        return r, time.perf_counter_ns() - t0

    key(CTRL_L, True), key(ALT_L, True), key(ALT_L, False), key(CTRL_L, False)
    check("Hook: Strg+Alt antippen -> hotkey", list(events) == [("hotkey", None)], list(events))
    events.clear()
    keys.open("h1", int(time.monotonic() * 1000) - 1000)
    r = [key(CTRL_L, True)[0], key(ALT_L, True)[0], key(ENTER, True)[0], key(ENTER, False)[0],
         key(ALT_L, False)[0], key(CTRL_L, False)[0]]
    check("Hook: Strg+Alt+Enter bei offener Karte -> approve, Enter geschluckt (1), Rest weitergereicht",
          list(events) == [("approve", "h1")] and r[2] == 1 and r[3] == 1 and r[0] == 0 and r[5] == 0, (list(events), r))
    events.clear()
    times = []
    for i in range(30000):                       # Tippen, ab und zu Strg+Alt und eingespeiste Tasten
        vk = KEY_A + i % 26
        times.append(key(vk, True, injected=i % 5 == 0)[1])
        times.append(key(vk, False, injected=i % 5 == 0)[1])
        if i % 500 == 0:
            times += [key(CTRL_L, True)[1], key(ALT_L, True)[1], key(ALT_L, False)[1], key(CTRL_L, False)[1]]
    times.sort()
    p99, p50 = times[int(len(times) * .99)] / 1000, times[len(times) // 2] / 1000
    print(f"     Hook-Callback: p50 {p50:.1f} µs, p99 {p99:.1f} µs, {len(times)} Tasten")
    check(f"Hook-Callback p99 unter 50 µs (gemessen {p99:.1f} µs)", p99 < 50, p99)
    check("Hook: beim Tippen nichts geschluckt, nur die Strg+Alt-Tipps als Ereignis",
          all(e == ("hotkey", None) for e in events) and len(events) == 60, len(events))


def test_pump():
    """C1/S2/S3/S1: schnelle Werte mit eigenem Signal und gedrosselt, Antworten, Diktat, ui_pids."""
    b = panel.Bridge()
    b.engine = FakeEngine()
    n = {"changed": 0, "level": 0, "partial": 0, "dictation": 0}
    b.changed.connect(lambda: n.__setitem__("changed", n["changed"] + 1))
    b.levelChanged.connect(lambda: n.__setitem__("level", n["level"] + 1))
    b.partialChanged.connect(lambda: n.__setitem__("partial", n["partial"] + 1))
    b.dictationChanged.connect(lambda: n.__setitem__("dictation", n["dictation"] + 1))
    for i in range(30):
        b.events.append(("level", (i + 1) / 30))
    b.events.append(("partial", "x" * 500))
    b.pump()
    check("Pegel und Teiltext: eigene Signale, kein allgemeines „changed“ (Insel bindet nicht neu)",
          n == {"changed": 0, "level": 1, "partial": 1, "dictation": 0} and b.level == 1.0, n)
    check("Teiltext nicht mehr auf 220 Zeichen gekappt", len(b.partial) == 500, len(b.partial))
    n["level"] = 0
    for i in range(34):                          # 1 s lang 25-30 Hz Pegel, Abfrage alle 30 ms
        b.events.append(("level", (i % 7) / 7))
        b.pump()
        wait(30)
    check("Pegel höchstens 10× pro Sekunde an die Insel", 5 <= n["level"] <= 11, n["level"])

    msgs, toasts, answers, dones = [], [], [], []
    b.messageAdded.connect(lambda k, t: msgs.append((k, t)))
    b.toast.connect(toasts.append)
    b.answer.connect(lambda t, ms: answers.append((t, ms)))
    b.done.connect(lambda: dones.append(1))
    b.events.extend([("agent", "**OK** <img src=x>"), ("answer", "Paint ist **nicht** aufgegangen."),
                     ("answer", "  "), ("done", "")])
    b.pump()
    check("agent -> Gespräch (sicher formatiert), kein Toast", msgs == [("agent", "<b>OK</b> &lt;img src=x&gt;")]
          and not toasts, (msgs, toasts))
    check("answer -> Antwortblock mit Dauer; leere Antwort -> nichts",
          answers == [("Paint ist <b>nicht</b> aufgegangen.", 6000)], answers)
    check("done -> nur Glyph-Signal", dones == [1] and not toasts, (dones, toasts))

    b.dictation_timer.setInterval(300)
    b.events.append(("dictation", "Ich möchte, dass du"))
    b.pump()
    b.events.extend([("dictation", "Ich möchte, dass du die Woche planst"), ("dictation", "")])
    b.pump()
    kept = b.dictation
    wait(450)
    check("Diktat: ganzer Text; nach dem Abschicken noch stehen, dann weg",
          kept == "Ich möchte, dass du die Woche planst" and b.dictation == "", (kept, b.dictation))
    b.events.extend([("dictation", "neu"), ("dictation", ""), ("dictation", "neu und mehr")])
    b.pump()
    wait(450)
    check("Diktat: neuer Text vor Ablauf hält die Anzeige", b.dictation == "neu und mehr", b.dictation)
    # „nein“ zur Karte: kein user/steer-Ereignis, nur Teiltext und dann Diktat "" -> kein alter Teiltext bleibt stehen
    b.events.extend([("partial", "nein"), ("dictation", "nein")])
    b.pump()
    b.events.append(("dictation", ""))
    b.pump()
    stale = b.partial
    b.events.extend([("dictation", ""), ("partial", "weiter")])
    b.pump()
    check("Diktat abgeschickt/verworfen: Teiltext wird mit geleert (später neuer Teiltext bleibt)",
          stale == "" and b.partial == "weiter", (stale, b.partial))
    b.set(partial="")

    ov = FakeOverlay()
    ov.pid = 4321
    b.overlay = ov
    b.update_ui_pids()
    first = list(b.engine.ui_pids)
    ov.dead = True
    b.to_overlay("busy", True)
    check("S1: ui_pids = [Insel, Overlay]; Overlay weg -> nur die Insel",
          first == [os.getpid(), 4321] and b.engine.ui_pids == [os.getpid()], (first, b.engine.ui_pids))


class MaskCounter:
    """Steht für das Fenster: zählt setMask-Aufrufe."""
    def __init__(self):
        self.n = 0

    def setMask(self, region):
        self.n += 1


def test_island_new(app):
    """C2–C6 in der Insel: Diktat, Antwortblock, Layout (Oberkante fest, kein Überschwingen, ganze Zeilen),
    Einstellungen (Flickable, Beenden, bleiben bei busy offen), Maske nicht pro Bild."""
    WARN.clear()
    b = panel.Bridge()
    b.engine = FakeEngine()
    eng = QQmlApplicationEngine()
    eng.rootContext().setContextProperty("bridge", b)
    eng.load(QUrl.fromLocalFile(str(LIVE / "ui" / "Island.qml")))
    w = eng.rootObjects()[0]
    w.setGeometry(0, 0, 440, 900)
    root = w.contentItem()
    isl = find(root, "island")
    b.set(hasKey=True, side="right", anchor=.3, mode="sicher")
    wait(400)
    top0 = isl.y()
    counter = b.window = MaskCounter()

    long = ("Also ich möchte, dass du mir hilfst, die Woche zu planen. Am Montag habe ich um neun den Termin "
            "mit dem Steuerberater, danach muss ich die Unterlagen fertig machen. ") * 8
    b.set(listening=True, dictation=long[:200])
    hs = []
    for _ in range(20):
        wait(16)
        hs.append(isl.height())
    want = w.property("wantH")
    check("Diktat: Insel 392 breit, Oberkante bleibt, wächst ohne Überschwingen auf die Zielhöhe",
          w.property("wantW") == 392 and abs(isl.y() - top0) < .5 and max(hs) <= want + .5
          and abs(isl.height() - want) < .5, (w.property("wantW"), top0, isl.y(), max(hs), want))
    check("Maske nicht pro Bild gesetzt (höchstens 3× für eine Größenänderung)", counter.n <= 3, counter.n)
    b.set(dictation=long)
    wait(400)
    clip, label = find(root, "peekClip"), None
    label = [t for t in texts(clip)][0]
    line_h = label.property("implicitHeight") / max(1, label.property("lineCount"))
    lines = clip.height() / line_h
    check("langes Diktat: höchstens 60 % der Höhe, ganze Zeilen, die neuesten Zeilen sichtbar",
          isl.height() <= 900 * .6 + 1 and abs(lines - round(lines)) < .02 and round(lines) >= 10
          and abs(label.y() + label.height() - clip.height()) < .5 and label.property("text") == long,
          (isl.height(), lines, label.y(), label.height(), clip.height()))
    fmt_live = text_format(label, eng.rootContext())
    check("Diktat/Live-Text als PlainText", fmt_live == 0, fmt_live)

    b.set(dictation="", listening=False)
    b.events.append(("answer", "**Paint ist nicht aufgegangen.** Das Fenster läuft mit *Admin-Rechten*.\n"
                               "- Klick ein anderes Fenster an\n- Dann sag es noch einmal [Hilfe](http://x) <img src=x>"))
    b.pump()
    wait(400)
    box, ans = find(root, "answerBox"), find(root, "answerLabel")
    text = ans.property("text")
    check("Antwortblock: sichtbar, mint, 18 px, Medium, StyledText, sicher formatiert",
          box.property("visible") and ans.property("color") == QColor("#5EF0C4") and ans.property("font").pixelSize() == 18
          and ans.property("font").weight() == 500 and text_format(ans, eng.rootContext()) == 4
          and "<b>Paint ist nicht aufgegangen.</b>" in text and "<img" not in text and "Hilfe" in text and "http" not in text,
          (box.property("visible"), ans.property("color"), text))
    check("Antwortblock: Insel 392 breit, Oberkante fest, höchstens halbe Höhe",
          w.property("wantW") == 392 and abs(isl.y() - top0) < .5 and box.height() <= 450, (isl.y(), box.height()))
    check("Antwort bleibt nach Wortzahl stehen (Timer)", w.property("answerText") == text)
    QMetaObjectInvoke(w, "closeAnswer")
    wait(300)
    check("× / Klick schließt die Antwort", w.property("answerText") == "" and not w.property("peek"))
    b.events.append(("answer", "Wort " * 400))
    b.pump()
    wait(400)
    check("sehr lange Antwort: bei halber Höhe gekappt, scrollbar", box.height() <= 450 + .5
          and find(root, "answerBox").childItems()[0].property("interactive") is True, box.height())
    QMetaObjectInvoke(w, "closeAnswer")
    b.events.append(("done", ""))
    b.pump()
    wait(50)
    flash = w.property("doneFlash") and w.property("mode") == "news" and not w.property("peek")
    check("done: kein Toast, nur das Zeichen kurz mint", flash, (w.property("doneFlash"), w.property("mode")))

    b.set(forceOpen=True)
    w.setProperty("settingsOpen", True)
    wait(400)
    flick = find(root, "settingsFlick")
    check("Einstellungen in einer Flickable, Knopf „Zuruf beenden“ vorhanden",
          flick is not None and find(root, "quitButton") is not None and flick.property("contentHeight") > 300
          and hasattr(b, "quit"), flick)
    from PySide6.QtTest import QTest
    from PySide6.QtCore import Qt
    models = find(root, "modelList")
    flick.setProperty("contentY", max(0, flick.property("contentHeight") - flick.height()))
    wait(100)
    for row, key in [(1, "gemini-live"), (0, "terra")]:
        point = models.mapToItem(root, 70, 22 + row * 46).toPoint()
        QTest.mouseClick(w, Qt.LeftButton, Qt.NoModifier, point)
        wait(100)
        saved = json.loads(panel.SETTINGS.read_text(encoding="utf-8"))
        check("Modell aus der Liste auswählen und speichern: " + key,
              b.model == b.engine.model == saved["model"] == key, (b.model, b.engine.model, saved["model"]))
    b.set(busy=True)
    wait(250)
    still = w.property("settingsOpen")
    b.set(busy=False)
    wait(250)
    check("Einstellungen bleiben offen, wenn eine Aufgabe startet und endet", still and w.property("settingsOpen")
          and w.property("expanded"), (still, w.property("settingsOpen")))
    # Der Modellklick lässt den Qt-Testzeiger über der Insel. Vor dem Test des
    # verzögerten Öffnens darf kein Hover-Timer des vorigen Schritts laufen.
    from PySide6.QtCore import QPoint
    QTest.mouseMove(w, QPoint(5, 880))
    b.set(forceOpen=False)
    w.setProperty("hoverOpen", False)
    wait(300)
    b.set(busy=True)
    wait(250)
    b.pointerAt.emit(isl.x() + 10, isl.y() + 10)
    b.set(busy=False)
    wait(50)
    early = w.property("hoverOpen")                # erst nach 350 ms: eine Antwort hätte Vorrang
    wait(450)
    over = w.property("hoverOpen") and w.property("expanded") and not early
    w.setProperty("hoverOpen", False)
    wait(300)
    b.set(busy=True)
    wait(250)
    b.pointerAt.emit(isl.x() + 10, isl.y() + 10)
    b.set(busy=False)
    b.answer.emit("Antwort", 6000)                 # Antwort kommt gleich nach busy=False
    wait(450)
    check("Arbeit endet mit Antwort: Insel bleibt zu, Antwort sichtbar",
          not w.property("hoverOpen") and w.property("answerShown"), (w.property("hoverOpen"), w.property("answerShown")))
    w.setProperty("answerText", "")
    b.set(busy=True)
    wait(250)
    b.pointerAt.emit(isl.x() + 10, isl.y() + 10)   # erst über, dann daneben: verzögertes Öffnen muss entfallen
    b.set(busy=False)
    b.set(busy=True)
    wait(250)
    b.pointerAt.emit(5.0, 880.0)
    b.set(busy=False)
    wait(450)
    check("Arbeit endet: Zeiger über der Insel -> sofort offen; daneben -> zu, Einstellungen geschlossen",
          over and not w.property("hoverOpen") and not w.property("settingsOpen"),
          (over, w.property("hoverOpen"), w.property("settingsOpen")))
    got = []
    b.pointerAt.connect(lambda x, y: got.append((x, y)))
    b.window = w
    b.check_pointer()
    b.window = None
    check("check_pointer meldet den Zeiger in Fensterkoordinaten", len(got) == 1, got)
    calls = []
    b.check_pointer = lambda: calls.append(1)
    b.set(busy=False)
    b.events.append(("busy", False))             # „fertig“ ohne vorherige Arbeit: offene Insel bleibt in Ruhe
    b.pump()
    b.events.extend([("busy", True), ("busy", False)])
    b.pump()
    del b.check_pointer
    check("Zeiger-Prüfung nur, wenn wirklich eine Arbeit endet", calls == [1], calls)

    b.set(forceOpen=True)
    b.messageAdded.emit("user", "<b>roh</b> vom Nutzer")
    b.messageAdded.emit("agent", panel.styled("**fett** vom Modell"))
    wait(300)
    fu = [text_format(t, eng.rootContext()) for t in all_named(root, "msg-user")]
    fa = [text_format(t, eng.rootContext()) for t in all_named(root, "msg-agent")]
    check("Gespräch: Nutzertext PlainText (weiß), Modelltext StyledText",
          fu == [0] and fa == [4] and all_named(root, "msg-user")[0].property("color") == QColor("#F5F5F7"), (fu, fa))
    b.set(forceOpen=False)
    wait(300)
    check("keine QML-Warnungen in den neuen Zuständen", not WARN, WARN[:5])
    w.close()


def test_vorschau(app):
    """Vorlauf D: Vorschau-Zeile unter dem Diktat (eigenes Signal, PlainText, wächst nach unten, Oberkante fest,
    weg bei Ende/Korrektur/Arbeit/Karte, langes Diktat bleibt unter 60 %), live-ui.json behält „vorlauf“."""
    WARN.clear()
    b = panel.Bridge()
    b.engine = FakeEngine()
    n = {"changed": 0, "vorschau": 0}
    b.changed.connect(lambda: n.__setitem__("changed", n["changed"] + 1))
    b.vorschauChanged.connect(lambda: n.__setitem__("vorschau", n["vorschau"] + 1))
    b.events.extend([("dictation", "Öffne mal Outlook"), ("vorschau", "Outlook · links gefunden")])
    b.pump()
    check("Bridge: vorschau mit eigenem Signal (kein allgemeines „changed“)",
          b.vorschau == "Outlook · links gefunden" and n == {"changed": 0, "vorschau": 1}, (b.vorschau, n))
    b.events.append(("dictation", ""))
    b.pump()
    gone_end = b.vorschau == ""
    b.events.extend([("dictation", "x"), ("vorschau", "Paint · Startweg gefunden"), ("listen", False)])
    b.pump()
    check("Bridge: Vorschau weg, wenn das Diktat abgeschickt ist oder das Zuhören endet",
          gone_end and b.vorschau == "", b.vorschau)
    b.dictation_timer.stop()
    b.set(dictation="")

    eng = QQmlApplicationEngine()
    eng.rootContext().setContextProperty("bridge", b)
    eng.load(QUrl.fromLocalFile(str(LIVE / "ui" / "Island.qml")))
    w = eng.rootObjects()[0]
    w.setGeometry(0, 0, 440, 900)
    root = w.contentItem()
    isl = find(root, "island")
    b.set(hasKey=True, side="right", anchor=.3, mode="sicher", listening=True)
    wait(400)
    top0 = isl.y()
    b.set(dictation="Ich möchte, dass du in Outlook die letzte Mail suchst")
    wait(400)
    h0 = isl.height()
    line = find(root, "vorschau")
    hidden0 = line is not None and not line.property("visible")
    b.set(vorschau="Outlook · links gefunden")
    wait(400)
    clip = find(root, "peekClip")
    below = line.mapToItem(root, 0, 0).y() >= clip.mapToItem(root, 0, 0).y() + clip.height() - .5
    inside = line.mapToItem(root, 0, 0).y() + line.height() <= isl.y() + isl.height() + .5
    check("Insel: Vorschau-Zeile erst mit Text sichtbar, unter dem Diktat, in der Insel",
          hidden0 and line.property("visible") and line.property("text") == "Outlook · links gefunden"
          and below and inside, (hidden0, line.property("visible"), below, inside))
    check("Insel: Zeile ist ruhig (12 px, zweite Textfarbe, PlainText, eine Zeile)",
          line.property("font").pixelSize() == 12 and text_format(line, eng.rootContext()) == 0
          and line.property("maximumLineCount") == 1 and line.property("color") != QColor("#F5F5F7"),
          (line.property("font").pixelSize(), line.property("color")))
    check("Insel: wächst nach unten (Oberkante fest), höher als ohne Vorschau",
          abs(isl.y() - top0) < .5 and isl.height() > h0 + 10, (top0, isl.y(), h0, isl.height()))
    b.set(busy=True)
    wait(300)
    busy_hidden = not line.property("visible")
    b.set(busy=False)
    b.set(approval={"id": "v1", "title": "Freigabe: Senden", "rows": [["Aktion", "Senden"]], "hotkey": "Strg+Alt+Enter"})
    wait(300)
    card_hidden = not line.property("visible")
    b.set(approval={})
    wait(300)
    b.set(vorschau="")
    wait(300)
    check("Insel: Vorschau weg bei Arbeit (Klick-Durchlass), bei Karte und bei Korrektur (leer)",
          busy_hidden and card_hidden and not line.property("visible"), (busy_hidden, card_hidden))
    long = ("Also ich möchte, dass du mir hilfst, die Woche zu planen. Am Montag habe ich um neun den Termin "
            "mit dem Steuerberater, danach muss ich die Unterlagen fertig machen. ") * 8
    b.set(dictation=long, vorschau="Outlook · gefunden")
    wait(400)
    label = [t for t in texts(clip)][0]
    line_h = label.property("implicitHeight") / max(1, label.property("lineCount"))
    lines = clip.height() / line_h
    check("Insel: langes Diktat mit Vorschau bleibt unter 60 % der Höhe, ganze Zeilen, Zeile sichtbar",
          isl.height() <= 900 * .6 + 1 and abs(lines - round(lines)) < .02 and line.property("visible")
          and line.mapToItem(root, 0, 0).y() + line.height() <= isl.y() + isl.height() + .5,
          (isl.height(), lines))
    b.set(dictation="", vorschau="", listening=False)
    wait(300)
    check("keine QML-Warnungen mit Vorschau-Zeile", not WARN, WARN[:5])
    w.close()

    # live-ui.json: die Insel schreibt Seite/Anker/Modell und behält den Vorlauf-Schalter
    panel.SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    panel.SETTINGS.write_text(json.dumps({"side": "left", "anchor": .4, "model": "terra-low", "vorlauf": "B,G"}), "utf-8")
    b2 = panel.Bridge()
    b2.switchSide() if False else b2.set(side="right")
    b2.save_prefs()
    saved = json.loads(panel.SETTINGS.read_text(encoding="utf-8"))
    check("live-ui.json: Speichern der Insel behält „vorlauf“", saved.get("vorlauf") == "B,G" and saved.get("side") == "right",
          saved)
    panel.SETTINGS.unlink()


def test_hoert(app):
    """Sofort-Rückmeldung: „Ich höre …“ vom ersten Laut bis zum ersten Text (eigenes Signal, ruhig, weicht dem
    Text, der Arbeit, der Karte und dem Ende des Zuhörens). Letztes Arbeitsfenster: nie Insel oder Overlay."""
    WARN.clear()
    b = panel.Bridge()
    b.engine = FakeEngine()
    n = {"changed": 0, "hoert": 0}
    b.changed.connect(lambda: n.__setitem__("changed", n["changed"] + 1))
    b.hoertChanged.connect(lambda: n.__setitem__("hoert", n["hoert"] + 1))
    b.set(listening=True)
    n["changed"] = 0
    b.events.append(("hoert", True))
    b.pump()
    an = b.hoert is True and n == {"changed": 0, "hoert": 1}
    b.events.append(("listen", False))
    b.pump()
    aus_ende = b.hoert is False
    b.events.append(("hoert", True))            # Zuhören ist aus: nichts zeigen
    b.pump()
    check("Bridge: hoert mit eigenem Signal; aus, wenn das Zuhören endet; ohne Zuhören nie an",
          an and aus_ende and b.hoert is False, (an, aus_ende, b.hoert, n))

    eng = QQmlApplicationEngine()
    eng.rootContext().setContextProperty("bridge", b)
    eng.load(QUrl.fromLocalFile(str(LIVE / "ui" / "Island.qml")))
    w = eng.rootObjects()[0]
    w.setGeometry(0, 0, 440, 900)
    root = w.contentItem()
    isl = find(root, "island")
    clip = find(root, "peekClip")
    b.set(hasKey=True, side="right", anchor=.3, mode="sicher", listening=True, hoert=False)
    wait(400)
    w0 = isl.width()
    zu = not clip.property("visible")
    b.set(hoert=True)
    wait(400)
    label = [t for t in texts(clip)][0]
    gezeigt = clip.property("visible") and label.property("text") == "Ich höre …"
    ruhig = label.property("color") != QColor("#F5F5F7") and label.property("font").pixelSize() == 14 \
        and text_format(label, eng.rootContext()) == 0
    check("Insel: „Ich höre …“ erscheint ohne Text (vorher zu), gedämpfte Farbe, 14 px, PlainText",
          zu and gezeigt and ruhig and isl.width() > w0 + 100,
          (zu, gezeigt, ruhig, w0, isl.width(), label.property("text")))
    b.set(partial="Öffne")
    wait(300)
    text_da = label.property("text") == "Öffne" and label.property("color") == QColor("#F5F5F7")
    b.set(partial="", busy=True, action="Schaut hin …")
    wait(300)
    arbeit = label.property("text") == "Schaut hin …"
    b.set(busy=False, action="")
    b.set(approval={"id": "h1", "title": "Freigabe: Senden", "rows": [["Aktion", "Senden"]], "hotkey": "Strg+Alt+Enter"})
    wait(300)
    karte = "Ich höre" not in str(label.property("text"))
    b.set(approval={})
    b.set(hoert=False)
    wait(400)
    check("Insel: der erkannte Text, die Arbeit und die Karte haben Vorrang; danach wieder zu",
          text_da and arbeit and karte and not clip.property("visible"),
          (text_da, arbeit, karte, clip.property("visible"), label.property("text")))
    check("keine QML-Warnungen mit „Ich höre …“", not WARN, WARN[:5])
    w.close()

    # Letztes fremdes Arbeitsfenster: Insel und Overlay (eigener Prozess) zählen nie.
    b3 = panel.Bridge()
    b3.engine = FakeEngine()
    b3.engine.ui_pids, b3.engine.foreground = [os.getpid(), 424242], 111
    real = panel.gui.GetForegroundWindow, panel.target_pid
    try:
        panel.gui.GetForegroundWindow = lambda: 999
        panel.target_pid = lambda h: 424242
        b3.pump()
        overlay_vorn = b3.engine.foreground
        panel.target_pid = lambda h: os.getpid()
        b3.pump()
        insel_vorn = b3.engine.foreground
        panel.target_pid = lambda h: 777
        b3.pump()
        fremd_vorn = b3.engine.foreground
    finally:
        panel.gui.GetForegroundWindow, panel.target_pid = real
    check("Panel: Overlay oder Insel vorne ändern das letzte Arbeitsfenster nicht; ein fremdes Fenster schon",
          (overlay_vorn, insel_vorn, fremd_vorn) == (111, 111, 999), (overlay_vorn, insel_vorn, fremd_vorn))


def QMetaObjectInvoke(obj, name):
    from PySide6.QtCore import QMetaObject
    QMetaObject.invokeMethod(obj, name)


def all_named(item, name):
    out = [item] if item.objectName() == name else []
    for c in item.childItems():
        out += all_named(c, name)
    return out


def main():
    app = QGuiApplication.instance() or QGuiApplication(sys.argv)
    test_keys()
    test_styled()
    test_hook_speed()
    test_pump()
    b = test_bridge()
    test_overlay(app)
    test_card_layout(app)
    test_overlay_pipe()
    test_island(app, b)
    test_island_new(app)
    test_vorschau(app)
    test_hoert(app)
    print(f"\n{sum(results)}/{len(results)} bestanden")
    QCoreApplication.processEvents()
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
