"""Zuruf Live: schwarze Insel am Bildschirmrand (Qt Quick, ui/Island.qml).

Sprechen oder tippen, Zuruf erledigt es auf dem ganzen Bildschirm. Ein Gespräch über den
ganzen Tag; während Zuruf arbeitet, kannst du weiter reden.
Strg+Alt antippen: Zuhören an/aus. Esc Esc: sofort stoppen.
Freigabe-Karte offen: Strg+Alt+Enter gibt frei, Esc bricht ab.
Test ohne Modell: python panel.py --shots ORDNER  (rendert alle Zustände als PNG)
"""
import ctypes
from ctypes import wintypes
from collections import deque
import html
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Property, QTimer, QUrl, Signal, Slot, Qt, QRect
from PySide6.QtGui import QCursor, QGuiApplication, QRegion
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickWindow  # noqa: F401  (damit rootObjects() ein QQuickWindow liefert)

from windows_target import gui, target_pid
import guard
import overlay as overlay_proc
from openai_live import key, MODELS
from credentials import read as saved_key, write as save_key

HERE = Path(__file__).resolve().parent
SETTINGS = Path(os.environ.get("LOCALAPPDATA", str(HERE))) / "Zuruf" / "live-ui.json"
WIDTH = 440
WDA_EXCLUDEFROMCAPTURE = 0x11


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vk", wintypes.DWORD), ("scan", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
CTRL = {0x11, 0xA2, 0xA3}
ALT = {0x12, 0xA4, 0xA5}
MODIFIERS = CTRL | ALT | {0x10, 0xA0, 0xA1, 0x5B, 0x5C}
VK_RETURN, VK_ESCAPE, VK_RMENU = 0x0D, 0x1B, 0xA5
MODES = ("sicher", "voll", "yolo")
CHOICES = tuple(k for k in MODELS if k != "decisions") + ("gemini-live",)


_LINK = re.compile(r"\[([^\]\n]+)\]\([^)\n]*\)")
_CODE = re.compile(r"`([^`\n]+)`")
_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*|__(?=\S)(.+?)(?<=\S)__")
_ITALIC = re.compile(r"(?<![*\w])\*(?=\S)(.+?)(?<=\S)\*(?![*\w])|(?<![_\w])_(?=\S)(.+?)(?<=\S)_(?![_\w])")
_BULLET = re.compile(r"^[ \t]*[-*+•][ \t]+")
_HEAD = re.compile(r"^[ \t]*#{1,6}[ \t]+(.+)$")


def styled(text):
    """Agenten-Text (Markdown) sicher für Text.StyledText: zuerst HTML escapen, dann nur **fett**, *kursiv*,
    `Code`, Aufzählungen und Zeilenumbrüche. Links werden zum Linktext. Nie <a>, nie <img>.
    Nur für Text des Modells; Nutzertext, Notizen, Karten und Live-Text bleiben PlainText."""
    lines = []
    for line in html.escape(str(text).replace("\x00", ""), quote=False).replace("\r", "").split("\n"):
        head = _HEAD.match(line)
        if head:
            line = "**" + head.group(1).strip("*") + "**"
        lines.append(_BULLET.sub("• ", line))
    s = _LINK.sub(r"\1", "\n".join(lines))
    codes = []
    s = _CODE.sub(lambda m: codes.append(m.group(1)) or f"\x00{len(codes) - 1}\x00", s)
    s = _BOLD.sub(lambda m: "<b>" + (m.group(1) or m.group(2)) + "</b>", s)
    s = _ITALIC.sub(lambda m: "<i>" + (m.group(1) or m.group(2)) + "</i>", s)
    s = re.sub("\x00(\\d+)\x00", lambda m: '<font color="#C8C8D0">' + codes[int(m.group(1))] + "</font>", s)
    return s.replace("\n", "<br>")


def answer_ms(text):
    """Anzeigedauer einer Antwort: max(6 s, 4 s + 300 ms pro Wort)."""
    return max(6000, 4000 + 300 * len(str(text).split()))


def first_model(prefs):
    """ZURUF_MODEL (gesetzt für diesen Start) vor gespeicherter Wahl vor Standard."""
    for m in (os.environ.get("ZURUF_MODEL"), prefs.get("model")):
        if m in CHOICES:
            return m
    return "terra"


class CtrlAltTap:
    """Erkennt: Strg + linke Alt-Taste gedrückt und wieder losgelassen, keine andere Taste dazwischen."""

    def __init__(self):
        self.held, self.chord, self.other, self.t0 = set(), set(), False, 0

    def feed(self, vk, down, time_ms):
        if vk not in MODIFIERS:
            if down:
                self.other = True
            return False
        if down:
            if not self.held:
                self.chord, self.other, self.t0 = set(), False, time_ms
            self.held.add(vk)
            self.chord.add("ctrl" if vk in CTRL else "lalt" if vk == 0xA4 else "other")
            return False
        self.held.discard(vk)
        return (not self.held and not self.other and self.chord == {"ctrl", "lalt"}
                and (time_ms - self.t0) & 0xFFFFFFFF < 1200)


