"""Overlay über allen Bildschirmen: Agenten-Cursor, Markierungen (Rahmen, Pfeile, Text,
Spotlight), die kompakte Turn-Anzeige oben und darunter die Freigabe-Karte.

Ein durchsichtiges Fenster je Bildschirm (Qt gibt jedem Fenster genau eine Skalierung).
Alle Fenster sind klickdurchlässig, nehmen keinen Fokus und sind für Bildschirmaufnahmen
unsichtbar (das Modell sieht sie nicht). Ist nichts zu zeigen, sind sie versteckt.

Koordinaten kommen immer in physischen Pixeln des virtuellen Desktops (wie von Zuruf.exe).
Qt behält auf Windows die echte linke obere Ecke jedes Bildschirms, nur die Größe ist
skaliert: lokal = (physisch - Ecke) / Skalierung.
"""
import ctypes
import time
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import QObject, Property, QTimer, QUrl, Signal, Slot, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickView

HERE = Path(__file__).resolve().parent
WDA_EXCLUDEFROMCAPTURE = 0x11
MARK_LIFETIME = 180          # s: Markierungen verschwinden spätestens dann
VK_LBUTTON, VK_RBUTTON = 0x01, 0x02


def exclude_from_capture(window):
    ctypes.windll.user32.SetWindowDisplayAffinity(int(window.winId()), WDA_EXCLUDEFROMCAPTURE)


def never_activate(window):
    """WS_EX_NOACTIVATE: Windows gibt dem Overlay nie den Fokus (Qt setzt das nicht selbst)."""
    h = int(window.winId())
    ctypes.windll.user32.SetWindowLongW(h, -20, ctypes.windll.user32.GetWindowLongW(h, -20) | 0x08000000)


def cursor_pos():
    p = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def native_origin(screen):
    """Echte linke obere Ecke (physische Pixel). Qt 6 behält sie auf Windows bei."""
    g = screen.geometry()
    return g.x(), g.y()


def bottom_inset(screen):
    """Höhe der Taskleiste unten (logische Pixel): die Freigabe-Karte liegt unten darüber."""
    g, a = screen.geometry(), screen.availableGeometry()
    return max(0, (g.y() + g.height()) - (a.y() + a.height()))


def on_screen(screens, px, py):
    """Liegt der physische Punkt auf irgendeinem Bildschirm?"""
    for s in screens:
        ox, oy = native_origin(s)
        g, dpr = s.geometry(), s.devicePixelRatio()
        if ox <= px < ox + g.width() * dpr and oy <= py < oy + g.height() * dpr:
            return True
    return False


