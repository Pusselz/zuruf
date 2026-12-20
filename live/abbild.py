"""Flüchtiges Desktop-Abbild: welche Fenster offen sind, wo sie stehen und welche Tabs sie zeigen.

Wozu: Zuruf soll ohne Bild wissen, ob ein Programm schon offen ist („öffne Paint“ → Paint ist schon
offen, Bildschirm 2, minimiert), statt es ein zweites Mal zu starten. Abfragen lesen nur Arbeitsspeicher
(keine Systemaufrufe zur Abfragezeit; Ziel im Mittel < 20 µs).

Aufbau:
  Ereignis-Thread: SetWinEventHook (WINEVENT_OUTOFCONTEXT) + eigene Nachrichtenschleife. Beim Start
    einmal EnumWindows, danach nur Ereignisse (erzeugt/zerstört/gezeigt/versteckt/umbenannt/vorne/
    minimiert/Verschieben beendet/verdeckt). Verschieben wird entprellt. Kein systemweites LOCATIONCHANGE:
    das kommt auch für jede Mausbewegung und jedes Caret (gemessen 16-46 µs je Python-Rückruf, 2-3 % eines
    Kerns bei schneller Maus). Stattdessen: Ende von Ziehen/Größe ändern, Vordergrundfenster einmal pro
    Sekunde nachlesen (Win+Umschalt+Pfeil), alle 30 s ein Abgleich für alles andere.
  Tab-Aufseher + Tab-Arbeiter: lesen per UI Automation die TabItem-Namen eines Fensters (nur lesen,
    eigenes COM-Apartment, niedrige Priorität). Anlass: neues Fenster, Vordergrundwechsel, Titelwechsel
    des Vordergrundfensters; höchstens alle 2 s pro Fenster, bei unveränderten Tabs doppelt so selten
    (bis 64 s), langsame Programme seltener. Das Lesen belegt kurz den UI-Thread des Zielprogramms
    (gemessen bis 230 ms): das Vordergrundfenster wird darum erst gelesen, wenn es seit 1 s vorne ist und
    seit 1 s keine Eingabe kam. Harte Frist 400 ms: wer länger braucht, wird aufgegeben und sein Programm
    10 min übersprungen (danach doppelt so lange, höchstens 4 h). Eine aufgegebene UIA-Abfrage lässt sich
    nicht abbrechen; ihr Thread läuft im Hintergrund zu Ende (gemessen: ein Fenster ~8 s, ~5 % eines
    Kerns), darum die lange Sperre, und solange er läuft, wird sein Programm nicht wieder gefragt.
    Hängende Fenster (IsHungAppWindow) werden nie gefragt.
  Jede Änderung veröffentlicht einen neuen, unveränderlichen Stand (Kopie beim Schreiben). Leser nehmen
    den aktuellen Stand ohne Sperre.

Allgemein für jedes Programm (D6): keine App-Namen, keine Sonderfälle. Nur lesende Windows-APIs: kein
Fokus, keine Eingabe, kein Verschieben, keine Nachrichten an fremde Fenster, keine Zwischenablage.
Datenschutz: Titel und Tab-Namen bleiben im Speicher, nichts davon wird geloggt oder gespeichert
(auch nicht im repr der Einträge).
"""
import ctypes
import os
import queue
import re
import sys
import threading
import time
import unicodedata
from bisect import bisect_right
from collections import namedtuple
from ctypes import wintypes as W
from dataclasses import dataclass, field

UHR = time.perf_counter               # gleiche Uhr wie openai_live.CLOCK

# WinEvent-Konstanten
VORNE = 0x0003                        # EVENT_SYSTEM_FOREGROUND
MIN_START, MIN_ENDE = 0x0016, 0x0017  # EVENT_SYSTEM_MINIMIZESTART/END
ERZEUGT, ZERSTOERT, GEZEIGT, VERSTECKT = 0x8000, 0x8001, 0x8002, 0x8003
VERSCHOBEN = 0x000B                   # EVENT_SYSTEM_MOVESIZEEND: Ziehen oder Größe ändern beendet
UMBENANNT = 0x800C                    # EVENT_OBJECT_NAMECHANGE
VERDECKT, AUFGEDECKT = 0x8017, 0x8018    # EVENT_OBJECT_CLOAKED / UNCLOAKED (DWM)
_HAKEN = [(VORNE, VORNE), (VERSCHOBEN, VERSCHOBEN), (MIN_START, MIN_ENDE), (ERZEUGT, VERSTECKT), (UMBENANNT, UMBENANNT),
          (VERDECKT, AUFGEDECKT)]

# Was eine Quelle über ein Fenster liefert (echte Quelle: Win32, Testquelle: Wörterbuch).
Info = namedtuple("Info", "pid titel sichtbar besitzer minimiert rect verdeckt werkzeug", defaults=(False,))


@dataclass(frozen=True, slots=True)
class Fenster:
    """Ein Top-Level-Fenster. Unveränderlich; ein neuer Stand bringt neue Einträge."""
    hwnd: int
    pid: int
    programm: str                     # Programmdatei, z. B. "chrome.exe" ("?" ohne Zugriff)
    titel: str = field(repr=False)
    sichtbar: bool = True
    minimiert: bool = False
    vorne: bool = False               # Vordergrundfenster (bei Dialogen: sein Hauptfenster)
    monitor: int | None = None        # 1 = Hauptbildschirm, Reihenfolge wie Zuruf.exe (Monitors.swift);
    #                                   minimiert: Bildschirm, auf dem es wiederhergestellt wird
    z: int = 0                        # 0 = oben (grob: Vordergrund und neue Fenster rücken nach oben)
    zuletzt_aktiv: float = 0.0        # UHR-Zeit des letzten Vordergrunds, 0 = nie gesehen
    start: float = 0.0                # Startzeit des Prozesses (s seit 1601) gegen hwnd-Wiederverwendung
    rect: tuple = (0, 0, 0, 0)        # links, oben, rechts, unten (physische Pixel); minimiert: Normallage
    verdeckt: bool = False            # von DWM verborgen (anderer virtueller Desktop, Geisterfenster)
    werkzeug: bool = False            # Werkzeugfenster ohne Taskleisten-Knopf (WS_EX_TOOLWINDOW)
    tabs: tuple = field(default=(), repr=False)          # TabItem-Namen (UI Automation)
    tab_aktiv: str | None = field(default=None, repr=False)
    tabs_zeit: float = 0.0            # UHR-Zeit des letzten Tab-Lesens, 0 = nie


class Treffer(namedtuple("Treffer", "fenster punkte feld tab")):
    """Ein Suchtreffer (unveränderlich). punkte: 100 = Programmname genau … 25 = unscharf;
    feld: "programm" | "titel" | "tab" | "unscharf"; tab: passender Tab-Name bei feld == "tab"."""
    __slots__ = ()

    def __repr__(self):                # ohne Tab-Namen (Datenschutz)
        return f"Treffer(hwnd={self.fenster.hwnd}, punkte={self.punkte}, feld={self.feld!r})"


# ---------- Normalisieren und Suchen (nur Speicher) ----------
_UML = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss",
                      **{chr(c): " " for c in range(128) if not chr(c).isalnum()}})
_TRENNER = re.compile(r"\s[-–—|]\s")  # „Dokument - Programm“: übliche Titelform unter Windows


def norm(text):
    """Kleinbuchstaben, Umlaute ausgeschrieben, Akzente weg, alles außer a-z/0-9 als Leerzeichen."""
    s = str(text or "").lower().translate(_UML)
    if not s.isascii():                # Akzente weg, andere Zeichen (–, Emoji) als Leerzeichen
        s = "".join(c if c.isascii() and c.isalnum() else "" if unicodedata.combining(c) else " "
                    for c in unicodedata.normalize("NFKD", s))
    return " ".join(s.split())


def programm_wort(programm):
    p = str(programm or "")
    return norm(p[:-4] if p.lower().endswith(".exe") else p)