class ApproveKey:
    """Freigabe per Taste, nur solange eine Karte offen ist: Strg+Alt+Enter (auch AltGr+Enter) gibt frei,
    Esc bricht ab. Nur echte Tasten (nie vom Agenten eingespeiste), erst 400 ms nach Erscheinen der Karte,
    damit ein Enter beim Tippen nichts freigibt. Ohne Karte wird nie etwas geschluckt – außer einem
    zweiten Esc bis 600 ms nach dem Abbrechen (wer zum Stoppen Esc Esc drückt, soll der App kein Esc schicken).
    open()/close() kommen aus dem Engine-Thread, feed() aus dem Hook-Thread."""
    DELAY = 400
    GRACE = 600

    def __init__(self, pressed=lambda vk: True):
        self.active = threading.Event()
        self.card, self.since, self.last = None, 0, None
        self.held, self.eat, self.swallow = set(), set(), False
        self.denied_at = None           # Zeit des Esc, das zuletzt abgebrochen hat
        self.pressed = pressed          # echter Tastenzustand; gegen verpasstes Loslassen (Strg+Alt+Entf)

    def open(self, card_id, time_ms):
        self.card, self.since = card_id, time_ms
        self.active.set()

    def close(self):
        self.active.clear()
        self.card = None

    def feed(self, vk, down, injected, time_ms):
        """-> None | "approve" | "deny"; self.swallow sagt, ob die Taste geschluckt werden soll."""
        self.swallow = False
        if injected:
            return None
        if vk in CTRL or vk in ALT:
            (self.held.add if down else self.held.discard)(vk)
            return None
        if not down:
            if vk in self.eat:                    # zugehöriges Loslassen auch schlucken
                self.eat.discard(vk)
                self.swallow = True
            return None
        if vk == VK_ESCAPE and self.denied_at is not None and 0 <= time_ms - self.denied_at < self.GRACE:
            self.denied_at = None                 # das zweite Esc von „Esc Esc“ auch schlucken (nur eins)
            self.eat.add(vk)
            self.swallow = True
            return None
        if not self.active.is_set() or (time_ms - self.since) & 0xFFFFFFFF < self.DELAY:
            return None
        self.held = {v for v in self.held if self.pressed(v)}
        ctrl, alt = bool(self.held & CTRL), bool(self.held & ALT)
        if vk == VK_RETURN and alt and (ctrl or VK_RMENU in self.held):
            verdict = "approve"
        elif vk == VK_ESCAPE and not ctrl and not alt:
            verdict = "deny"
        else:
            return None
        self.last = self.card
        self.close()                              # nur die angezeigte Karte, nur einmal
        self.eat.add(vk)
        self.swallow = True
        self.denied_at = time_ms if verdict == "deny" else None
        return verdict


def beep():
    """Ein kurzer Warnton, wenn eine Freigabe-Karte erscheint (vielleicht auf einem anderen Bildschirm)."""
    try:
        import winsound
        winsound.MessageBeep(0x30)                # MB_ICONEXCLAMATION
    except Exception:
        pass


def hook_proc(events, keys, tap, call_next):
    """Der eine Tastatur-Callback für Strg+Alt (Zuhören) und die Freigabe-Taste (ApproveKey).
    Jede Taste im ganzen System wartet auf ihn, darum minimal: Felder lesen, Flags setzen,
    Ereignis an eine deque hängen (append ist ohne Lock). Kein Warten, keine Ausgabe."""
    at = KBDLLHOOKSTRUCT.from_address
    put = events.append
    clock = time.monotonic
    feed_tap, feed_keys = tap.feed, keys.feed

    def proc(code, wparam, lparam):
        if code == 0:
            k = at(lparam)
            vk, flags = k.vk, k.flags
            down = wparam == 0x100 or wparam == 0x104
            if not flags & 0x10 and feed_tap(vk, down, k.time):      # nur echte Tasten
                put(("hotkey", None))
            verdict = feed_keys(vk, down, flags & 0x12 != 0, int(clock() * 1000))
            if verdict:
                put((verdict, keys.last))
            if keys.swallow:
                return 1                          # Freigabe-Taste erreicht kein anderes Fenster
        return call_next(None, code, wparam, lparam)
    return proc