class Overlay(QObject):
    pointer = Signal("QVariantMap")          # Agenten-Cursor: Ziel, Klick, Ziehen
    previewFrame = Signal(int)              # erster gezeichneter Vorschau-Cursor, ms ab Sprachbeginn
    changed = Signal()
    _post = Signal(str, "QVariant")          # aus dem Engine-Thread in den GUI-Thread

    def __init__(self, app):
        super().__init__()
        self.app = app
        self._marks, self._turns, self._busy = [], 0, False
        self._pill, self._pillText, self._rect = False, "", [0, 0, 0, 0]
        self._cursorAlive = False
        self._preview = False
        self._previewStart = None
        self._approval, self._mode = {}, "sicher"   # offene Freigabe-Karte, Schutzstufe
        self.views = []
        self.watched = set()
        self.marks_until = 0.0
        self.mouse_was_down = False
        self._post.connect(self._apply)
        self.idle = QTimer(self, singleShot=True, interval=1600, timeout=self._cursor_rest)
        self.hold = QTimer(self, singleShot=True, interval=2600, timeout=self._pill_off)
        self.hide_later = QTimer(self, singleShot=True, interval=600, timeout=self._hide_if_idle)
        self.watch = QTimer(self, interval=40, timeout=self._watch_user)
        self.watch.start()
        self.build()
        app.screenAdded.connect(lambda *_: self.build())
        app.screenRemoved.connect(lambda *_: self.build())

    # ---------- Fenster ----------
    def build(self):
        for v in self.views:
            v.close()
            v.deleteLater()
        self.views = []
        for screen in self.app.screens():
            ox, oy = native_origin(screen)
            v = QQuickView()
            v.setFlags(Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint | Qt.WindowTransparentForInput
                       | Qt.WindowDoesNotAcceptFocus | Qt.NoDropShadowWindowHint)
            v.setColor(Qt.transparent)
            v.setScreen(screen)
            v.setGeometry(screen.geometry())
            v.setResizeMode(QQuickView.SizeRootObjectToView)
            v.setInitialProperties({"ov": self, "originX": ox, "originY": oy, "dpr": screen.devicePixelRatio(),
                                    "bottomInset": bottom_inset(screen)})
            v.setSource(QUrl.fromLocalFile(str(HERE / "ui" / "Overlay.qml")))
            v.frameSwapped.connect(self._frame)
            if screen not in self.watched:          # nur einmal je Bildschirm verbinden
                self.watched.add(screen)
                screen.geometryChanged.connect(lambda *_: self.build())
                screen.availableGeometryChanged.connect(self._insets)
            self.views.append(v)
        if self.needed():
            self.show()

    @Slot()
    def _frame(self):
        if self._previewStart is None:
            return
        root = self.sender().rootObject()
        if root and root.property("cursorInFrame"):
            start, self._previewStart = self._previewStart, None
            self.previewFrame.emit(round((time.monotonic() - start) * 1000))

    def _insets(self, *_):
        for v in self.views:
            if v.rootObject() is not None:
                v.rootObject().setProperty("bottomInset", bottom_inset(v.screen()))

    def show(self):
        self.hide_later.stop()
        for v in self.views:
            if not v.isVisible():
                never_activate(v)
                v.show()
                exclude_from_capture(v)

    def _hide_if_idle(self):
        if not self.needed():
            for v in self.views:
                v.hide()

    def needed(self):
        return self._busy or self._cursorAlive or self._pill or bool(self._marks) or bool(self._approval)

    def _update_visibility(self):
        if self.needed():
            self.show()
        else:
            self.hide_later.start()              # erst ausblenden lassen, dann verstecken

    # ---------- von außen (beliebiger Thread) ----------
    def post(self, kind, value=None):
        self._post.emit(kind, value)

    @Slot(str, "QVariant")
    def _apply(self, kind, value):
        if kind == "pointer":
            ev = dict(value)
            self._previewStart = None
            if ev.get("kind") == "zurueck":
                if self._preview:
                    self._preview = False
                    self._cursor_rest()
                return
            self._preview = bool(ev.get("vorschau"))
            ev["cx"], ev["cy"] = cursor_pos()     # Start, falls der Agenten-Cursor gerade ruht
            ev["t"] = time.perf_counter() * 1000
            self._cursorAlive = True
            self.idle.stop()
            self.show()
            self.pointer.emit(ev)
            self.changed.emit()
            if self._preview:
                self._previewStart = ev.get("start") or None
                self.idle.start()  # auch bei Verbindungsabbruch nicht auf dem Ziel stehen bleiben
        elif kind == "busy":
            self._busy = bool(value)
            if self._busy:
                self.hold.stop()
                self._turns, self._pillText, self._pill = 0, "Schaut hin …", True
                self.set_marks([])
            else:
                self.idle.start()
                self.hold.start()
            self.changed.emit()
            self._update_visibility()
        elif kind == "turn":
            self._turns = int(value)
            self.changed.emit()
        elif kind == "action":
            self._pillText = str(value)
            self.changed.emit()
        elif kind == "view":
            self._rect = [int(v) for v in value]
            self.changed.emit()
        elif kind == "marks":
            v = dict(value)
            marks = [] if v.get("clear") else list(self._marks)
            self.set_marks((marks + list(v.get("marks") or []))[-12:])
        elif kind == "clear":
            self.set_marks([])
        elif kind == "approval":
            self._approval = dict(value) if value else {}
            r = self._rect
            if self._approval and r[2] > 0 and not on_screen(self.app.screens(), r[0] + r[2] // 2, r[1] + 4):
                self._rect = [0, 0, 0, 0]            # Bildschirm weg: Karte auf dem Hauptbildschirm zeigen
            self.changed.emit()
            self._update_visibility()
        elif kind == "mode":
            self._mode = str(value)
            self.changed.emit()

    def set_marks(self, marks):
        for i, m in enumerate(marks):
            m.setdefault("id", f"{time.perf_counter_ns()}-{i}")
        self._marks = marks
        self.marks_until = time.monotonic() + MARK_LIFETIME
        self.changed.emit()
        self._update_visibility()

    def _cursor_rest(self):
        if not self._busy:
            self._previewStart = None
            self._cursorAlive = False
            self.changed.emit()
            self._update_visibility()

    def _pill_off(self):
        if not self._busy:
            self._pill = False
            self.changed.emit()
            self._update_visibility()

    def _watch_user(self):
        """Hinweise sind für den Nutzer: sein nächster Klick (nicht der des Agenten) räumt sie ab.
        Nur Abfrage des Tastenzustands, kein Hook: echte Eingaben werden nie verzögert."""
        if not self._marks or self._busy:
            self.mouse_was_down = False
            return
        down = any(ctypes.windll.user32.GetAsyncKeyState(k) & 0x8000 for k in (VK_LBUTTON, VK_RBUTTON))
        if (self.mouse_was_down and not down) or time.monotonic() > self.marks_until:
            self.set_marks([])
        self.mouse_was_down = down

    def _get(name):
        return lambda self: getattr(self, "_" + name)

    marks = Property("QVariantList", _get("marks"), notify=changed)
    turns = Property(int, _get("turns"), notify=changed)
    busy = Property(bool, _get("busy"), notify=changed)
    pill = Property(bool, _get("pill"), notify=changed)
    pillText = Property(str, _get("pillText"), notify=changed)
    rect = Property("QVariantList", _get("rect"), notify=changed)
    cursorAlive = Property(bool, _get("cursorAlive"), notify=changed)
    approval = Property("QVariantMap", _get("approval"), notify=changed)
    mode = Property(str, _get("mode"), notify=changed)


# ---------- Prüfungen ohne Modell ----------
def demo(app, ov, measure=True, seconds=6.0, shots=None):
    """Spielt Zeigerbewegungen und Markierungen ab und misst die echte Bildrate je Fenster
    (frameSwapped). Keine Eingabe an Windows, kein Modell."""
    import math
    import statistics
    s = app.primaryScreen()
    ox, oy = native_origin(s)
    W, H = int(s.geometry().width() * s.devicePixelRatio()), int(s.geometry().height() * s.devicePixelRatio())
    ov.post("busy", True)
    ov.post("view", [ox, oy, W, H])
    focus = {"ours": False}
    ours = lambda: {int(v.winId()) for v in ov.views}
    spy = QTimer(interval=15, timeout=lambda: focus.__setitem__("ours", focus["ours"] or ctypes.windll.user32.GetForegroundWindow() in ours()))
    spy.start()
    import os as _os
    cpu0 = time.process_time()
    stamps = {id(v): [] for v in ov.views}
    for v in ov.views:
        v.frameSwapped.connect(lambda v=v: stamps[id(v)].append(time.perf_counter()))
    targets = [(0.2, 0.3), (0.72, 0.22), (0.55, 0.7), (0.15, 0.8), (0.85, 0.75), (0.4, 0.15), (0.62, 0.5)]
    step = {"i": 0}

    def tick():
        i = step["i"]
        step["i"] += 1
        fx, fy = targets[i % len(targets)]
        x, y = ox + int(W * fx), oy + int(H * fy)
        ov.post("turn", i + 1)
        ov.post("action", ["Klickt", "Tippt „Max Mustermann“", "Drückt Ctrl + L", "Scrollt"][i % 4])
        ov.post("pointer", {"kind": "move", "x": x, "y": y, "ms": 300})
        QTimer.singleShot(310, lambda: ov.post("pointer", {"kind": "double" if i % 3 == 2 else "click"}))
        if i == 2:
            ov.post("marks", {"clear": True, "marks": [
                {"kind": "box", "x": ox + int(W * .70), "y": oy + int(H * .19), "w": int(W * .06), "h": int(H * .05),
                 "label": "Hier: Neuer Kontakt"},
                {"kind": "arrow", "x": ox + int(W * .52), "y": oy + int(H * .66), "label": "Dann speichern"}]})
    timer = QTimer(interval=520, timeout=tick)
    timer.start()
    tick()
    if shots:
        Path(shots).mkdir(parents=True, exist_ok=True)
        for k, at in enumerate((700, 1250, 2300)):
            QTimer.singleShot(at, lambda k=k: ov.views[0].grabWindow().save(str(Path(shots) / f"ov{k}.png")))
    result = {}

    def finish():
        timer.stop()
        for v in ov.views:
            ts = stamps[id(v)][5:]
            if len(ts) < 3:
                result[v.screen().name()] = "keine Bilder"
                continue
            d = [(b - a) * 1000 for a, b in zip(ts, ts[1:])]
            result[v.screen().name()] = (f"{len(ts) / (ts[-1] - ts[0]):.1f} FPS, Median {statistics.median(d):.1f} ms, "
                                         f"p95 {sorted(d)[int(len(d) * .95)]:.1f} ms, über 25 ms: {sum(x > 25 for x in d)}")
        result["Overlay hatte je den Fokus"] = focus["ours"]
        result["CPU-Last (ein Kern)"] = f"{(time.process_time() - cpu0) / seconds:.0%}"
        result["Grafik"] = _os.environ.get("QT_QUICK_BACKEND") or _os.environ.get("QSG_RHI_BACKEND") or "Qt-Standard (Direct3D 11)"
        ov.post("busy", False)
        ov.post("clear")
        QTimer.singleShot(900, app.quit)
    QTimer.singleShot(int(seconds * 1000), finish)
    return result


def _fake_thumb(w=480, h=270):
    """Ausschnitt eines erfundenen Chatfensters als base64-JPEG (wie card["thumb"] von der Engine)."""
    import base64
    import io
    from PIL import Image, ImageDraw, ImageFont
    def font(size, bold=False):
        try:
            return ImageFont.truetype("segoeuib.ttf" if bold else "segoeui.ttf", size)
        except OSError:
            return ImageFont.load_default()
    im = Image.new("RGB", (w, h), (239, 234, 226))
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, w, 44), fill=(32, 44, 51))
    d.ellipse((12, 8, 40, 36), fill=(120, 170, 150))
    d.text((50, 11), "Felix", fill=(240, 240, 240), font=font(17, True))
    d.rounded_rectangle((200, 62, w - 16, 104), 8, fill=(217, 253, 211))
    d.text((212, 72), "Hier das Video vom Urlaub", fill=(30, 30, 30), font=font(15))
    d.rounded_rectangle((16, 128, 300, 196), 10, fill=(255, 255, 255))
    d.rounded_rectangle((26, 138, 86, 186), 6, fill=(70, 90, 110))
    d.polygon([(48, 150), (48, 174), (68, 162)], fill=(255, 255, 255))
    d.text((98, 142), "urlaub.mp4", fill=(30, 30, 30), font=font(16, True))
    d.text((98, 164), "Video · 24 MB", fill=(110, 110, 110), font=font(13))
    d.rounded_rectangle((16, 214, w - 80, 254), 20, fill=(255, 255, 255))
    d.text((34, 223), "Nachricht", fill=(150, 150, 150), font=font(15))
    d.ellipse((w - 66, 210, w - 18, 258), fill=(0, 168, 132))
    d.polygon([(w - 52, 222), (w - 52, 246), (w - 28, 234)], fill=(255, 255, 255))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80)
    return base64.b64encode(buf.getvalue()).decode()