# Feldarten im Suchindex und Punkte je Trefferart: (genau, Wort, Wortanfang, im Wort)
_PROG, _TITEL, _TITEL_ENDE, _TAB, _TAB_ENDE = range(5)
_PUNKTE = {_PROG: (100, 95, 90, 85), _TITEL: (80, 70, 60, 50), _TITEL_ENDE: (80, 70, 60, 50),
           _TAB: (75, 65, 55, 45), _TAB_ENDE: (75, 65, 55, 45)}
_FELD = {_PROG: "programm", _TITEL: "titel", _TITEL_ENDE: "titel", _TAB: "tab", _TAB_ENDE: "tab"}
CACHE = True                         # Test schaltet ab, um ungecachte Abfragen zu messen


def _abstand(a, b, k):
    """Levenshtein-Abstand, abgebrochen sobald > k."""
    if abs(len(a) - len(b)) > k:
        return k + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        lo = i
        for j, cb in enumerate(b, 1):
            v = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            cur.append(v)
            if v < lo:
                lo = v
        if lo > k:
            return k + 1
        prev = cur
    return prev[-1]


def _loeschungen(w, k):
    """Alle Wörter, die aus w durch bis zu k gelöschte Zeichen entstehen (SymSpell): Levenshtein <= k
    heißt, beide Seiten haben eine gemeinsame Löschvariante."""
    out = front = {w}
    for _ in range(k):
        front = {x[:i] + x[i + 1:] for x in front for i in range(len(x))}
        out = out | front
    return out


_TITEL_F = {}                         # (programm, titel) -> Suchfelder; nur Speicher, begrenzt
_TAB_F = {}                           # Tab-Namen (Tupel) -> Suchfelder; getrennt vom Titel, damit ein tickender
#                                       Titel (Uhr, Spinner) die Tabs nicht bei jedem Wechsel neu normalisiert
_LOESCH = {}                          # Programmwort -> Löschvarianten (k = 2)


def _caches_leeren():
    """Normalisierte Titel und Tab-Namen aus dem Speicher werfen (stop(); Tests)."""
    _TITEL_F.clear()
    _TAB_F.clear()
    _LOESCH.clear()


def _felder(f):
    """Suchfelder eines Fensters: (Art, normalisierter Text, Tab-Name). Zwischengespeichert, damit ein neuer
    Stand nach einem Ereignis nur geänderte Fenster neu normalisiert."""
    key = (f.programm, f.titel)
    a = _TITEL_F.get(key)
    if a is None:
        p = programm_wort(f.programm)
        felder = [(_PROG, p, None)] if p else []
        t = norm(f.titel)
        if t:
            felder.append((_TITEL, t, None))
            teile = _TRENNER.split(f.titel)
            if len(teile) > 1 and norm(teile[-1]):
                felder.append((_TITEL_ENDE, norm(teile[-1]), None))
        if len(_TITEL_F) >= 2048:
            _TITEL_F.clear()
        a = _TITEL_F[key] = tuple(felder)
    if not f.tabs:
        return a
    b = _TAB_F.get(f.tabs)
    if b is None:
        felder = []
        for name in f.tabs:
            n = norm(name)
            if n:
                felder.append((_TAB, n, name))
                teile = _TRENNER.split(name)
                if len(teile) > 1 and norm(teile[-1]):
                    felder.append((_TAB_ENDE, norm(teile[-1]), name))
        if len(_TAB_F) >= 128:
            _TAB_F.clear()
        b = _TAB_F[f.tabs] = tuple(felder)
    return a + b


def _dokument_tabs(f):
    """Tabs sind Dokument-Tabs (Browser, Editor), wenn der ausgewählte Tab als ganze Wörter im Fenstertitel
    steht. Bedien-Tabs (Menüband, Einstellungsseiten) stehen dort nicht; ein Treffer auf „Ansicht“ heißt
    nicht, dass „Ansicht“ offen ist. Gilt für jedes Programm gleich (D6)."""
    a = norm(f.tab_aktiv) if f.tab_aktiv else ""
    return bool(a) and f" {a} " in f" {norm(f.titel)} "


class _Index:
    """Alle Suchfelder eines Stands in einem Text; Suche per str.find (C-Geschwindigkeit)."""
    __slots__ = ("text", "starts", "segs", "meta", "ende", "genau", "_loesch")

    def __init__(self, liste):
        segs, meta, genau, starts, ende, pos = [], [], {}, [], [0] * len(liste), 0
        s_add, m_add, st_add, g_get = segs.append, meta.append, starts.append, genau.get
        for fi, f in enumerate(liste):
            for art, n, tab in _felder(f):               # Reihenfolge je Fenster: Programm, Titel, Tabs
                seg = " " + n + " "
                s_add(seg)
                m = (fi, art, tab)
                m_add(m)
                g = g_get(n)
                if g is None:
                    genau[n] = [m]
                else:
                    g.append(m)
                st_add(pos)
                pos += len(seg) + 1
            ende[fi] = pos                                # erste Position nach dem letzten Feld des Fensters
        self.segs, self.meta, self.genau, self._loesch = segs, meta, genau, None
        self.starts, self.ende = starts, ende
        self.text = "\n".join(segs)

    def suche(self, q):
        """{fenster_index: (punkte, feld, tab)} für das normalisierte Wort q."""
        best = {}
        L = len(q)
        if L == 0:
            return best
        for fi, art, tab in self.genau.get(q, ()):         # genaue Felder vorab (Wörterbuch)
            p = _PUNKTE[art][0]
            if fi not in best or p > best[fi][0]:
                best[fi] = (p, _FELD[art], tab)
        kurz = L < 3                                       # kurze Wörter nur als ganzes Wort
        such = " " + q + " " if kurz else q
        text, starts, segs, meta, ende = self.text, self.starts, self.segs, self.meta, self.ende
        pos = text.find(such)
        while pos >= 0:
            si = bisect_right(starts, pos) - 1
            seg, off = segs[si], pos - starts[si] + (1 if kurz else 0)
            fi, art, tab = meta[si]
            alt = best.get(fi)
            if alt is not None and alt[0] >= _PUNKTE[art][1]:
                # Spätere Felder dieses Fensters bringen ohne genauen Treffer (schon oben erfasst) höchstens
                # ihre Wort-Punkte, und die sinken in der Feldreihenfolge: zum nächsten Fenster springen.
                pos = text.find(such, ende[fi])
                continue
            links, rechts = seg[off - 1] == " ", seg[off + L] == " "
            if links and rechts:
                stufe = 0 if L == len(seg) - 2 else 1
            elif links:
                stufe = 2
            else:
                stufe = 3 if L >= (3 if art == _PROG else 4) else None
            if stufe is not None:
                p = _PUNKTE[art][stufe]
                if alt is None or p > alt[0]:
                    best[fi] = (p, _FELD[art], tab)
            pos = text.find(such, pos + 1)
        if not best and 4 <= L <= 24 and " " not in q:     # unscharf: Hörfehler beim Programmnamen
            k = 1 if L <= 4 else 2
            gesehen, loesch = set(), self.loesch()
            for x in _loeschungen(q, k):
                for w, fis in loesch.get(x, {}).items():
                    if w in gesehen:
                        continue
                    gesehen.add(w)
                    d = _abstand(q, w, k)
                    if d <= k:
                        p = 45 - 10 * d
                        for fi in fis:
                            if fi not in best or p > best[fi][0]:
                                best[fi] = (p, "unscharf", None)
        return best

    def sicher(self, q):
        """Wie suche, aber nur sichere Treffer (für ist_offen): ein Feld ist genau q, oder q ist ein ganzes Wort
        im Programmnamen bzw. im Titelende („Teams“ in „ms-teams“, „Edge“ in „… - Microsoft Edge“). Ein bloßes
        Teilwort reicht nicht: „Word“ steckt in „1password“, „Tor“ in „hwmonitor“."""
        best = {}
        for fi, art, tab in self.genau.get(q, ()):
            p = _PUNKTE[art][0]
            if fi not in best or p > best[fi][0]:
                best[fi] = (p, _FELD[art], tab)
        such = " " + q + " "
        text, starts, meta = self.text, self.starts, self.meta
        pos = text.find(such)
        while pos >= 0:
            fi, art, tab = meta[bisect_right(starts, pos) - 1]
            if art in (_PROG, _TITEL_ENDE):
                p = _PUNKTE[art][1]
                if fi not in best or p > best[fi][0]:
                    best[fi] = (p, _FELD[art], tab)
            pos = text.find(such, pos + 1)
        return best

    def loesch(self):
        """Löschvarianten -> {Programmwort: Fenster}; erst bei der ersten unscharfen Suche gebaut."""
        out = self._loesch
        if out is None:
            out = {}
            for (fi, art, _tab), seg in zip(self.meta, self.segs):
                if art not in (_PROG, _TITEL_ENDE):       # Kandidaten: Programmnamen, Titelende
                    continue
                for w in seg.split():
                    if len(w) >= 4:
                        v = _LOESCH.get(w)
                        if v is None:
                            if len(_LOESCH) > 4096:
                                _LOESCH.clear()
                            v = _LOESCH[w] = _loeschungen(w, 2)
                        for x in v:
                            out.setdefault(x, {}).setdefault(w, set()).add(fi)
            self._loesch = out
        return out