def ctrl_alt_tap(events, keys):
    """Strg + linke Alt-Taste kurz zusammen antippen (ohne andere Taste): Zuhören an/aus.
    Ein normales Tastenkürzel ohne Buchstabe gibt es in Windows nicht, darum ein Tastatur-Hook.
    AltGr (Strg + rechte Alt-Taste) löst nicht aus, damit @ € { } weiter gehen.
    Derselbe Hook nimmt bei offener Freigabe-Karte Strg+Alt+Enter / Esc an (ApproveKey)."""
    u, k32 = ctypes.windll.user32, ctypes.windll.kernel32
    u.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
    u.CallNextHookEx.restype = ctypes.c_ssize_t
    u.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
    u.SetWindowsHookExW.restype = wintypes.HHOOK
    k32.GetModuleHandleW.restype = wintypes.HMODULE
    u.GetAsyncKeyState.restype = ctypes.c_short
    keys.pressed = lambda vk: u.GetAsyncKeyState(vk) < 0
    proc = hook_proc(events, keys, CtrlAltTap(), u.CallNextHookEx)

    keep = HOOKPROC(proc)                                 # Referenz halten, sonst räumt Python sie weg
    hook = u.SetWindowsHookExW(13, keep, k32.GetModuleHandleW(None), 0)   # WH_KEYBOARD_LL
    if not hook:
        events.append(("msg", "Strg+Alt konnte nicht eingerichtet werden. Zuhören geht über das Mikrofon."))
        return
    msg = wintypes.MSG()
    while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        u.TranslateMessage(ctypes.byref(msg))
        u.DispatchMessageW(ctypes.byref(msg))


def _prop(name, kind, signal):
    return Property(kind, lambda self: self._s[name], notify=signal)