def card_shots(app, ov, folder):
    """Freigabe-Karte (mit Bildausschnitt, Zielpunkt, oben/unten, Hinweis „Bild: Stand vor …“, Laptop
    1366 × 768 mit Ziel in der Mitte / unten / neben der Karte), Turn-Pille (wartet, YOLO, Voll) als PNG,
    ohne Modell. Design-Prüfung:
    QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software python overlay.py --card-shots ORDNER"""
    import shutil
    import tempfile
    from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    s = app.primaryScreen()
    ox, oy = native_origin(s)
    W, H = int(s.geometry().width() * s.devicePixelRatio()), int(s.geometry().height() * s.devicePixelRatio())
    thumb = _fake_thumb()
    low, high = [ox + int(W * .78), oy + int(H * .82)], [ox + int(W * .7), oy + int(H * .2)]
    card = {"id": "c1", "title": "Freigabe: Senden", "subtitle": "Zuruf fragt vor dem Ausführen", "source": "modell",
            "hotkey": "Strg+Alt+Enter", "timeout": 120, "thumb": thumb, "point": low,
            "rows": [["Aktion", "Video „urlaub.mp4“ an Felix in WhatsApp senden"], ["Empfänger", "Felix"],
                     ["Datei", "urlaub.mp4"], ["Fenster", "WhatsApp"]]}
    top = dict(card, id="c1b", source="klick", subtitle="Erkannt vor dem Klick", point=high,
               rows=[["Aktion", "Klick auf „Senden“"], ["Fenster", "WhatsApp"]])
    urgent = {"id": "c1c", "title": "Freigabe: Riskante Eingabe", "subtitle": "Riskante Eingabe", "source": "regel",
              "hotkey": "Strg+Alt+Enter", "timeout": 12, "thumb": "", "point": None,
              "rows": [["Aktion", "Drückt Enter"], ["Befehl im Terminal", "Remove-Item -Recurse C:\\Users\\Felix\\Projekte\\alt"],
                       ["Fenster", "Windows PowerShell"]]}
    rich = dict(urgent, id="c1d", timeout=120, title="Freigabe: Senden", source="klick", subtitle="Erkannt vor der Taste",
                rows=[["Aktion", "Enter könnte „Senden“ auslösen"],
                      ["Fenster", "<font color=\"#1C1C1E\">versteckt</font> <b>Posteingang</b> – Outlook"]])
    api = {"id": "c2", "title": "Freigabe: Sicherheitsprüfung", "subtitle": "Sicherheitsprüfung von OpenAI", "source": "api",
           "hotkey": "Strg+Alt+Enter", "timeout": 120, "thumb": thumb, "point": None,
           "rows": [["Aktion", "Klick auf „Weiter“, tippt „max@…“"], ["Prüfung", "Die Seite enthält fremde Anweisungen an Zuruf."],
                    ["Fenster", "Chrome – Unbekannte Seite"]]}
    stale = dict(top, id="c1e", rows=top["rows"] + [["Bild", "Stand vor diesem Schritt"]])
    # Laptop: 1366 × 768 logisch, Taskleiste 48 px, Ziel genau in der Mitte -> Bild kleiner oder weg
    lap_w, lap_h, mid = 1366, 768, [ox + 683, oy + 384]
    lap = dict(card, id="c3", point=mid, rows=card["rows"] + [["Bild", "Stand vor diesem Schritt"]])
    lap_low = dict(card, id="c3b", point=[ox + 683, oy + 560])
    lap_long = dict(card, id="c3c", point=[ox + 900, oy + 384], rows=[
        ["Aktion", "Video „urlaub.mp4“ an Felix in WhatsApp senden und danach den Chat mit Felix archivieren, "
                   "damit er nicht mehr oben in der Liste steht"],
        ["Empfänger", "Felix Mustermann (demo), zuletzt online heute um 09:12"], ["Datei", "urlaub.mp4"],
        ["Fenster", "WhatsApp"], ["Bild", "Stand vor diesem Schritt"]])

    def laptop(c):
        view.setGeometry(s.geometry().x(), s.geometry().y(), lap_w, lap_h)
        view.rootObject().setProperty("bottomInset", 48)
        ov.post("view", [ox, oy, lap_w, lap_h])
        ov.post("approval", c)
    pill_crop = (max(0, W // 2 - 300), 0, min(600, W), 60)
    # (Name, Aktion, Ausschnitt oder None = ganzer Bildschirm, Zielpunkt im Hintergrund)
    steps = [("card-ziel-unten", lambda: (ov.post("mode", "sicher"), ov.post("approval", card)), None, low),
             ("pill-wartet", lambda: None, pill_crop, None),
             ("card-ziel-oben", lambda: ov.post("approval", top), None, high),
             ("card-countdown-regel", lambda: ov.post("approval", urgent), None, None),
             ("card-plaintext", lambda: ov.post("approval", rich), None, None),
             ("pill-yolo", lambda: (ov.post("approval", None), ov.post("mode", "yolo")), pill_crop, None),
             ("card-api-yolo", lambda: ov.post("approval", api), None, None),
             ("pill-voll", lambda: (ov.post("approval", None), ov.post("mode", "voll")), pill_crop, None),
             ("card-bild-alt", lambda: (ov.post("mode", "sicher"), ov.post("approval", stale)), None, high),
             ("card-laptop-mitte", lambda: laptop(lap), None, mid),
             ("card-laptop-unten", lambda: laptop(lap_low), None, lap_low["point"]),
             ("card-laptop-neben", lambda: laptop(lap_long), None, lap_long["point"])]
    ov.post("busy", True)
    ov.post("view", [ox, oy, W, H])
    ov.post("turn", 7)
    ov.post("action", "Klickt „Senden“")
    state = {"i": 0}

    def backdrop(size, point):
        bg = QImage(size, QImage.Format_ARGB32)
        p = QPainter(bg)
        grad = QLinearGradient(0, 0, bg.width(), bg.height())   # heller Bereich oben links, dunkler unten rechts
        grad.setColorAt(0, QColor("#F4F5F7"))
        grad.setColorAt(.5, QColor("#C9D3E6"))
        grad.setColorAt(1, QColor("#2B2F3A"))
        p.fillRect(bg.rect(), grad)
        if point:                                                # erfundener „Senden“-Knopf am Zielpunkt
            x, y = int((point[0] - ox) / s.devicePixelRatio()), int((point[1] - oy) / s.devicePixelRatio())
            p.setRenderHint(QPainter.Antialiasing)
            p.setBrush(QColor("#00A884"))
            p.setPen(QColor("#00A884"))
            p.drawRoundedRect(x - 38, y - 15, 76, 30, 15, 15)
            p.setPen(QColor("white"))
            f = QFont("Segoe UI Variable")
            f.setPixelSize(13)
            p.setFont(f)
            p.drawText(x - 38, y - 15, 76, 30, 0x84, "Senden")   # AlignCenter
        p.end()
        return bg

    # Der Abzug eines Fensters ist nicht durchsichtig: der Hintergrund liegt darum als Bild IN der Szene.
    view = ov.views[0]
    tmp = Path(tempfile.mkdtemp())
    comp = QQmlComponent(view.engine())
    comp.setData(b"import QtQuick\nImage { z: -100; cache: false }", QUrl())
    wall = comp.create()
    QQmlEngine.setObjectOwnership(wall, QQmlEngine.CppOwnership)
    state["keep"] = (comp, wall)
    wall.setParentItem(view.rootObject())
    wall.setProperty("width", view.width())
    wall.setProperty("height", view.height())

    def next_step():
        try:
            step()
        except Exception:
            app.quit()
            raise

    def step():
        if state["i"] > 0:
            name, _, crop, _ = steps[state["i"] - 1]
            img = view.grabWindow()
            if crop:
                img = img.copy(*crop)
            img.save(str(folder / f"{state['i'] - 1:02d}-{name}.png"))
        if state["i"] >= len(steps):
            wall.deleteLater()
            shutil.rmtree(tmp, ignore_errors=True)
            app.quit()
            return
        name, act, _, point = steps[state["i"]]
        act()                                        # zuerst: ein Schritt darf die Fenstergröße ändern
        bg = backdrop(view.size(), point)
        bg.save(str(tmp / f"{name}.png"))
        wall.setProperty("source", QUrl.fromLocalFile(str(tmp / f"{name}.png")))
        wall.setProperty("width", view.width())
        wall.setProperty("height", view.height())
        state["i"] += 1
        QTimer.singleShot(900, next_step)
    QTimer.singleShot(300, next_step)


def parse_line(raw):
    """Eine Zeile vom Panel (UTF-8-Bytes) -> (kind, value). Kaputte Bytes werden ersetzt statt zu werfen."""
    import json
    kind, value = json.loads(raw.decode("utf-8", "replace"))
    return str(kind), value


def serve():
    """Eigener Prozess (von panel.py gestartet): liest Ereignisse als JSON-Zeilen von stdin.
    Endet, wenn die Insel endet (stdin zu)."""
    import sys
    import threading
    app = QGuiApplication(sys.argv)
    ov = Overlay(app)

    def note_frame(ms):
        # Nur die Latenz, keine Fenster, Positionen oder Texte. Nicht mit echter Eingabe verwechseln.
        import os
        folder = Path(os.environ.get("ZURUF_RESULTS", HERE.parent / "build" / "live")) / "desktop"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            with (folder / f"overlay-{time.strftime('%Y-%m-%d')}.jsonl").open("a", encoding="utf-8") as f:
                f.write('{"t":"' + time.strftime("%H:%M:%S") + '","start_to_preview_frame_ms":' + str(ms) + '}\n')
        except OSError:
            pass

    ov.previewFrame.connect(note_frame)

    def read():
        # binär lesen: das Panel schreibt UTF-8, egal welche Kodierung Windows hier einstellt
        for raw in sys.stdin.buffer:
            try:                                    # eine schlechte Zeile darf das Lesen nie beenden
                ov.post(*parse_line(raw))
            except Exception:
                continue
        ov.post("quit")
    ov._post.connect(lambda kind, _v: app.quit() if kind == "quit" else None)
    threading.Thread(target=read, daemon=True).start()
    sys.exit(app.exec())


def start_process(python, env):
    """Startet das Overlay. Software-Rendering, gemessen auf diesem PC: Direct3D-Fenster im
    Hintergrund laufen nur mit 30 FPS, OpenGL mit Durchsichtigkeit wird schwarz; Software
    zeichnet nur die geänderten Bereiche, über 60 FPS bei ~20 % eines Kerns."""
    import subprocess
    env = {**env, "QT_QUICK_BACKEND": "software", "PYTHONUTF8": "1"}
    frozen = getattr(__import__("sys"), "frozen", False)      # Paket-exe: sich selbst mit --serve starten
    cmd = [python, "--serve"] if frozen else [python, "-B", str(HERE / "overlay.py"), "--serve"]
    return subprocess.Popen(cmd, stdin=subprocess.PIPE,
                            env=env, cwd=str(HERE), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


if __name__ == "__main__" and "--serve" in __import__("sys").argv:
    serve()
elif __name__ == "__main__" and "--card-shots" in __import__("sys").argv:
    import sys
    app = QGuiApplication(sys.argv)
    ov = Overlay(app)
    card_shots(app, ov, sys.argv[sys.argv.index("--card-shots") + 1])
    app.exec()
elif __name__ == "__main__":
    import sys
    app = QGuiApplication(sys.argv)
    ov = Overlay(app)
    fg_before = ctypes.windll.user32.GetForegroundWindow()
    res = demo(app, ov, shots=sys.argv[1] if len(sys.argv) > 1 else None)
    app.exec()
    print("Vordergrundfenster unverändert:", fg_before == ctypes.windll.user32.GetForegroundWindow())
    for k, v in res.items():
        print(k, ":", v)