class _Stand:
    """Ein veröffentlichter, unveränderlicher Stand. Index und Texte entstehen bei Bedarf (nur Speicher)."""
    __slots__ = ("version", "zeit", "alle", "fenster", "vorne", "monitore", "_index", "_cache")

    def __init__(self, version, zeit, alle, vorne, monitore):
        self.version, self.zeit, self.alle, self.monitore = version, zeit, alle, monitore
        self.fenster = tuple(f for f in alle if f.sichtbar and not f.verdeckt and f.titel.strip())
        self.vorne = next((f for f in self.fenster if f.vorne), None)
        self._index = None
        self._cache = {}

    def index(self):
        i = self._index
        if i is None:
            i = self._index = _Index(self.fenster)
        return i

    def gemerkt(self, key, fn):
        if not CACHE:
            return fn()
        c = self._cache
        out = c.get(key)
        if out is None:
            if len(c) > 512:
                c.clear()
            out = c[key] = fn()
        return out


_LEER = _Stand(0, 0.0, (), None, ())


def _monitor(rect, monitore):
    """Nummer (1 = Haupt) des Bildschirms mit der Fenstermitte, wie desktop.monitor_of."""
    cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
    for i, (x, y, w, h) in enumerate(monitore):
        if x <= cx < x + w and y <= cy < y + h:
            return i + 1
    return None


def _zeile(text, n):
    text = str(text or "")
    if not text.isprintable():                       # Zeichen für Zeichen nur, wenn nötig (selten)
        text = "".join(c if c.isprintable() else " " for c in text)
    text = " ".join(text.split())
    return text if len(text) <= n else text[:n - 1] + "…"


def _einzeilig(text):
    """Titel ohne Steuerzeichen: ein Zeilenumbruch im Titel darf im Modelltext keine eigene, gefälschte
    Fensterzeile erzeugen. Sonst unverändert (gleich wie open_windows)."""
    text = str(text or "")
    if not text.isprintable():
        text = "".join(c if c.isprintable() else " " for c in text)
    return text.strip()


# ---------- echte Quelle: nur lesende Win32-Aufrufe ----------
class _Rect(ctypes.Structure):
    _fields_ = [("left", W.LONG), ("top", W.LONG), ("right", W.LONG), ("bottom", W.LONG)]


class _Platz(ctypes.Structure):
    _fields_ = [("length", W.UINT), ("flags", W.UINT), ("showCmd", W.UINT), ("ptMin", W.POINT), ("ptMax", W.POINT),
                ("rcNormal", _Rect)]


class _MonInfo(ctypes.Structure):
    _fields_ = [("cbSize", W.DWORD), ("rcMonitor", _Rect), ("rcWork", _Rect), ("dwFlags", W.DWORD)]


class _LetzteEingabe(ctypes.Structure):
    _fields_ = [("cbSize", W.UINT), ("dwTime", W.DWORD)]


_ENUMPROC = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
_MONPROC = ctypes.WINFUNCTYPE(W.BOOL, W.HANDLE, W.HDC, ctypes.POINTER(_Rect), W.LPARAM)
_EVENTPROC = ctypes.WINFUNCTYPE(None, W.HANDLE, W.DWORD, W.HWND, W.LONG, W.LONG, W.DWORD, W.DWORD)


def _dlls():
    """Eigene DLL-Objekte, damit argtypes hier keine anderen Module (ctypes.windll) verändern."""
    u, k, d = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32"), ctypes.WinDLL("dwmapi")
    H = W.HWND
    for name, res, args in [
            ("EnumWindows", W.BOOL, [_ENUMPROC, W.LPARAM]), ("IsWindow", W.BOOL, [H]),
            ("IsWindowVisible", W.BOOL, [H]), ("IsIconic", W.BOOL, [H]), ("GetWindow", H, [H, W.UINT]),
            ("GetAncestor", H, [H, W.UINT]), ("GetDesktopWindow", H, []), ("GetForegroundWindow", H, []),
            ("GetShellWindow", H, []), ("GetLastInputInfo", W.BOOL, [ctypes.POINTER(_LetzteEingabe)]),
            ("InternalGetWindowText", ctypes.c_int, [H, W.LPWSTR, ctypes.c_int]),
            ("GetWindowThreadProcessId", W.DWORD, [H, ctypes.POINTER(W.DWORD)]),
            ("GetWindowRect", W.BOOL, [H, ctypes.POINTER(_Rect)]), ("IsHungAppWindow", W.BOOL, [H]),
            ("GetWindowLongPtrW", ctypes.c_ssize_t, [H, ctypes.c_int]),
            ("GetWindowPlacement", W.BOOL, [H, ctypes.POINTER(_Platz)]),
            ("EnumDisplayMonitors", W.BOOL, [W.HDC, ctypes.c_void_p, _MONPROC, W.LPARAM]),
            ("GetMonitorInfoW", W.BOOL, [W.HANDLE, ctypes.POINTER(_MonInfo)]),
            ("SetWinEventHook", W.HANDLE, [W.DWORD, W.DWORD, W.HMODULE, _EVENTPROC, W.DWORD, W.DWORD, W.DWORD]),
            ("UnhookWinEvent", W.BOOL, [W.HANDLE]),
            ("MsgWaitForMultipleObjectsEx", W.DWORD, [W.DWORD, ctypes.POINTER(W.HANDLE), W.DWORD, W.DWORD, W.DWORD]),
            ("PeekMessageW", W.BOOL, [ctypes.POINTER(W.MSG), H, W.UINT, W.UINT, W.UINT]),
            ("TranslateMessage", W.BOOL, [ctypes.POINTER(W.MSG)]),
            ("DispatchMessageW", ctypes.c_ssize_t, [ctypes.POINTER(W.MSG)])]:
        f = getattr(u, name)
        f.restype, f.argtypes = res, args
    try:
        u.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        u.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    except AttributeError:
        pass
    for name, res, args in [
            ("OpenProcess", W.HANDLE, [W.DWORD, W.BOOL, W.DWORD]), ("CloseHandle", W.BOOL, [W.HANDLE]),
            ("QueryFullProcessImageNameW", W.BOOL, [W.HANDLE, W.DWORD, W.LPWSTR, ctypes.POINTER(W.DWORD)]),
            ("GetProcessTimes", W.BOOL, [W.HANDLE] + [ctypes.POINTER(W.FILETIME)] * 4),
            ("CreateEventW", W.HANDLE, [ctypes.c_void_p, W.BOOL, W.BOOL, W.LPCWSTR]),
            ("SetEvent", W.BOOL, [W.HANDLE]), ("GetCurrentThread", W.HANDLE, []), ("GetTickCount", W.DWORD, []),
            ("SetThreadPriority", W.BOOL, [W.HANDLE, ctypes.c_int])]:
        f = getattr(k, name)
        f.restype, f.argtypes = res, args
    d.DwmGetWindowAttribute.restype = ctypes.c_long           # HRESULT ohne Ausnahme
    d.DwmGetWindowAttribute.argtypes = [W.HWND, W.DWORD, ctypes.c_void_p, W.DWORD]
    return u, k, d