class Bridge(QObject):
    changed = Signal()
    # schnelle Werte mit eigenem Signal: sonst bindet bei jedem Pegel die ganze Insel neu
    levelChanged = Signal()
    partialChanged = Signal()
    dictationChanged = Signal()
    vorschauChanged = Signal()
    hoertChanged = Signal()
    FAST = {"level": "levelChanged", "partial": "partialChanged", "dictation": "dictationChanged",
            "vorschau": "vorschauChanged", "hoert": "hoertChanged"}
    messageAdded = Signal(str, str)
    toast = Signal(str)
    answer = Signal(str, int)           # Antwortblock: StyledText, Anzeigedauer in ms
    done = Signal()                     # Aufgabe erledigt, nichts zu sagen: nur kurzes Glyph-Signal
    pointerAt = Signal(float, float)    # Zeiger in Fensterkoordinaten, wenn die Arbeit endet
    reset = Signal()

    def __init__(self):
        super().__init__()
        try:
            prefs = json.loads(SETTINGS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            prefs = {}
        conf = guard.load_settings()
        self.prefs = prefs              # live-ui.json: auch Schlüssel, die die Insel nicht selbst setzt (z. B. „vorlauf“)
        self._s = {"side": prefs.get("side", "right"), "anchor": float(prefs.get("anchor", .3)),
                   "busy": False, "listening": False, "hasKey": False, "status": "Bereit",
                   "action": "", "partial": "", "dictation": "", "vorschau": "", "hoert": False, "level": 0.0, "cost": "", "forceOpen": False,
                   "mode": conf["mode"], "cursorOn": bool(conf["cursor"]), "approval": {},
                   "model": first_model(prefs)}
        self.engine = None
        self.window = None
        self.events = deque()           # (art, wert); append/popleft ohne Lock (auch aus dem Hook-Thread)
        self.step = ""
        self.mask = None
        self.overlay = None             # eigener Prozess: Cursor, Markierungen, Turn-Pille
        self.overlay_lock = threading.Lock()
        self.keys = ApproveKey()        # Freigabe-Taste (Hook-Thread)
        self.level_at = 0.0             # Pegel höchstens 10× pro Sekunde an die Insel
        self.level_next = None
        self.dictation_timer = QTimer(self)     # nach dem Abschicken bleibt das Diktat 3 s stehen
        self.dictation_timer.setSingleShot(True)
        self.dictation_timer.setInterval(3000)
        self.dictation_timer.timeout.connect(lambda: self.set(dictation=""))

    def set(self, **kw):
        slow, fast = False, []
        for k, v in kw.items():
            if self._s.get(k) != v:
                self._s[k] = v
                if k in self.FAST:
                    fast.append(self.FAST[k])
                else:
                    slow = True
        for name in fast:
            getattr(self, name).emit()
        if slow:
            self.changed.emit()

    def save_prefs(self):
        try:
            SETTINGS.parent.mkdir(parents=True, exist_ok=True)
            keep = {k: v for k, v in self.prefs.items() if k == "vorlauf"}   # Vorlauf-Schalter bleibt erhalten
            SETTINGS.write_text(json.dumps({"side": self._s["side"], "anchor": self._s["anchor"],
                                               "model": self._s["model"], **keep}), encoding="utf-8")
        except OSError:
            pass

    # ---------- aus QML ----------
    def notify(self, text):
        self.toast.emit(text)
        self.messageAdded.emit("note", text)

    @Slot(str, result=bool)
    def submit(self, text):
        if not self.engine:
            self.notify("Erst den OpenAI-Key einrichten: Key kopieren, dann auf den Schlüssel klicken.")
            return False
        if text.strip():
            self.engine.submit(text.strip())
        return True

    @Slot()
    def toggleListen(self):
        if self.engine:
            self.engine.toggle_listen()

    @Slot()
    def stop(self):
        if self.engine and self._s["busy"]:
            self.engine.stop()
            self.set(action="Stoppt …")

    @Slot()
    def switchSide(self):
        self.set(side="left" if self._s["side"] == "right" else "right")
        self.save_prefs()
        place(self.window, self._s["side"])

    @Slot(float)
    def setAnchor(self, value):
        self.set(anchor=min(.95, max(.05, value)))
        self.save_prefs()

    def working(self):
        """Arbeitet Zuruf gerade? (Engine zuerst: die Insel erfährt es erst mit der nächsten Abfrage.)"""
        return bool(self._s["busy"] or getattr(self.engine, "busy", False))

    def later(self, what):
        """Hinweis, wenn eine Einstellung erst ab der nächsten Aufgabe gilt."""
        if self.working():
            self.notify(what + " – gilt ab der nächsten Aufgabe.")

    @Slot(str)
    def setMode(self, mode):
        """Schutzstufe: sicher | voll | yolo. Auch während der Arbeit: strenger gilt sofort, lockerer ab der
        nächsten Aufgabe (die Engine setzt das um). Gesperrt, solange eine Freigabe-Karte offen ist."""
        if mode not in MODES or mode == self._s["mode"]:
            return
        if self._s["approval"] or getattr(self.engine, "card", None):
            return
        stricter = MODES.index(mode) < MODES.index(self._s["mode"])
        self.store(mode=mode)
        if self.engine:
            self.engine.mode = mode
        self.set(mode=mode)
        self.report("mode", mode)
        self.messageAdded.emit("note", {"sicher": "Schutz: Sicher – Zuruf fragt vor unumkehrbaren und riskanten Aktionen.",
                                        "voll": "Schutz: Voller Zugriff – Zuruf fragt nur noch vor unumkehrbaren Aktionen.",
                                        "yolo": "YOLO an – Zuruf fragt nicht mehr nach. Gilt bis zum Neustart. "
                                                "Esc Esc stoppt weiterhin."}[mode])
        if not stricter:
            self.later("Schutzstufe")

    def announce_mode(self):
        """Beim Start: Ist der Schutz nicht „Sicher“, soll man das sofort sehen."""
        text = {"voll": "Voller Zugriff ist an – Zuruf fragt nur noch vor unumkehrbaren Aktionen.",
                "yolo": "YOLO ist an – Zuruf fragt nicht nach."}.get(self._s["mode"])
        if text:
            self.notify(text)

    @Slot(str)
    def setModel(self, name):
        """Modell für die nächste Aufgabe, auch während der Arbeit. Die Engine liest es erst beim Start
        einer Aufgabe und verwirft dann die Antwort-Kette des alten Modells (prev/pending)."""
        if name not in CHOICES or name == self._s["model"]:
            return
        self.set(model=name)
        self.save_prefs()
        if self.engine:
            self.engine.model = name
        self.later("Modell")

    @Slot(bool)
    def setCursor(self, on):
        """Agenten-Cursor, auch während der Arbeit (die Engine liest ihn beim Start einer Aufgabe)."""
        if bool(on) == self._s["cursorOn"]:
            return
        self.store(cursor=bool(on))
        if self.engine:
            self.engine.cursor = bool(on)
        self.set(cursorOn=bool(on))
        self.later("Agenten-Cursor")

    @Slot()
    def quit(self):
        """„Zuruf beenden“ im Zahnrad: aboutToQuit -> shutdown() stoppt Engine und Overlay."""
        QGuiApplication.quit()

    def store(self, **kw):
        conf = guard.load_settings()
        conf.update(kw)
        guard.save_settings(conf)

    @Slot(float, float, float, float)
    def setMask(self, x, y, w, h):
        # Nur die Insel nimmt Klicks an; daneben geht alles an die Fenster darunter.
        rect = QRect(int(x), int(y), int(w), int(h))
        if self.window is not None and rect != self.mask:
            self.mask = rect
            self.window.setMask(QRegion(rect))

    @Slot()
    def saveKey(self):
        try:
            secret = key("clipboard")
        except Exception:
            self.notify("Bitte zuerst den OpenAI-API-Key kopieren, dann erneut klicken.")
            return
        try:
            save_key(secret)
        except (RuntimeError, ValueError):
            self.notify("Windows konnte den Key nicht speichern.")
            return
        if self.engine:
            self.engine.close()
            self.engine = None
        self.start_engine()
        self.notify("Key gespeichert. Die Zwischenablage kannst du jetzt leeren.")

    # ---------- Modell-Sitzung ----------
    OVERLAY = {"pointer", "marks", "turn", "view", "busy", "action", "approval", "mode"}
    OVERLAY_ONLY = {"pointer", "marks", "turn", "view"}

    def report(self, kind, value):
        """Aus dem Engine-Thread. Cursor und Markierungen gehen direkt ans Overlay (keine 30-ms-Abfrage),
        damit der gezeichnete Klick zeitlich zur echten Eingabe passt.
        Freigabe-Karte: Die Taste wird nur scharf, wenn das Overlay die Karte bekommen hat. Ohne
        sichtbare Karte (Overlay fehlt oder Pipe kaputt) wird sofort abgelehnt – nie blind freigeben."""
        if kind == "approval" and value:
            if not self.to_overlay(kind, value):
                self.keys.close()
                if self.engine:
                    self.engine.resolve(value.get("id"), False)
                self.events.append(("msg", "Freigabe-Anzeige fehlt – abgelehnt"))
                return
            self.keys.open(value["id"], int(time.monotonic() * 1000))   # sofort, nicht erst mit der Abfrage
            beep()
            self.events.append((kind, value))
            return
        if kind == "approval":
            self.keys.close()
        if kind in self.OVERLAY:
            self.to_overlay(kind, value)
        if kind not in self.OVERLAY_ONLY:
            self.events.append((kind, value))

    def to_overlay(self, kind, value):
        """Eine Zeile an den Overlay-Prozess. False, wenn es keinen gibt oder er weg ist."""
        with self.overlay_lock:
            ov = self.overlay
            if ov is None:
                return False
            if getattr(ov, "poll", lambda: None)() is not None:
                self.overlay = None              # Prozess beendet
                self.update_ui_pids()
                return False
            try:
                ov.stdin.write((json.dumps([kind, value], ensure_ascii=False) + "\n").encode())
                ov.stdin.flush()
                return True
            except (OSError, ValueError):
                self.overlay = None              # Overlay weg: Insel arbeitet ohne weiter
                self.update_ui_pids()
                return False

    def update_ui_pids(self):
        """S1: Zuruf.exe ignoriert echte Eingaben an Insel und Overlay (sie brechen dann keine Aufgabe ab).
        Nach dem Engine-Start und wenn sich der Overlay-Prozess ändert."""
        if self.engine is None:
            return
        ov = self.overlay
        pid = getattr(ov, "pid", None) if ov is not None else None
        self.engine.ui_pids = [os.getpid()] + ([int(pid)] if isinstance(pid, int) and pid > 0 else [])

    def start_engine(self):
        try:
            secret = saved_key()
        except RuntimeError as err:
            self.notify(str(err))
            return
        if not secret:
            self.set(hasKey=False)
            return
        from desktop import Engine
        if os.environ.get("ZURUF_ABBILD", "an") != "aus":
            try:                        # Desktop-Abbild (Fenster + Tabs) im Hintergrund; nur lesend, ~5 ms Start
                import abbild
                abbild.start()
            except Exception:
                pass                    # dann nimmt der erste Schritt wie bisher open_windows
        self.engine = Engine(secret, self.report)
        self.engine.model = self._s["model"]
        self.update_ui_pids()
        self.set(hasKey=True)
        self.reset.emit()
        history = self.engine.memory.entries[-14:]
        for e in history:
            if e["kind"] == "user":
                self.messageAdded.emit("user", e["text"])
            else:
                self.messageAdded.emit("agent", styled(e["text"]))
        if history:
            self.messageAdded.emit("note", "Gespräch von heute geladen – Zuruf kennt den Verlauf.")
        self.set(mode=self.engine.mode)     # die Engine liest die Stufe beim Start (YOLO gilt nie über einen Neustart)
        self.announce_mode()

    def pump(self):
        fg = gui.GetForegroundWindow()
        # Letztes fremdes Arbeitsfenster: nie die Insel und nie das Overlay (eigener Prozess).
        if self.engine and fg and target_pid(fg) not in {os.getpid(), *self.engine.ui_pids}:
            self.engine.foreground = fg
        fast = {}                               # Pegel/Teiltext/Diktat: nur der letzte Wert pro Abfrage
        while self.events:
            kind, value = self.events.popleft()
            if kind in ("level", "partial", "dictation", "vorschau"):
                fast[kind] = value
                if kind == "dictation" and value:
                    fast["shown"] = value           # Text und „abgeschickt“ in einer Abfrage: Text zuerst zeigen
                elif kind == "dictation":           # abgeschickt/verworfen: das Teilstück ist darin enthalten.
                    fast["partial"] = ""            # Sonst bliebe es stehen (z. B. „nein“ zur Karte, leere Erkennung)
                    fast["vorschau"] = ""           # Vorlauf-Vorschau gehört zum Diktat
            elif kind == "hotkey":
                self.toggleListen()
            elif kind in ("approve", "deny"):
                if self.engine:
                    self.engine.resolve(value, kind == "approve")
            elif kind == "approval":
                self.set(approval=dict(value) if value else {})
                self.refresh_status()
            elif kind == "mode":
                self.set(mode=value if value in MODES else "sicher")
            elif kind in ("user", "steer"):
                fast.pop("partial", None)
                self.set(partial="")
                self.messageAdded.emit(kind, value)
            elif kind == "agent":               # S3: jeder Text ins Gespräch, kein Toast mehr
                self.messageAdded.emit("agent", styled(value))
            elif kind == "answer":              # S3: nur was du sehen sollst -> Antwortblock
                if str(value).strip():
                    self.answer.emit(styled(value), answer_ms(value))
            elif kind == "done":                # S3: erledigt ohne Inhalt -> Glyph kurz mint
                self.done.emit()
            elif kind == "hoert":              # erster Laut bis erster Text: „Ich höre …“
                self.set(hoert=bool(value) and self._s["listening"])
            elif kind == "say":
                self.set(action=value[:140])
            elif kind == "busy":
                self.step = ""
                if not value and self._s["busy"]:
                    self.check_pointer()        # vor dem Aufklappen: Zeiger über der Insel -> sofort öffnen
                self.set(busy=bool(value), action="Schaut hin …" if value else "")
                click_through(self.window, bool(value))
                self.refresh_status()
            elif kind == "listen":
                fast.pop("level", None)
                self.level_next = None
                self.set(listening=bool(value), level=0.0)
                if not value:
                    fast.pop("partial", None)
                    fast.pop("vorschau", None)
                    self.set(partial="", vorschau="", hoert=False)
                self.refresh_status()
            elif kind == "action":
                self.set(action=value)
            elif kind == "step":
                self.step = value
                self.refresh_status()
            elif kind == "cost":
                self.set(cost=f"{value:.2f} $ Sitzung".replace(".", ","))
            elif kind == "msg":
                self.messageAdded.emit("note", str(value))
                self.toast.emit(str(value))
            elif kind == "toast":               # nur kurz zeigen, nicht ins Gespräch
                self.toast.emit(str(value))
        if "partial" in fast:
            self.set(partial=str(fast["partial"]))
        if "vorschau" in fast:
            self.set(vorschau=str(fast["vorschau"] or "")[:80])
        if "shown" in fast:
            self.show_dictation(str(fast["shown"]))
        if "dictation" in fast:
            self.show_dictation(str(fast["dictation"]))
        if "level" in fast:
            self.level_next = float(fast["level"])
        now = time.monotonic()
        if self.level_next is not None and now - self.level_at >= 0.1:
            self.set(level=self.level_next)
            self.level_next, self.level_at = None, now

    def show_dictation(self, text):
        """S2: der ganze bisher gesagte Text. Leer = abgeschickt oder verworfen: noch 3 s stehen lassen."""
        if text:
            self.dictation_timer.stop()
            self.set(dictation=text)
        elif self._s["dictation"] and not self.dictation_timer.isActive():
            self.dictation_timer.start()

    def check_pointer(self):
        """Zeiger in Fensterkoordinaten an die Insel (Klicks gingen während der Arbeit durch die Insel)."""
        if self.window is not None:
            p = self.window.mapFromGlobal(QCursor.pos())
            self.pointerAt.emit(float(p.x()), float(p.y()))

    def refresh_status(self):
        if self._s["approval"]:
            text = "Wartet auf Freigabe"
        elif self._s["busy"]:
            text = "Arbeitet" + (f" · {self.step}" if self.step else "")
        elif self._s["listening"]:
            text = "Hört zu"
        else:
            text = "Bereit"
        self.set(status=text)

    side = _prop("side", str, changed)
    anchor = _prop("anchor", float, changed)
    busy = _prop("busy", bool, changed)
    listening = _prop("listening", bool, changed)
    hasKey = _prop("hasKey", bool, changed)
    status = _prop("status", str, changed)
    action = _prop("action", str, changed)
    partial = _prop("partial", str, partialChanged)
    dictation = _prop("dictation", str, dictationChanged)
    hoert = _prop("hoert", bool, hoertChanged)              # „Ich höre …“ vom ersten Laut bis zum ersten Text
    vorschau = _prop("vorschau", str, vorschauChanged)      # Vorlauf D: „Outlook · links gefunden“ (nie „erledigt“)
    level = _prop("level", float, levelChanged)
    cost = _prop("cost", str, changed)
    forceOpen = _prop("forceOpen", bool, changed)
    mode = _prop("mode", str, changed)
    cursorOn = _prop("cursorOn", bool, changed)
    model = _prop("model", str, changed)
    approval = _prop("approval", "QVariantMap", changed)


def hwnd(window):
    return int(window.winId())


def place(window, side):
    """Fenster an den äußeren Rand: rechts = rechter Rand des rechtesten Bildschirms, links = linkester."""
    screens = QGuiApplication.screens()
    if side == "right":
        pick = max(screens, key=lambda s: s.geometry().x() + s.geometry().width())
    else:
        pick = min(screens, key=lambda s: s.geometry().x())
    a = pick.availableGeometry()
    x = a.x() + a.width() - WIDTH if side == "right" else a.x()
    window.setGeometry(x, a.y(), WIDTH, a.height())


def click_through(window, on):
    """Während Zuruf arbeitet, gehen Klicks durch die Insel (das Modell sieht sie nicht)."""
    if window is not None:
        window.setFlag(Qt.WindowTransparentForInput, on)
        exclude_from_capture(window)


def exclude_from_capture(window):
    ctypes.windll.user32.SetWindowDisplayAffinity(hwnd(window), WDA_EXCLUDEFROMCAPTURE)


def scroll_end(window, name):
    """Für --shots: eine Flickable (objectName) ganz nach unten scrollen."""
    from PySide6.QtQuick import QQuickItem
    item = window.findChild(QQuickItem, name)
    if item is not None:
        item.setProperty("contentY", max(0.0, item.property("contentHeight") - item.height()))


def shots(app, bridge, window, folder):
    """Alle Zustände ohne Modell rendern (Design-Prüfung). Kein Key, keine Kosten."""
    from PySide6.QtGui import QImage, QPainter, QLinearGradient, QColor
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    msgs = [("user", "Öffne mal die Präsentation von gestern und mach Folie 3 größer."),
            ("agent", "Erledigt – Folie 3 ist jetzt im Vollbild."),
            ("user", "Und schick den Link an Mara."),
            ("steer", "Nein, erst an Jonas."),
            ("agent", "Okay. Der Entwurf an Jonas liegt in Outlook bereit – soll ich senden?")]
    steps = [
        ("idle", lambda: bridge.set(hasKey=True)),
        ("listen", lambda: bridge.set(listening=True, level=.6, status="Hört zu")),
        ("speaking", lambda: bridge.set(partial="Kannst du die Präsentation auf den rechten Bildschirm")),
        ("vorschau", lambda: bridge.set(partial="Öffne mal Outlook auf dem linken Bildschirm",
                                        vorschau="Outlook · links gefunden")),
        ("busy", lambda: bridge.set(partial="", vorschau="", listening=False, busy=True, status="Arbeitet · Schritt 4",
                                     action="Drückt Win + Shift + Right · Klickt")),
        ("toast", lambda: (bridge.set(busy=False, status="Bereit"),
                           bridge.toast.emit("Erledigt. Die Präsentation liegt jetzt rechts im Vollbild."))),
        ("dictation-long", lambda: (window.setProperty("toastText", ""), bridge.set(listening=True, level=.4, dictation=(
            "Also ich möchte, dass du mir hilfst, die Woche zu planen. Am Montag habe ich um neun den Termin mit "
            "dem Steuerberater, danach muss ich die Unterlagen für das Projekt in Münster fertig machen und "
            "an Jonas schicken. Dienstag ist der ganze Tag frei, da will ich an der Präsentation arbeiten, und "
            "am Mittwochabend ist das Training. Donnerstag kommen die Handwerker, da muss jemand zu Hause sein. "
            "Freitag würde ich gern früher Schluss machen und dann noch einkaufen, also Milch, Brot, Kaffee und "
            "etwas für das Wochenende. Und denk bitte daran, dass Mara am Samstag Geburtstag hat, dafür brauche ich "
            "noch ein Geschenk, vielleicht ein Buch oder Karten für das Konzert im Oktober")))),
        ("answer-md", lambda: (bridge.set(listening=False, level=0.0, dictation=""),
                               bridge.answer.emit(styled(
                                   "**Paint ist nicht aufgegangen.** Das Fenster vorne läuft mit *Admin-Rechten*, "
                                   "darum kommen meine Tasten nicht an.\n\n- Klick ein anderes Fenster an\n"
                                   "- Dann sag noch einmal `Paint öffnen`\n\nMehr dazu: [Hilfe](http://x) <img src=x>"),
                                   60000))),
        ("open", lambda: (window.setProperty("answerText", ""),
                          [bridge.messageAdded.emit(k, styled(t) if k == "agent" else t) for k, t in msgs],
                          bridge.set(forceOpen=True, cost="0,42 $ Sitzung"))),
        ("open-left", lambda: bridge.set(side="left")),
        ("nokey", lambda: bridge.set(forceOpen=False, hasKey=False, side="right")),
        # Schutzstufen (nur Anzeige: bridge.set statt setMode, damit keine Einstellung gespeichert wird)
        ("settings-sicher", lambda: (bridge.set(hasKey=True, forceOpen=True, mode="sicher"),
                                     window.setProperty("settingsOpen", True))),
        ("yolo-ask", lambda: window.setProperty("yoloAsk", True)),
        ("settings-yolo", lambda: (window.setProperty("yoloAsk", False), bridge.set(mode="yolo"))),
        ("yolo-open", lambda: window.setProperty("settingsOpen", False)),
        ("yolo-collapsed", lambda: bridge.set(forceOpen=False)),
        ("yolo-listen", lambda: bridge.set(listening=True, level=.5, status="Hört zu")),
        ("yolo-busy", lambda: bridge.set(listening=False, level=0.0, busy=True, status="Arbeitet · Schritt 3",
                                         action="Klickt „Senden“")),
        ("yolo-peek", lambda: bridge.set(action="Tippt „Hallo Felix“")),
        ("approval", lambda: bridge.set(mode="sicher", status="Wartet auf Freigabe", approval={
            "id": "shot", "title": "Freigabe: Senden", "subtitle": "Zuruf fragt vor dem Ausführen",
            "source": "modell", "hotkey": "Strg+Alt+Enter", "timeout": 120,
            "rows": [["Aktion", "Video „urlaub.mp4“ an Felix in WhatsApp senden"], ["Empfänger", "Felix"],
                     ["Datei", "urlaub.mp4"]]})),
        ("approval-hint", lambda: bridge.toast.emit("Freigeben geht nur mit Strg+Alt+Enter")),
        ("approval-klick", lambda: (window.setProperty("toastText", ""),
                                        bridge.set(busy=True, status="Wartet auf Freigabe", approval={
                                            "id": "shot2", "title": "Freigabe: Löschen", "source": "klick",
                                            "hotkey": "Strg+Alt+Enter", "timeout": 120,
                                            "rows": [["Aktion", "Klick auf „Endgültig löschen“"],
                                                     ["Fenster", "Outlook"]]}))),
        ("voll-peek", lambda: bridge.set(approval={}, mode="voll", status="Arbeitet · Schritt 2",
                                         action="Drückt Strg + Enter")),
        ("voll-open", lambda: bridge.set(busy=False, approval={}, status="Bereit", mode="voll", forceOpen=True)),
        ("settings-quit", lambda: (window.setProperty("settingsOpen", True),
                                   QTimer.singleShot(400, lambda: scroll_end(window, "settingsFlick")))),
    ]
    state = {"i": 0}

    def grab():
        name = steps[state["i"]][0]
        img = window.grabWindow()
        w, h = img.width(), img.height()
        bg = QImage(w + 160, h, QImage.Format_ARGB32)
        p = QPainter(bg)
        grad = QLinearGradient(0, 0, w, h)
        grad.setColorAt(0, QColor("#3B5BDB"))
        grad.setColorAt(.55, QColor("#C2D3F7"))
        grad.setColorAt(1, QColor("#F2E6D8"))
        p.fillRect(bg.rect(), grad)
        left = bridge._s["side"] == "left"
        p.drawImage(160 if not left else 0, 0, img)
        p.fillRect(0 if left else w + 160 - 3, 0, 3, h, QColor("#0B0B0C"))   # Bildschirmrahmen
        p.end()
        bg.save(str(folder / f"{state['i']:02d}-{name}.png"))
        state["i"] += 1
        if state["i"] >= len(steps):
            app.quit()
            return
        steps[state["i"]][1]()
        QTimer.singleShot(1400, grab)

    steps[0][1]()
    QTimer.singleShot(1500, grab)


def main():
    os.environ["ZURUF_LIVE"] = "1"
    os.environ["ZURUF_KEY_SOURCE"] = "windows"
    os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Basic")
    app = QGuiApplication(sys.argv)
    app.setApplicationName("Zuruf Live")
    bridge = Bridge()
    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty("bridge", bridge)
    engine.load(QUrl.fromLocalFile(str(HERE / "ui" / "Island.qml")))
    if not engine.rootObjects():
        sys.exit("Island.qml konnte nicht geladen werden")
    window = engine.rootObjects()[0]
    bridge.window = window
    if "--shots" not in sys.argv:       # Design-Prüfung: kein Overlay auf dem echten Bildschirm
        try:
            bridge.overlay = overlay_proc.start_process(sys.executable, os.environ)
        except OSError:
            bridge.overlay = None
        bridge.report("mode", bridge._s["mode"])   # YOLO-Marke in der Turn-Pille
    place(window, bridge._s["side"])
    exclude_from_capture(window)
    def replace(*_):
        place(window, bridge._s["side"])

    def watch(screen):
        screen.geometryChanged.connect(replace)
        screen.availableGeometryChanged.connect(replace)

    for screen in app.screens():
        watch(screen)
    app.screenAdded.connect(lambda s: (watch(s), replace()))
    app.screenRemoved.connect(replace)
    if "--shots" in sys.argv:
        shots(app, bridge, window, sys.argv[sys.argv.index("--shots") + 1])
        return app.exec()
    threading.Thread(target=ctrl_alt_tap, args=(bridge.events, bridge.keys), daemon=True).start()
    bridge.start_engine()
    timer = QTimer()
    timer.timeout.connect(bridge.pump)
    timer.start(30)

    def shutdown():
        if bridge.engine:
            bridge.engine.stop()
            bridge.engine.close()
        if bridge.overlay is not None:
            try:
                bridge.overlay.stdin.close()     # Overlay-Prozess endet mit der Insel
            except OSError:
                pass
    app.aboutToQuit.connect(shutdown)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