class WinQuelle:
    """Liest Fensterzustand über Win32. Nur lesend; InternalGetWindowText schickt keine Nachricht."""

    def __init__(self):
        self.u, self.k, self.d = _dlls()
        self._desk = self.u.GetDesktopWindow()

    def kandidaten(self):
        """Sichtbare Top-Level-Fenster ohne Besitzer, oben zuerst (EnumWindows-Reihenfolge = Z-Ordnung)."""
        u, out = self.u, []

        def visit(h, _):
            if u.IsWindowVisible(h) and not u.GetWindow(h, 4):   # GW_OWNER
                out.append(h)
            return True
        u.EnumWindows(_ENUMPROC(visit), 0)
        return out

    def oben(self, h):
        return self.u.GetAncestor(h, 1) == self._desk            # GA_PARENT

    def wurzel(self, h):
        return self.u.GetAncestor(h, 3) or h                     # GA_ROOTOWNER: Hauptfenster eines Dialogs

    def info(self, h):
        u = self.u
        if not u.IsWindow(h):
            return None
        pid = W.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        buf = ctypes.create_unicode_buffer(512)
        u.InternalGetWindowText(h, buf, 512)
        r = _Rect()
        mini = bool(u.IsIconic(h))
        pl = _Platz()
        pl.length = ctypes.sizeof(pl)
        if mini and u.GetWindowPlacement(h, ctypes.byref(pl)):
            r = pl.rcNormal                                      # minimiert: Lage beim Wiederherstellen
        else:
            u.GetWindowRect(h, ctypes.byref(r))
        c = W.DWORD(0)
        self.d.DwmGetWindowAttribute(h, 14, ctypes.byref(c), 4)  # DWMWA_CLOAKED
        ex = u.GetWindowLongPtrW(h, -20)                         # GWL_EXSTYLE: TOOLWINDOW ohne APPWINDOW
        return Info(pid.value, buf.value, bool(u.IsWindowVisible(h)), bool(u.GetWindow(h, 4)),
                    mini, (r.left, r.top, r.right, r.bottom), bool(c.value),
                    bool(ex & 0x80) and not ex & 0x40000)

    def vorne(self):
        return self.u.GetForegroundWindow() or 0

    def shell(self):
        """Desktop-Fenster der Shell („Program Manager“): sprachunabhängig über GetShellWindow statt Titel."""
        return self.u.GetShellWindow() or 0

    def ruhe(self):
        """Sekunden seit der letzten Eingabe (Maus, Tastatur) in dieser Sitzung; nur lesend."""
        li = _LetzteEingabe()
        li.cbSize = ctypes.sizeof(li)
        if not self.u.GetLastInputInfo(ctypes.byref(li)):
            return 1e9
        return ((self.k.GetTickCount() - li.dwTime) & 0xFFFFFFFF) / 1000.0

    def prozess(self, pid):
        """(Programmdatei, Startzeit) über PROCESS_QUERY_LIMITED_INFORMATION; sonst psutil, sonst "?"."""
        k = self.k
        name, start = "?", 0.0
        hp = k.OpenProcess(0x1000, False, pid)
        if hp:
            try:
                buf, n = ctypes.create_unicode_buffer(1024), W.DWORD(1024)
                if k.QueryFullProcessImageNameW(hp, 0, buf, ctypes.byref(n)):
                    name = os.path.basename(buf.value) or "?"
                t = [W.FILETIME() for _ in range(4)]
                if k.GetProcessTimes(hp, *[ctypes.byref(x) for x in t]):
                    start = ((t[0].dwHighDateTime << 32) | t[0].dwLowDateTime) / 1e7
            finally:
                k.CloseHandle(hp)
        if name == "?":
            try:
                import psutil
                p = psutil.Process(pid)
                name, start = p.name() or "?", start or p.create_time()
            except Exception:
                pass
        return name, start

    def monitore(self):
        """Bildschirme wie Zuruf.exe (native enumMon): Hauptbildschirm zuerst, dann EnumDisplayMonitors."""
        u, out = self.u, []

        def visit(hm, _dc, _r, _p):
            mi = _MonInfo()
            mi.cbSize = ctypes.sizeof(mi)
            if u.GetMonitorInfoW(hm, ctypes.byref(mi)):
                r = mi.rcMonitor
                rect = (r.left, r.top, r.right - r.left, r.bottom - r.top)
                if mi.dwFlags & 1:
                    out.insert(0, rect)
                else:
                    out.append(rect)
            return True
        u.EnumDisplayMonitors(None, None, _MONPROC(visit), 0)
        return tuple(out)

    def haengt(self, h):
        return bool(self.u.IsHungAppWindow(h))


def _uia_leser(frist):
    """Fabrik für den Tab-Arbeiter (läuft in dessen Thread): eigenes MTA-Apartment, nur lesende UIA-Aufrufe
    (ElementFromHandle, FindAllBuildCache). Liefert lesen(hwnd) -> (Tab-Namen, ausgewählter Tab|None)."""
    if "comtypes" not in sys.modules:       # Erstimport initialisiert COM im importierenden Thread: hier MTA
        alt = getattr(sys, "coinit_flags", None)
        sys.coinit_flags = 0
        try:
            import comtypes  # noqa: F401
        finally:
            if alt is None:
                del sys.coinit_flags
            else:
                sys.coinit_flags = alt
    import comtypes  # noqa: F811
    import comtypes.client
    try:
        comtypes.CoInitializeEx(0)
    except OSError:
        pass                                 # Thread hat schon ein Apartment
    mod = comtypes.client.GetModule("UIAutomationCore.dll")
    try:
        uia = comtypes.client.CreateObject("{e22ad333-b25f-460c-83d0-0581107395c9}", interface=mod.IUIAutomation2)
        uia.ConnectionTimeout = uia.TransactionTimeout = max(50, int(frist * 1000))
    except (OSError, comtypes.COMError):
        uia = comtypes.client.CreateObject("{ff48dba4-60ef-4201-aa87-54103eef594e}", interface=mod.IUIAutomation)
    cache = uia.CreateCacheRequest()
    cache.AddProperty(30005)                 # Name
    cache.AddProperty(30079)                 # SelectionItem.IsSelected
    cache.AutomationElementMode = 0          # nur Cache-Werte, keine Live-Verweise auf fremde Elemente
    bedingung = uia.CreatePropertyCondition(30003, 50019)   # ControlType == TabItem

    def lesen(h):
        found = uia.ElementFromHandle(h).FindAllBuildCache(4, bedingung, cache)   # TreeScope_Descendants
        namen, aktiv = [], None
        for i in range(min(found.Length, 200)):
            e = found.GetElement(i)
            name = _zeile(e.GetCachedPropertyValue(30005), 120)
            if not name:
                continue
            namen.append(name)
            if aktiv is None and e.GetCachedPropertyValue(30079) is True:
                aktiv = name
        return tuple(namen), aktiv
    return lesen


def _hintergrund():
    """Tab-Arbeiter: Hintergrundmodus (niedrige CPU- und E/A-Priorität) für den eigenen Thread."""
    try:
        k = ctypes.WinDLL("kernel32")
        k.GetCurrentThread.restype = W.HANDLE
        k.SetThreadPriority.argtypes = [W.HANDLE, ctypes.c_int]
        k.SetThreadPriority(k.GetCurrentThread(), 0x00010000)   # THREAD_MODE_BACKGROUND_BEGIN
    except Exception:
        pass


class _Arbeiter:
    """Ein Thread, der Tabs liest. Hängt er über die Frist, wird er aufgegeben (endet nach seiner Abfrage)."""

    def __init__(self, fabrik):
        self.jobs = queue.Queue()
        self.bereit = threading.Event()
        self.aufgegeben = False
        self.thread = threading.Thread(target=self._lauf, args=(fabrik,), daemon=True, name="abbild-tabs")
        self.thread.start()

    def lesen(self, h, frist):
        """(True, Ergebnis|None) oder (False, None) bei überschrittener Frist."""
        if not self.bereit.wait(5.0):        # Aufbau (COM, UIA) zählt nicht zur Frist des Fensters
            return False, None
        box, fertig = {}, threading.Event()
        self.jobs.put((h, box, fertig))
        if not fertig.wait(frist):
            return False, None
        return True, box.get("erg")

    def aufgeben(self):
        self.aufgegeben = True
        self.jobs.put(None)

    def _lauf(self, fabrik):
        _hintergrund()
        try:
            leser = fabrik()
        except Exception:
            leser = None
        self.bereit.set()
        while True:
            job = self.jobs.get()
            if job is None:
                return
            h, box, fertig = job
            try:
                box["erg"] = leser(h) if leser else None
            except Exception:                # Fenster weg, Zeitlimit von UIA, kein Zugriff
                box["erg"] = None
            fertig.set()


class _Satz:
    """Veränderlicher Zustand eines verfolgten Fensters (nur im Ereignis-/Tab-Thread unter Sperre)."""
    __slots__ = ("hwnd", "pid", "programm", "start", "titel", "sichtbar", "minimiert", "rect", "verdeckt",
                 "werkzeug", "zuletzt", "tabs", "tab_aktiv", "tabs_zeit", "obj")

    def __init__(self, h, info, programm, start):
        self.hwnd, self.pid, self.programm, self.start = h, info.pid, programm, start
        self.zuletzt, self.tabs, self.tab_aktiv, self.tabs_zeit, self.obj = 0.0, (), None, 0.0, None
        self.setzen(info)

    def setzen(self, info):
        neu = (info.titel, info.sichtbar, info.minimiert, tuple(info.rect), info.verdeckt, info.werkzeug)
        alt = tuple(getattr(self, k, None) for k in ("titel", "sichtbar", "minimiert", "rect", "verdeckt", "werkzeug"))
        if neu == alt:
            return False
        self.titel, self.sichtbar, self.minimiert, self.rect, self.verdeckt, self.werkzeug = neu
        self.obj = None
        return True


class Abbild:
    """Desktop-Abbild. quelle/tab_fabrik sind für Tests austauschbar; ohne Angabe: echtes Windows."""

    def __init__(self, quelle=None, tab_fabrik=None, *, eigene=False, tabs=True, frist=0.4, tab_abstand=2.0,
                 sperre=600.0, abgleich=30.0, entprellen=0.05, ruhe=1.0, haenger=30.0, uhr=UHR):
        self.q = quelle if quelle is not None else WinQuelle()
        self.frist, self.tab_abstand, self.sperre_s = frist, tab_abstand, sperre
        self.ruhe_s = ruhe                 # Vordergrundfenster erst lesen: so lange vorne und ohne Eingabe
        self.haenger_s = haenger           # aufgegebene Leser, die länger laufen, gelten als dauerhaft hängend
        self.abgleich_s, self.entprellen, self.uhr = abgleich, entprellen, uhr
        self.eigene, self.tabs_an = eigene, tabs
        self.tab_fabrik = tab_fabrik or (lambda: _uia_leser(frist))
        self.own = os.getpid()
        self._lock = threading.RLock()
        self._tab_cond = threading.Condition(self._lock)
        self._f = {}                       # hwnd -> _Satz
        self._z = []                       # hwnds, oben zuerst
        self._vorne = 0                    # verfolgtes Fenster, das vorne ist (Dialog -> Hauptfenster)
        self._schmutz = set()              # verschobene Fenster, entprellt nachlesen
        self._schmutz_seit = None
        self._monitore = ()
        self._stand = _LEER
        self._bestaetigt = None            # UHR-Zeit: Stand zuletzt als aktuell bestätigt
        self._bereit = threading.Event()
        self._halt = False
        self._gen = 0                      # Aufseher-Generation: stop()/Neustart beendet alte Aufseher sicher
        self._threads = []
        self._halt_event = None
        self._vorbereitet = None
        self._tw = {}                      # hwnd -> fällig (Tab-Lesen gewünscht)
        self._tz = {}                      # hwnd -> [zuletzt gelesen, Abstandsfaktor (1, 2, 4 … 32)]
        self._tp = {}                      # Programm -> [gesperrt bis, Fehlversuche, Lesedauer]
        self._tabs_erst = None             # Fenster des ersten Durchlaufs (für „Tabs vollständig“)
        self._verlassen = []               # aufgegebene Tab-Threads: (Thread, Programm, aufgegeben um)
        self._t0 = None
        self.n = dict(ereignisse=0, veroeffentlicht=0, abgleiche=0, tabs_gelesen=0, tabs_aufgegeben=0,
                      tabs_haengend=0, tabs_fehler=0, tabs_aufgeschoben=0, bereit_ms=None, tabs_fertig_ms=None)

    # ---------- Abfragen: nur Speicher, threadsicher (unveränderlicher Stand) ----------
    def fenster(self, alle=False):
        """Offene Fenster (sichtbar, mit Titel, nicht verdeckt), oben zuerst. alle=True: auch verborgene."""
        s = self._stand
        return s.alle if alle else s.fenster

    def vorne(self):
        return self._stand.vorne

    def monitore(self):
        """Bildschirme (x, y, w, h), Hauptbildschirm zuerst – wie vorlauf.monitore_lesen / Zuruf.exe."""
        return list(self._stand.monitore)

    def fenster_dicts(self, taskleiste=True):
        """Fenster im Format von vorlauf.fenster_lesen (Erkenner(fenster=...)): hwnd, pid, prozess, titel,
        sichtbar (= nicht minimiert), vorne, monitor. taskleiste=True: ohne Werkzeugfenster. Jeder Aufruf
        bekommt eigene Kopien: ein Aufrufer, der ein dict ändert, ändert nicht den Stand der anderen."""
        s = self._stand
        return [dict(d) for d in s.gemerkt(("d", taskleiste), lambda: self._dicts(s, taskleiste))]

    @staticmethod
    def _dicts(s, taskleiste):
        return tuple({"hwnd": f.hwnd, "pid": f.pid, "prozess": f.programm, "titel": f.titel,
                      "sichtbar": not f.minimiert, "vorne": f.vorne, "monitor": f.monitor}
                     for f in s.fenster if not (taskleiste and f.werkzeug))

    def version(self):
        return self._stand.version

    def bereit(self):
        return self._bereit.is_set()

    def alter_ms(self):
        """Wie frisch der Stand ist: ms seit der letzten Bestätigung (Ereignis, Herzschlag 1 s, Abgleich).
        None = noch nicht bereit. Bei laufendem Ereignis-Thread mit allen Haken bleibt der Wert unter ~1000;
        fehlt ein Haken, bestätigt nur der Abgleich (Wert steigt bis 30 000, desktop fällt dann zurück)."""
        b = self._bestaetigt
        return None if b is None else (self.uhr() - b) * 1000.0

    def suche(self, wort, limit=5):
        """Beste Treffer (ein Treffer je Fenster) über Programmname, Titel und Tabs. Unscharf erst, wenn
        nichts passt. Reihenfolge: Punkte, dann ein Feld genau gleich, dann vorne, dann zuletzt aktiv, dann
        Z-Ordnung („Word“: WINWORD mit Titelende „Word“ vor 1Password, beide Teilwort im Programmnamen)."""
        s = self._stand
        return s.gemerkt(("s", wort, limit), lambda: self._suche(s, wort, limit))

    @staticmethod
    def _suche(s, wort, limit):
        q = norm(wort)
        if not q or not s.fenster:
            return ()
        idx = s.index()
        best = idx.suche(q)
        if not best:
            return ()
        fs = s.fenster
        if len(best) == 1:
            (fi, (p, feld, tab)), = best.items()
            return (Treffer(fs[fi], p, feld, tab),)
        genau = {x[0] for x in idx.genau.get(q, ())}
        order = sorted(best, key=lambda fi: (-best[fi][0], fi not in genau, not fs[fi].vorne, -fs[fi].zuletzt_aktiv,
                                             fs[fi].z))
        return tuple(Treffer(fs[fi], *best[fi]) for fi in order[:limit])

    def ist_offen(self, name):
        """Fenster, wenn name sicher passt, sonst None. Sicher: Programmname genau oder als ganzes Wort
        („Teams“ → ms-teams.exe), Titel genau, Titelende genau oder als ganzes Wort („Edge“ → „… - Microsoft
        Edge“), Tab genau, aber nur bei Dokument-Tabs (_dokument_tabs). Teilwörter („Word“ in 1Password.exe)
        und unscharfe Treffer zählen nicht; suche() rankt sie weiter."""
        s = self._stand
        t = s.gemerkt(("o", name), lambda: self._offen(s, name))
        return t[0] if t else None

    @staticmethod
    def _offen(s, name):
        q = norm(name)
        if not q or not s.fenster:
            return ()
        fs = s.fenster
        best = {fi: v for fi, v in s.index().sicher(q).items() if v[1] != "tab" or _dokument_tabs(fs[fi])}
        if not best:
            return ()
        fi = min(best, key=lambda fi: (-best[fi][0], not fs[fi].vorne, -fs[fi].zuletzt_aktiv, fs[fi].z))
        return (fs[fi],)

    def text_fuer_modell(self, layout=None, limit=40, tabs=6):
        """Wie desktop.open_windows: „- Titel (programm.exe, Bildschirm n)“ je Fenster, oben zuerst, plus
        eingerückt die Tabs (ausgewählter in [ ], gekürzt). layout=None: eigene Bildschirmliste;
        layout=(): keine Bildschirmangabe (wie open_windows ohne layout)."""
        s = self._stand
        lay = tuple(tuple(r) for r in (s.monitore if layout is None else layout))
        return s.gemerkt(("t", lay, limit, tabs), lambda: self._text(s, lay, limit, tabs))

    def fensterauswahl(self, layout, limit=40):
        """Nummern und lokale Ziele immer aus demselben unveränderlichen Stand."""
        s = self._stand
        return self._text(s, layout, limit, 6, nummern=True), s.fenster[:limit]

    @staticmethod
    def _text(s, lay, limit, tabs, nummern=False):
        rows = []
        for i, f in enumerate(s.fenster[:limit], 1):
            extra = ", minimiert" if f.minimiert else ""
            if len(lay) > 1 and not extra:
                m = _monitor(f.rect, lay)
                extra = f", Bildschirm {m}" if m else ""
            nr = f"Fenster {i}{' (aktiv)' if f.vorne else ''}: " if nummern else ""
            rows.append(f"- {nr}{_einzeilig(f.titel)[:100]} ({f.programm}{extra})")
            if tabs and len(f.tabs) >= 2:
                namen = list(f.tabs[:tabs])
                if f.tab_aktiv and f.tab_aktiv not in namen:
                    namen = [f.tab_aktiv] + namen[:tabs - 1]
                teile = [f"[{_zeile(n, 40)}]" if n == f.tab_aktiv else _zeile(n, 40) for n in namen]
                rest = len(f.tabs) - len(namen)
                rows.append(f"  Tabs ({len(f.tabs)}): " + ", ".join(teile) + (f", … +{rest}" if rest > 0 else ""))
        return "\n".join(rows)

    def zahlen(self):
        """Nur Zahlen (keine Titel): für Tests und Diagnose."""
        with self._lock:
            out = dict(self.n)
            out.update(fenster=len(self._stand.fenster), verfolgt=len(self._f), version=self._stand.version,
                       tabs_wartend=len(self._tw), tabs_gesperrt=sum(1 for p in self._tp.values() if p[0] > self.uhr()),
                       tab_threads_verlassen=sum(1 for t, _p, _z in self._verlassen if t.is_alive()))
        return out

    # ---------- Zustand ändern (Ereignis-Thread, Tests direkt) ----------
    def abgleich(self):
        """Voller Abgleich mit EnumWindows: Start und Sicherheitsnetz. Setzt die Z-Ordnung neu."""
        now = self.uhr()
        with self._lock:
            self.n["abgleiche"] += 1
            self._monitore = tuple(self.q.monitore())
            kand = self.q.kandidaten()
            ks = set(kand)
            sh = self.q.shell()
            if sh in self._f:                          # Shell neu gestartet: neues Desktop-Fenster nachträglich weg
                self._weg(sh)
            for h in list(self._f):
                if h not in ks:
                    s = self._f[h]
                    info = self.q.info(h)
                    if info is None or info.besitzer or info.pid != s.pid:
                        self._weg(h)
                    else:
                        s.setzen(info)                     # versteckt oder verdeckt: bleibt verfolgt
            for h in kand:
                s = self._f.get(h)
                if s is None:
                    self._neu(h, now, oben=True, an_spitze=False)
                else:
                    self._auffrischen(s, now)
            pos = {h: i for i, h in enumerate(kand)}
            self._z = sorted(self._f, key=lambda h: pos.get(h, len(pos)))
            v = self.q.vorne()
            if v:
                r = self.q.wurzel(v)
                if r in self._f or v in self._f:
                    self._vorne = r if r in self._f else v
                elif not self._eigen(r):
                    self._vorne = 0
                # eigenes Fenster vorne: das vorige bleibt vorne, wie bei Ereignissen (SKIPOWNPROCESS)
            self._bestaetigt = now
            self._veroeffentlichen(now)

    def _eigen(self, h):
        """Fenster gehört diesem Prozess und wird nicht verfolgt (eigene=False)."""
        if self.eigene:
            return False
        info = self.q.info(h)
        return info is not None and info.pid == self.own

    def _haken_ok(self):
        return self.n.get("haken", len(_HAKEN)) >= len(_HAKEN)

    def _herzschlag(self, now):
        """Schleife lebt. Nur mit allen Haken heißt das auch „Stand aktuell“; sonst bestätigt nur der Abgleich."""
        if self._haken_ok():
            self._bestaetigt = now

    def ereignis(self, ev, h):
        """Ein WinEvent für ein Fenster-Objekt (idObject == OBJID_WINDOW, idChild == 0)."""
        if not h:
            return
        now = self.uhr()
        with self._lock:
            self.n["ereignisse"] += 1
            if self._ereignis(ev, h, now):
                self._veroeffentlichen(now)
            self._herzschlag(now)

    def _ereignis(self, ev, h, now):
        s = self._f.get(h)
        if ev == ZERSTOERT:
            return self._weg(h) if s else False
        if ev == VERSCHOBEN:
            if s is not None:
                self._schmutz.add(h)
                if self._schmutz_seit is None:
                    self._schmutz_seit = now
            return False
        if ev == VORNE:
            ziel = self.q.wurzel(h) or h                # Dialog vorne: sein Hauptfenster zählt
            if ziel not in self._f:
                self._neu(ziel, now)
            if ziel not in self._f:                # z. B. Desktop, Taskleiste: nichts Bekanntes vorne
                self._vorne = 0
                return True
            self._vorne = ziel
            for x in {h, ziel}:
                t = self._f.get(x)
                if t is not None:
                    t.zuletzt, t.obj = now, None
                    self._nach_oben(x)
            self._tabs_anstossen(ziel, now, vorne=True)
            return True
        if ev == ERZEUGT and s is not None:          # hwnd wiederverwendet, Zerstören verpasst
            self._weg(h)
            s = None
        if s is None:
            if ev in (VERSTECKT, VERDECKT):
                return False
            return self._neu(h, now) is not None
        return self._auffrischen(s, now)

    def vorne_nachlesen(self):
        """Vordergrundfenster einmal nachlesen (ein info()-Aufruf): Verschieben per Tastatur oder durch das
        Programm selbst meldet kein Ereignis mehr, beim Fenster vorne fällt es so binnen 1 s auf."""
        now = self.uhr()
        with self._lock:
            s = self._f.get(self._vorne)
            if s is not None and self._auffrischen(s, now, tabs=False):
                self._veroeffentlichen(now)

    def nachziehen(self, alle=False):
        """Entprellte Verschiebungen nachlesen (Lage, Bildschirm, minimiert)."""
        now = self.uhr()
        with self._lock:
            if not self._schmutz or (not alle and self._schmutz_seit is not None
                                     and now - self._schmutz_seit < self.entprellen):
                return
            dirty, self._schmutz, self._schmutz_seit = self._schmutz, set(), None
            changed = False
            for h in dirty:
                s = self._f.get(h)
                if s is not None:
                    changed |= self._auffrischen(s, now, tabs=False)
            if changed:
                self._veroeffentlichen(now)

    def _neu(self, h, now, oben=False, an_spitze=True):
        if not oben and not self.q.oben(h):
            return None
        if h == self.q.shell():                      # Desktop der Shell ist kein offenes Programm
            return None
        info = self.q.info(h)
        if info is None or info.besitzer or not info.sichtbar:
            return None
        if info.pid == self.own and not self.eigene:
            return None
        programm, start = self.q.prozess(info.pid)
        s = self._f[h] = _Satz(h, info, programm, start)
        if h in self._z:
            self._z.remove(h)
        if an_spitze:
            self._z.insert(0, h)
        else:
            self._z.append(h)
        self._tz.pop(h, None)
        self._tabs_anstossen(h, now)
        return s

    def _auffrischen(self, s, now, tabs=True):
        info = self.q.info(s.hwnd)
        if info is None:
            return self._weg(s.hwnd)
        if info.pid != s.pid:                        # hwnd gehört jetzt einem anderen Prozess
            self._weg(s.hwnd)
            self._neu(s.hwnd, now)
            return True
        alt = s.titel
        changed = s.setzen(info)
        if tabs and changed and info.titel != alt and s.hwnd == self._vorne:
            # nur beim Vordergrundfenster: ein tickender Titel im Hintergrund (Uhr, Zähler) löst kein Lesen aus
            self._tabs_anstossen(s.hwnd, now)
        return changed

    def _weg(self, h):
        if self._f.pop(h, None) is None:
            return False
        if h in self._z:
            self._z.remove(h)
        self._schmutz.discard(h)
        self._tw.pop(h, None)
        self._tz.pop(h, None)
        if self._vorne == h:
            self._vorne = 0
        if self._tabs_erst is not None:
            self._tabs_erst.discard(h)
            self._tabs_erst_pruefen()
        return True

    def _nach_oben(self, h):
        if self._z and self._z[0] == h:
            return
        if h in self._z:
            self._z.remove(h)
        self._z.insert(0, h)

    def _veroeffentlichen(self, now):
        mons, vorne, alle = self._monitore, self._vorne, []
        neue_mons = mons != self._stand.monitore       # Bildschirme geändert: alle Monitornummern neu
        for z, h in enumerate(self._z):
            s = self._f[h]
            o = s.obj
            v = h == vorne
            if o is None or neue_mons or o.z != z or o.vorne != v:
                o = s.obj = Fenster(h, s.pid, s.programm, s.titel, s.sichtbar, s.minimiert, v,
                                    _monitor(s.rect, mons), z, s.zuletzt, s.start, s.rect, s.verdeckt,
                                    s.werkzeug, s.tabs, s.tab_aktiv, s.tabs_zeit)
            alle.append(o)
        self._stand = _Stand(self._stand.version + 1, now, tuple(alle), vorne, mons)
        self.n["veroeffentlicht"] += 1

    # ---------- Tabs ----------
    def _tab_lesbar(self, s):
        return s.sichtbar and not s.verdeckt and bool(s.titel) and s.pid != self.own

    def _tabs_anstossen(self, h, now, vorne=False):
        if not self.tabs_an:
            return
        s = self._f.get(h)
        if s is None or not self._tab_lesbar(s):
            return
        z, p = self._tz.get(h), self._tp.get(s.programm)
        if z and vorne:
            z[1] = 1                                 # Vordergrundwechsel: wieder im Grundabstand
        due = now
        if z:                                        # höchstens alle N s; unverändert/langsam: seltener
            due = max(due, z[0] + max(self.tab_abstand * z[1], 50 * (p[2] if p else 0.0)))
        if p:
            due = max(due, p[0])                     # Programm gesperrt
        alt = self._tw.get(h)
        self._tw[h] = due if alt is None else min(alt, due)
        self._tab_cond.notify()

    def _vorne_frei(self, h, now):
        """0, wenn das Vordergrundfenster gelesen werden darf, sonst Sekunden bis dahin. Das Lesen belegt den
        UI-Thread des Ziels; vorne arbeitet der Nutzer gerade, also erst nach ruhe_s ohne Wechsel und Eingabe."""
        if not self.ruhe_s:
            return 0.0
        s = self._f.get(h)
        seit = now - s.zuletzt if s is not None and s.zuletzt else 1e9
        ruhe = self.q.ruhe() if hasattr(self.q, "ruhe") else 1e9
        return max(0.0, self.ruhe_s - seit, self.ruhe_s - ruhe)

    def _tab_naechster(self, now):
        if not self._tw:
            return None, None
        v = self._vorne
        if v in self._tw:
            w = self._vorne_frei(v, now)
            if w > 0:
                if self._tw[v] < now + w:
                    self._tw[v] = now + w
                    self.n["tabs_aufgeschoben"] += 1
                if self._tabs_erst is not None and v in self._tabs_erst:
                    self._tab_erledigt(v)            # erster Durchlauf wartet nicht auf das Fenster vorne
            elif self._tw[v] <= now:
                del self._tw[v]
                return v, 0
        h = min(self._tw, key=self._tw.get)
        if self._tw[h] > now:
            return None, self._tw[h] - now
        del self._tw[h]
        return h, 0

    def _sperren(self, prog, now, dauer):
        p = self._tp.setdefault(prog, [0.0, 0, 0.0])
        p[1] += 1
        p[0] = now + min(dauer * 2 ** (p[1] - 1), 4 * 3600.0)

    def _junge_verlassen(self, now):
        """Aufgegebene Leser, die noch laufen und jünger als haenger_s sind (die kosten noch CPU)."""
        self._verlassen = [x for x in self._verlassen if x[0].is_alive()]
        return sum(1 for _t, _p, seit in self._verlassen if now - seit < self.haenger_s)

    def _tab_erledigt(self, h):
        if self._tabs_erst is not None:
            self._tabs_erst.discard(h)
            self._tabs_erst_pruefen()

    def _tabs_erst_pruefen(self):
        if self._tabs_erst is not None and not self._tabs_erst:
            self._tabs_erst = None
            if self.n["tabs_fertig_ms"] is None and self._t0 is not None:
                self.n["tabs_fertig_ms"] = (self.uhr() - self._t0) * 1000.0

    def _aufseher(self, gen):
        """Verteilt Tab-Lesungen an den Arbeiter, überwacht die Frist, ersetzt hängende Arbeiter. Endet, sobald
        stop() oder ein Neustart die Generation weiterzählt; sein letzter Arbeiter endet mit ihm."""
        arbeiter = None
        try:
            while not self._halt and gen == self._gen:
                with self._lock:
                    h, warte = self._tab_naechster(self.uhr())
                    if h is None:
                        self._tab_cond.wait(warte)
                        continue
                    s = self._f.get(h)
                    if s is None or not self._tab_lesbar(s):
                        self._tab_erledigt(h)
                        continue
                    pid, prog, now = s.pid, s.programm, self.uhr()
                    if any(p == prog and t.is_alive() for t, p, _seit in self._verlassen):
                        # Sein alter Leser läuft noch: keinen zweiten an dasselbe Programm hängen.
                        sp = self._tp.setdefault(prog, [0.0, 0, 0.0])
                        sp[0] = max(sp[0], now + 60.0)
                        self._tab_erledigt(h)
                        continue
                if self.q.haengt(h):                 # hängende Fenster nie anfassen
                    with self._lock:
                        self.n["tabs_haengend"] += 1
                        self._sperren(prog, self.uhr(), self.sperre_s / 2)
                        self._tab_erledigt(h)
                    continue
                if arbeiter is None:
                    with self._lock:                 # nie mehr als zwei junge aufgegebene Leser gleichzeitig
                        while self._junge_verlassen(self.uhr()) >= 2 and not self._halt and gen == self._gen:
                            self._tab_cond.wait(min(1.0, self.haenger_s))
                    if self._halt or gen != self._gen:
                        break
                    arbeiter = _Arbeiter(self.tab_fabrik)
                t0 = self.uhr()
                ok, erg = arbeiter.lesen(h, self.frist)
                now = self.uhr()
                with self._lock:
                    if not ok:
                        arbeiter.aufgeben()
                        self._verlassen.append((arbeiter.thread, prog, now))
                        arbeiter = None
                        self.n["tabs_aufgegeben"] += 1
                        self._sperren(prog, now, self.sperre_s)
                    else:
                        sp = self._tp.setdefault(prog, [0.0, 0, 0.0])
                        sp[2] = max(now - t0, sp[2] / 2)  # Lesedauer des Programms, langsam vergessen
                        z = self._tz.setdefault(h, [0.0, 1])
                        z[0] = now
                        s = self._f.get(h)
                        if erg is None:
                            self.n["tabs_fehler"] += 1
                        elif s is not None and s.pid == pid:
                            sp[1] = 0
                            self.n["tabs_gelesen"] += 1
                            namen, aktiv = erg
                            if (namen, aktiv) != (s.tabs, s.tab_aktiv) or not s.tabs_zeit:
                                z[1] = 1
                                s.tabs, s.tab_aktiv, s.tabs_zeit, s.obj = tuple(namen), aktiv, now, None
                                self._veroeffentlichen(now)
                            else:
                                z[1] = min(z[1] * 2, 32)     # nichts Neues: nächstes Mal doppelt so lange warten
                    self._tab_erledigt(h)
        finally:
            if arbeiter is not None:
                arbeiter.aufgeben()

    def tabs_start(self):
        """Startet Aufseher (und bei Bedarf Arbeiter) und stößt alle bekannten Fenster an: vorne zuerst."""
        if not self.tabs_an:
            return
        with self._lock:
            now = self.uhr()
            order = sorted(self._f, key=lambda h: (h != self._vorne, self._z.index(h) if h in self._z else 1e9))
            self._tabs_erst = {h for h in order if self._tab_lesbar(self._f[h])}
            for h in order:
                self._tabs_anstossen(h, now)
            self._tabs_erst_pruefen()
            self._gen += 1
            gen = self._gen
        t = threading.Thread(target=self._aufseher, args=(gen,), daemon=True, name="abbild-aufseher")
        self._threads.append(t)
        t.start()

    # ---------- Ereignis-Thread ----------
    def _schleife(self, gestartet):
        q = self.q
        u, k = q.u, q.k
        try:
            u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))   # physische Pixel wie Zuruf.exe
        except Exception:
            pass

        def rueckruf(_hook, ev, h, obj, child, _tid, _t):
            if obj or child or not h:                # nur das Fenster selbst, keine Kind-Objekte
                return
            try:
                self.ereignis(ev, h)
            except Exception:                        # der Ereignis-Thread darf nie sterben
                pass
        self._rueckruf = _EVENTPROC(rueckruf)        # Verweis halten, sonst räumt Python ihn weg
        flags = 0 if self.eigene else 2              # WINEVENT_OUTOFCONTEXT [| WINEVENT_SKIPOWNPROCESS]
        hooks = [u.SetWinEventHook(a, b, None, self._rueckruf, 0, 0, flags) for a, b in _HAKEN]
        self.n["haken"] = sum(1 for hk in hooks if hk)     # 5 = alle Ereignisse; sonst nur der 30-s-Abgleich
        self._halt_event = k.CreateEventW(None, True, False, None)
        try:
            self.abgleich()
            self.n["bereit_ms"] = (self.uhr() - self._t0) * 1000.0
            self._bereit.set()
            gestartet.set()
            self.tabs_start()
            msg = W.MSG()
            ev = W.HANDLE(self._halt_event)
            beat = abgl = self.uhr()
            while not self._halt:
                now = self.uhr()
                frist = min(beat + 1.0, abgl + self.abgleich_s)
                if self._schmutz_seit is not None:
                    frist = min(frist, self._schmutz_seit + self.entprellen)
                ms = max(0, int((frist - now) * 1000) + 1)
                r = u.MsgWaitForMultipleObjectsEx(1, ctypes.byref(ev), ms, 0x04FF, 0x0004)   # QS_ALLINPUT, MWMO_INPUTAVAILABLE
                if r == 0 or self._halt:
                    break
                while u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):   # PM_REMOVE; WinEvents kommen hier an
                    u.TranslateMessage(ctypes.byref(msg))
                    u.DispatchMessageW(ctypes.byref(msg))
                now = self.uhr()
                if self._schmutz_seit is not None:
                    self.nachziehen()
                if now - abgl >= self.abgleich_s:
                    abgl = now
                    self.abgleich()
                if now - beat >= 1.0:
                    beat = now
                    self.vorne_nachlesen()           # Lage des Fensters vorne (per Tastatur verschoben?)
                    self._herzschlag(now)            # Schleife lebt, Warteschlange ist leer
                self._vorbereiten()
        finally:
            for hk in hooks:
                if hk:
                    u.UnhookWinEvent(hk)
            gestartet.set()

    def _vorbereiten(self):
        """Suchindex, Modelltext und Fensterliste des neuen Stands bauen, solange nichts zu tun ist: auch die
        erste Abfrage nach einem Ereignis liest dann nur noch."""
        s = self._stand
        if s is self._vorbereitet:
            return
        self._vorbereitet = s
        s.index()
        self.text_fuer_modell()
        s.gemerkt(("d", True), lambda: self._dicts(s, True))

    def start(self, warten=1.0):
        """Startet Ereignis-Thread und Tab-Lesen; wartet bis zu warten s auf den ersten vollständigen Stand."""
        if self._threads:
            return self
        self._halt = False
        self._t0 = self.uhr()
        gestartet = threading.Event()
        t = threading.Thread(target=self._schleife, args=(gestartet,), daemon=True, name="abbild-ereignisse")
        self._threads.append(t)
        t.start()
        gestartet.wait(warten)
        return self

    def stop(self, warten=1.0):
        """Beendet Ereignis-Thread, Aufseher und Arbeiter. Nur Leser, die in einer UIA-Abfrage stecken,
        laufen weiter, bis die Abfrage endet (lässt sich nicht abbrechen)."""
        self._halt = True
        ev = self._halt_event
        with self._lock:
            self._gen += 1                           # alter Aufseher endet auch, wenn start() _halt zurücksetzt
            self._tab_cond.notify_all()
        if ev and isinstance(self.q, WinQuelle):
            self.q.k.SetEvent(ev)
        for t in self._threads:
            t.join(warten)
        if ev and isinstance(self.q, WinQuelle) and not any(t.is_alive() for t in self._threads):
            self.q.k.CloseHandle(ev)
            self._halt_event = None
        self._threads = []
        _caches_leeren()


# ---------- Modul-Singleton: startet beim ersten Zugriff ----------
_EINZEL = None
_EINZEL_LOCK = threading.Lock()


def holen():
    global _EINZEL
    if _EINZEL is None:
        with _EINZEL_LOCK:
            if _EINZEL is None:
                _EINZEL = Abbild().start()
    return _EINZEL


def fenster(alle=False):
    return holen().fenster(alle)


def suche(wort, limit=5):
    return holen().suche(wort, limit)


def ist_offen(name):
    return holen().ist_offen(name)


def vorne():
    return holen().vorne()


def monitore():
    return holen().monitore()


def fenster_dicts(taskleiste=True):
    return holen().fenster_dicts(taskleiste)


def text_fuer_modell(layout=None, limit=40):
    return holen().text_fuer_modell(layout, limit)


def alter_ms():
    return holen().alter_ms()


def start():
    return holen()


def stop():
    global _EINZEL
    with _EINZEL_LOCK:
        if _EINZEL is not None:
            _EINZEL.stop()
            _EINZEL = None
