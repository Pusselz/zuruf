"""Vorlauf: lokaler Ort-Erkenner. Findet aus dem wachsenden Teiltext, WO der Nutzer arbeiten will.

Kein Modell, kein Netz, keine Nebenwirkungen: liest nur offene Fenster, Bildschirme und
Startmenü-Verknüpfungen (Windows-APIs ausschließlich lesend) und wertet Text aus.
Das Ergebnis ist eine Vermutung für den ersten Schritt (Monitor-Pin, Hinweis ans Modell,
ruhige Zeile in der Insel), nie ein Befehl. Fenstertitel dienen nur dem Abgleich im Speicher;
sie werden nie zurückgegeben, angezeigt oder protokolliert.

Nutzung:
    e = Erkenner()          # Standard: echte Windows-Abfragen
    e.neu()                 # neue Äußerung: Fenster-Schnappschuss (darf im Hintergrund-Thread laufen)
    ort = e.text(teiltext)  # bei jedem geänderten Teiltext; letztes Wort zählt erst, wenn es fertig ist
    e.hinweis()             # eine Zeile für das Modell (App, Bildschirm, sichtbar/vorne)
    e.anzeige()             # kurze Insel-Zeile, z. B. "Outlook · links gefunden"
"""
import os
import re
import threading
from dataclasses import dataclass


@dataclass
class Ort:
    app: str                 # Anzeigename, z. B. "Outlook" (nie ein Fenstertitel)
    art: str                 # "fenster" | "start" | "monitor"
    hwnd: int | None
    pid: int | None
    monitor: int | None      # 1 = Hauptbildschirm, Reihenfolge wie Zuruf.exe (view_monitor / Pin)
    sichtbar: bool           # Fenster offen und nicht minimiert
    vorne: bool              # Fenster ist das Vordergrundfenster
    wort: str                # auslösendes Wort aus dem Diktat
    sicher: float            # 0..1
    grund: str               # "ziel" | "korrigiert" | "monitor"


# ---------- Wortschatz ----------
# id: (Anzeigename, Prozessnamen ohne .exe, gesprochene Formen, Windows-App mit festem Startweg)
ALIASE = {
    "paint": ("Paint", ("mspaint",), ("paint", "mspaint", "malprogramm"), True),
    "word": ("Word", ("winword",), ("word", "winword", "microsoft word"), False),
    "excel": ("Excel", ("excel",), ("excel", "microsoft excel"), False),
    "outlook": ("Outlook", ("olk", "outlook"), ("outlook", "microsoft outlook"), False),
    "teams": ("Teams", ("ms-teams", "teams", "msteams"), ("teams", "microsoft teams", "ms teams"), False),
    "explorer": ("Explorer", ("explorer",), ("explorer", "datei-explorer", "windows explorer", "dateimanager"), True),
    "edge": ("Edge", ("msedge",), ("edge", "microsoft edge", "msedge"), True),
    "chrome": ("Chrome", ("chrome",), ("chrome", "google chrome"), False),
    "editor": ("Editor", ("notepad",), ("editor", "notepad", "texteditor", "windows editor"), True),
    "rechner": ("Rechner", ("calculatorapp", "calculator", "calc"), ("rechner", "taschenrechner", "calc", "calculator"), True),
    "einstellungen": ("Einstellungen", ("systemsettings",), ("einstellungen", "windows einstellungen", "systemeinstellungen", "settings"), True),
    "terminal": ("Terminal", ("windowsterminal", "wt"), ("terminal", "windows terminal"), True),
    "firefox": ("Firefox", ("firefox",), ("firefox", "mozilla firefox"), False),
    "spotify": ("Spotify", ("spotify",), ("spotify",), False),
    "whatsapp": ("WhatsApp", ("whatsapp", "whatsapp.root"), ("whatsapp", "whats app"), False),
    "claude": ("Claude", ("claude",), ("claude",), False),
    "chatgpt": ("ChatGPT", ("chatgpt",), ("chatgpt", "chat gpt"), False),
}

# Zielsprache
VERBEN = {"oeffne", "oeffnest", "oeffnet", "oeffnen", "starte", "startest", "start", "starten", "wechsel", "wechsle",
          "wechsele", "wechseln", "geh", "gehe", "spring", "springe", "zeig", "zeige", "zeigen", "hol", "hole",
          "bring", "bringe"}
INFINITIV = {"oeffnen", "starten", "aufmachen", "aufrufen", "anzeigen", "zeigen", "holen", "wechseln"}
MACH = {"mach", "mache", "ruf", "rufe"}                       # "mach X auf", "ruf X auf"
NACH_AUF = {"und", "bitte", "mal", "dann", "jetzt", "sofort"}
PRAEP = {"in", "im", "ins", "auf", "bei", "beim", "mit"}
FUELL = {"mir", "mal", "bitte", "doch", "schnell", "kurz", "jetzt", "gleich", "einmal", "nochmal", "noch", "gerne",
         "gern", "du", "den", "die", "das", "dem", "der", "des", "ein", "eine", "einen", "einem", "einer", "mein",
         "meine", "meinen", "meinem", "meiner", "unser", "unsere", "unseren", "unserem", "dann", "wieder", "sofort",
         "endlich", "uns", "auch", "zu", "zum", "zur", "in", "im", "ins", "auf", "nach", "zurueck", "app", "programm",
         "fenster", "neue", "neuen", "neues", "alte", "alten", "offene", "offenen", "aktuelle", "aktuellen", "eben",
         "sie", "vorne"}
FUELL_KORR = {"lieber", "besser", "eher", "stattdessen"}      # "öffne lieber Teams" = Korrektur
PRAEP_FUELL = {"der", "die", "das", "dem", "den", "des", "mein", "meinem", "meiner", "meinen", "unserem", "unserer",
               "einem", "einer", "app", "programm", "fenster", "neuen", "neue", "alten", "offenen", "aktuellen"}
ZURUECK_FUELL = {"mal", "bitte", "kurz", "wieder", "schnell", "jetzt", "gleich", "einmal", "nochmal", "noch", "doch",
                 "eben", "mir", "uns", "gerne", "gern"}
BEISPIEL = {"beispiel", "beispielsweise", "zumbeispiel", "bsp", "etwa"}

# Diktat: danach ist alles Nutztext
DIKTAT = {"schreib", "schreibe", "sag", "sage", "antworte", "frag", "frage", "diktiere", "notiere", "notier",
          "formuliere", "tipp", "tippe", "tippen"}
TIPP = {"tipp", "tippe", "tippen"}
PRONOMEN = {"ihm", "ihr", "ihnen", "ihn", "sie", "mir", "uns", "euch"}
DOPPELPUNKT_WORTE = {"betreff", "text", "inhalt", "nachricht", "folgendes", "folgende", "wortlaut"}
HANDLUNG = VERBEN | {"loesche", "loeschen", "sende", "schick", "schicke", "verschiebe", "kopiere", "leite",
                     "markiere", "klick", "klicke", "suche", "such", "antworte"}

# Korrekturen (längste Folge zuerst geprüft)
ABBRUCH = [("doch", "nicht"), ("lieber", "nicht"), ("besser", "nicht"), ("vergiss", "es"), ("vergiss", "das"),
           ("lass", "es"), ("lass", "das"), ("brich", "ab"), ("abbrechen",), ("egal",), ("auf", "keinen", "fall"),
           ("keinesfalls",)]
# Abbruch nur als Einwurf, also direkt vor einem Satzzeichen oder am Ende („Öffne Outlook. Stopp.“,
# „Nee, lass mal.“, „Halt, warte.“). Mitten im Satz sind es Füllwörter („öffne halt Outlook“, „warte, bis …“).
STOPP = [("lass", "mal"), ("stopp",), ("stop",), ("halt",)]       # vor Satzende oder Komma
STOPP_ENDE = [("warte",)]                                          # nur vor Satzende
KORREKTUR = [("ach", "nein"), ("ach", "nee"), ("aeh", "nein"), ("oder", "besser"), ("oder", "lieber"),
             ("doch", "lieber"), ("lieber", "doch"), ("ich", "meine"), ("ich", "meinte"), ("nein",), ("nee",),
             ("noe",), ("sondern",), ("stattdessen",), ("lieber",), ("besser",), ("eher",), ("quatsch",),
             ("falsch",), ("korrektur",)]

# Bildschirmwörter
ORT_ADJ = {}
for _stamm, _wert in (("link", "links"), ("recht", "rechts"), ("mittler", "mitte"), ("ober", "oben"),
                      ("unter", "unten"), ("erst", 1), ("zweit", 2), ("dritt", 3), ("viert", 4), ("primaer", 1)):
    for _end in ("e", "en", "er", "es"):
        ORT_ADJ[_stamm + _end] = _wert
ORT_ADJ["haupt"] = 1
SCHIRM = {"bildschirm", "bildschirms", "bildschirmen", "monitor", "monitors", "monitore", "display", "displays",
          "screen", "schirm"}
SCHIRM_WORT = {}
for _pre, _wert in (("haupt", 1), ("zweit", 2), ("dritt", 3), ("primaer", 1)):
    for _n in ("bildschirm", "bildschirms", "monitor", "monitors", "display", "screen"):
        SCHIRM_WORT[_pre + _n] = _wert
ZAHL = {"1": 1, "eins": 1, "2": 2, "zwei": 2, "3": 3, "drei": 3, "4": 4, "vier": 4}
BLANK_ORT = {"links": "links", "rechts": "rechts"}

# Kein unscharfer Abgleich für häufige Wörter, die einem App-Namen ähneln
GAENGIG = {"team", "termin", "termine", "terminen", "wort", "worte", "rechnen", "rechnung", "point", "chrom",
           "klaudia", "claudia", "edgar", "worden"}
# Verknüpfungen, die keine App sind
START_WEG = ("uninstall", "deinstall", "readme", "lies mich", "hilfe", "help", "documentation", "dokumentation",
             "website", "release notes", "license", "lizenz", "abgesichert", "safe mode", "debug")
MARKE = {"microsoft", "google", "mozilla", "adobe", "windows", "apple", "amazon", "the"}
# Titelwörter: nur unterscheidende Wörter
TITEL_STOP = {"fenster", "datei", "dateien", "dokument", "ordner", "neuer", "neues", "ohne", "titel", "unbenannt",
              "untitled", "microsoft", "windows", "google", "mozilla", "browser", "suche", "search", "startseite",
              "seite", "seiten", "weitere", "profil", "persoenlich", "privat", "arbeit", "about", "blank", "neuen",
              "neuer", "einstellungen", "nachricht", "posteingang", "inbox", "aktuell"}
GENERISCH = {"a:einstellungen", "a:editor", "a:terminal", "a:rechner"}   # auch Teil anderer Apps
PROZESS_WEG = {"applicationframehost", "svchost", "python", "pythonw", "java", "javaw", "electron", "cmd", "conhost",
               "rundll32", "dllhost", "searchhost", "shellexperiencehost", "textinputhost", "lockapp",
               "startmenuexperiencehost", "searchapp", "widgets", "zuruf"}


# ---------- Text ----------
_FALTEN = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "-": "", "'": "", "’": "", ".": "", "+": "plus"})
_LAUT = (("ph", "f"), ("ch", "k"), ("ck", "k"), ("c", "k"), ("qu", "kw"), ("th", "t"), ("dt", "t"), ("wh", "w"),
         ("oo", "u"), ("ou", "u"), ("ea", "i"), ("ee", "i"), ("ie", "i"), ("ei", "ai"), ("ae", "e"), ("oe", "o"),
         ("ue", "u"), ("y", "i"), ("tz", "z"))
_DOPPELT = re.compile(r"(.)\1+")
_NICHT_ALNUM = re.compile(r"[^0-9a-z]+")
_TOKEN = re.compile(r"[„“”\"«»‚‘]|(?<![\w])'|'(?![\w])"
                    r"|[0-9A-Za-zÀ-ÖØ-öø-ÿ]+(?:[-'’][0-9A-Za-zÀ-ÖØ-öø-ÿ]+)*\+*|[.,;:!?…]")
_ZB = re.compile(r"\bz\.\s*b\.", re.IGNORECASE)
_SATZENDE = {".", "!", "?", ";", "…"}
_ANF = set("„“”\"«»‚‘'")


def falten(s):
    """Klein, Umlaute ausgeschrieben, Bindestriche weg ("Datei-Explorer" -> "dateiexplorer")."""
    return s.lower().translate(_FALTEN)


def laut(s):
    """Grober Lautschlüssel gegen Transkriptionsfehler: "Outluk" = "Outlook", "Peint" = "Paint"."""
    s = _NICHT_ALNUM.sub("", s)
    for a, b in _LAUT:
        s = s.replace(a, b)
    return _DOPPELT.sub(r"\1", s)


def _abstand(a, b, grenze):
    """Editierabstand mit Vertauschung, bricht oberhalb der Grenze ab."""
    if abs(len(a) - len(b)) > grenze:
        return grenze + 1
    vor2, vor = None, list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        neu = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            k = 0 if a[i - 1] == b[j - 1] else 1
            neu[j] = min(vor[j] + 1, neu[j - 1] + 1, vor[j - 1] + k)
            if k and vor2 is not None and i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                neu[j] = min(neu[j], vor2[j - 2] + 1)
        if min(neu) > grenze:
            return grenze + 1
        vor2, vor = vor, neu
    return vor[-1]


def _erlaubt(n):
    return 0 if n <= 4 else 1 if n <= 7 else 2


def _beugungen(f):
    """Deutsche Endungen abstreifen: "Explorers" -> "explorer"."""
    if len(f) < 5:
        return ()
    return tuple(f[:-len(s)] for s in ("es", "en", "s", "n", "e") if f.endswith(s) and len(f) - len(s) >= 4)


def zerlegen(text, fertig=False):
    """Wörter und Satzzeichen; Wörter in Anführungszeichen sind als Zitat markiert ("x").
    Ein unfertiges letztes Wort (Text endet mitten im Wort) fällt weg."""
    text = _ZB.sub(" zumbeispiel ", text or "")
    out = []
    zitat = False
    for m in _TOKEN.finditer(text):
        t = m.group()
        if t in _ANF:
            zitat = not zitat
            continue
        if t[0].isalnum():
            out.append((falten(t), "x" if zitat else "w", t))
        else:
            out.append((t, "p", t))
    if not fertig and out and out[-1][1] != "p" and text and (text[-1].isalnum() or text[-1] in "-'’"):
        out.pop()
    return out


def orte(layout):
    """Lage jedes Bildschirms als Wort (gleiche Regel wie desktop.places): links/Mitte n/rechts oder oben/unten."""
    n = len(layout)
    if n < 2:
        return ["einziger Bildschirm"] * n
    xs = [x + w / 2 for x, y, w, h in layout]
    ys = [y + h / 2 for x, y, w, h in layout]
    use_x = max(xs) - min(xs) >= max(ys) - min(ys)
    keys = xs if use_x else ys
    order = sorted(range(n), key=lambda i: keys[i])
    first, last = ("links", "rechts") if use_x else ("oben", "unten")
    out = [""] * n
    for rank, i in enumerate(order):
        out[i] = first if rank == 0 else last if rank == n - 1 else f"Mitte {rank}"
    return out


# ---------- Echte Quellen (nur lesend) ----------
def _user32():
    import ctypes
    from ctypes import wintypes as wt
    u = ctypes.WinDLL("user32")
    k = ctypes.WinDLL("kernel32")
    H = wt.HWND
    u.EnumWindows.argtypes = [ctypes.c_void_p, wt.LPARAM]
    u.EnumChildWindows.argtypes = [H, ctypes.c_void_p, wt.LPARAM]
    u.GetWindowTextLengthW.argtypes = [H]
    u.GetWindowTextW.argtypes = [H, wt.LPWSTR, ctypes.c_int]
    u.IsWindowVisible.argtypes = [H]
    u.IsIconic.argtypes = [H]
    u.GetWindow.argtypes = [H, wt.UINT]
    u.GetWindow.restype = H
    u.GetWindowLongW.argtypes = [H, ctypes.c_int]
    u.GetForegroundWindow.restype = H
    u.GetWindowThreadProcessId.argtypes = [H, ctypes.POINTER(wt.DWORD)]
    u.MonitorFromWindow.argtypes = [H, wt.DWORD]
    u.MonitorFromWindow.restype = ctypes.c_void_p
    u.EnumDisplayMonitors.argtypes = [wt.HDC, ctypes.c_void_p, ctypes.c_void_p, wt.LPARAM]
    u.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    k.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k.OpenProcess.restype = wt.HANDLE
    k.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    k.CloseHandle.argtypes = [wt.HANDLE]
    return ctypes, wt, u, k


def _bildschirme(ctypes, wt, u):
    """[(HMONITOR, (x, y, w, h))], Hauptbildschirm zuerst – dieselbe Nummerierung wie Zuruf.exe."""
    class Info(ctypes.Structure):
        _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]
    liste = []
    proto = ctypes.WINFUNCTYPE(wt.BOOL, ctypes.c_void_p, wt.HDC, ctypes.c_void_p, wt.LPARAM)

    def je(hm, _dc, _r, _p):
        mi = Info(cbSize=ctypes.sizeof(Info))
        if u.GetMonitorInfoW(hm, ctypes.byref(mi)):
            r = mi.rcMonitor
            eintrag = (hm, (r.left, r.top, r.right - r.left, r.bottom - r.top))
            if mi.dwFlags & 1:                      # MONITORINFOF_PRIMARY
                liste.insert(0, eintrag)
            else:
                liste.append(eintrag)
        return True
    cb = proto(je)
    u.EnumDisplayMonitors(None, None, cb, 0)
    return liste


def monitore_lesen():
    """Bildschirmflächen (x, y, w, h), Index 0 = Hauptbildschirm."""
    ctypes, wt, u, _ = _user32()
    return [r for _, r in _bildschirme(ctypes, wt, u)]


def fenster_lesen():
    """Offene Hauptfenster wie in der Taskleiste. Nur lesend; Titel bleiben im Speicher dieses Prozesses."""
    ctypes, wt, u, k = _user32()
    try:
        dwm = ctypes.WinDLL("dwmapi")
        dwm.DwmGetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
    except OSError:
        dwm = None
    nummer = {hm: i + 1 for i, (hm, _) in enumerate(_bildschirme(ctypes, wt, u))}
    vorne = u.GetForegroundWindow()
    eigen = os.getpid()
    namen = {}
    zeilen = []
    proto = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def pid_von(h):
        p = wt.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(p))
        return p.value

    def name_von(pid):
        if pid not in namen:
            name = ""
            hp = k.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
            if hp:
                try:
                    buf = ctypes.create_unicode_buffer(520)
                    n = wt.DWORD(520)
                    if k.QueryFullProcessImageNameW(hp, 0, buf, ctypes.byref(n)):
                        name = os.path.basename(buf.value)
                finally:
                    k.CloseHandle(hp)
            namen[pid] = name
        return namen[pid]

    def verdeckt(h):                                        # DWMWA_CLOAKED: anderer Desktop, ruhende Store-App
        if not dwm:
            return False
        v = wt.DWORD()
        return dwm.DwmGetWindowAttribute(h, 14, ctypes.byref(v), 4) == 0 and v.value != 0

    def je(h, _):
        if not u.IsWindowVisible(h) or u.GetWindow(h, 4) or u.GetWindowLongW(h, -20) & 0x80:
            return True                                     # unsichtbar, Unterfenster, Werkzeugfenster
        n = u.GetWindowTextLengthW(h)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(h, buf, n + 1)
        titel = buf.value.strip()
        if not titel or titel == "Program Manager" or verdeckt(h):
            return True
        pid = pid_von(h)
        if pid == eigen:
            return True
        name = name_von(pid)
        if name.lower() == "applicationframehost.exe":       # Store-App: das echte Programm ist ein Kindfenster
            gefunden = []

            def kind(c, _):
                cp = pid_von(c)
                if cp != pid:
                    gefunden.append(cp)
                    return False
                return True
            u.EnumChildWindows(h, proto(kind), 0)
            if gefunden:
                name = name_von(gefunden[0]) or name
        hm = u.MonitorFromWindow(h, 2)                      # MONITOR_DEFAULTTONEAREST, bei minimiert: letzte Lage
        zeilen.append({"hwnd": int(h), "pid": pid, "prozess": name, "titel": titel,
                       "sichtbar": not u.IsIconic(h), "vorne": h == vorne, "monitor": nummer.get(hm)})
        return True
    u.EnumWindows(proto(je), 0)
    return zeilen


_START = None
_START_LOCK = threading.Lock()


def start_lesen():
    """Namen der Startmenü-Verknüpfungen (ProgramData und AppData), einmal pro Prozess gelesen."""
    global _START
    with _START_LOCK:
        if _START is None:
            namen = []
            for basis in (os.environ.get("PROGRAMDATA"), os.environ.get("APPDATA")):
                if not basis:
                    continue
                wurzel = os.path.join(basis, "Microsoft", "Windows", "Start Menu", "Programs")
                for _, _, dateien in os.walk(wurzel):
                    namen += [d[:-4] for d in dateien if d.lower().endswith(".lnk")]
            _START = namen
        return list(_START)


# ---------- Index ----------
class _Eintrag:
    __slots__ = ("appid", "art", "mehrwort", "hwnd")

    def __init__(self, appid, art, mehrwort=False, hwnd=None):
        self.appid, self.art, self.mehrwort, self.hwnd = appid, art, mehrwort, hwnd


class _App:
    __slots__ = ("name", "eingebaut", "start", "schluessel")

    def __init__(self, name, eingebaut=False):
        self.name, self.eingebaut, self.start, self.schluessel = name, eingebaut, False, set()


class _Fenster:
    __slots__ = ("hwnd", "pid", "appid", "sichtbar", "vorne", "monitor", "z", "woerter", "teile")


_RANG = {"alias": 0, "prozess": 1, "start": 2}
_TEILE = re.compile(r"\s[-–—|·]\s")
_WORT = re.compile(r"[0-9A-Za-zÀ-ÖØ-öø-ÿ]+")


class _Bild:
    """Unveränderlicher Schnappschuss einer Äußerung: Apps, Fenster, Bildschirme, Suchindex."""

    def __init__(self, fenster, start, layout):
        self.layout = [tuple(r) for r in layout or []]
        self.orte = orte(self.layout)
        self.apps = {}
        self.genau = {}          # Lautschlüssel -> _Eintrag (Alias, Prozess, Verknüpfung)
        self.token = {}          # unterscheidendes Wort einer Verknüpfung -> _Eintrag (nur genau)
        self.titel = {}          # Titelwort -> [_Eintrag] (nur genau, nur Abgleich)
        self.unscharf = {}       # erster Buchstabe -> [(Schlüssel, _Eintrag)]
        self.cache = {}
        prozess_app = {}
        for aid, (name, procs, worte, eingebaut) in ALIASE.items():
            appid = "a:" + aid
            app = self.apps[appid] = _App(name, eingebaut)
            for p in procs:
                prozess_app[p] = appid
            for w in worte:
                key = laut(falten(w.replace(" ", "")))
                app.schluessel.add(key)
                self._neu(key, _Eintrag(appid, "alias", " " in w), unscharf=True)
        for name in start or []:
            self._verknuepfung(str(name))
        self.fenster = []
        for z, f in enumerate(fenster or []):
            proc = os.path.basename(str(f.get("prozess") or "")).lower()
            proc = proc[:-4] if proc.endswith(".exe") else proc
            w = _Fenster()
            w.hwnd, w.pid, w.z = f.get("hwnd"), f.get("pid"), z
            w.sichtbar = bool(f.get("sichtbar", True))
            w.vorne = bool(f.get("vorne", False))
            w.monitor = f.get("monitor")
            titel = str(f.get("titel") or "")
            w.teile = {laut(falten(t)) for t in _TEILE.split(titel) if t.strip()}
            w.woerter = {laut(falten(t)) for t in _WORT.findall(titel)
                         if len(t) >= 5 and falten(t) not in TITEL_STOP}
            w.appid = prozess_app.get(proc)
            if w.appid is None and proc:
                stamm = proc.rstrip("0123456789")
                key = laut(falten(stamm))
                if stamm not in PROZESS_WEG and len(key) >= 4 and stamm not in GAENGIG:
                    w.appid = "x:" + key
                    if w.appid not in self.apps:
                        self.apps[w.appid] = _App(stamm[:1].upper() + stamm[1:])
                    self.apps[w.appid].schluessel.add(key)
                    self._neu(key, _Eintrag(w.appid, "prozess"), unscharf=True)
            self.fenster.append(w)
            for key in w.woerter:
                self.titel.setdefault(key, []).append(_Eintrag(w.appid, "titel", hwnd=w.hwnd))

    def _neu(self, key, e, unscharf=False):
        alt = self.genau.get(key)
        if alt is None or _RANG[e.art] < _RANG[alt.art]:
            self.genau[key] = e
        elif alt.appid == e.appid and e.mehrwort:
            alt.mehrwort = True                              # "chatgpt" und "chat gpt": getrennt gesprochen ist richtig
        if unscharf and len(key) >= 5:
            self.unscharf.setdefault(key[0], []).append((key, e))

    def _verknuepfung(self, name):
        roh = re.sub(r"\(.*?\)", " ", name).strip()
        if not roh or any(s in roh.lower() for s in START_WEG):
            return
        woerter = [falten(t) for t in _WORT.findall(roh.replace("+", " plus "))]
        if not woerter:
            return
        key = laut("".join(woerter))
        if len(key) < 3:
            return
        # Einzelwort nur bei "Marke + Name" oder "Name + Version" ("Microsoft Teams", "Blender 5.2"),
        # nicht "Notepad++" -> Editor oder "Computer Management" -> "Computer"
        rest = [w for w in woerter if w not in MARKE and not w.isdigit()]
        tok = laut(rest[0]) if len(woerter) > 1 and len(rest) == 1 and len(rest[0]) >= 5 \
            and rest[0] not in GAENGIG else None
        appid = None
        for aid in ALIASE:
            s = self.apps["a:" + aid].schluessel
            if key in s or (tok and tok in s):
                appid = "a:" + aid
                break
        if appid is None:
            appid = "x:" + key
            if appid not in self.apps:
                self.apps[appid] = _App(" ".join(roh.split())[:40])
        app = self.apps[appid]
        app.start = True
        app.schluessel.add(key)
        self._neu(key, _Eintrag(appid, "start", len(woerter) > 1))
        if tok and tok not in self.genau and tok not in self.token:
            self.token[tok] = _Eintrag(appid, "start")

    def suche(self, woerter):
        """Bis zu drei Wörter ab einer Stelle -> (_Eintrag, verbrauchte Wörter, Güte) oder None."""
        r = self.cache.get(woerter, 0)
        if r != 0:
            return r
        r = self._suche(woerter)
        if len(self.cache) > 4000:
            self.cache.clear()
        self.cache[woerter] = r
        return r

    def _suche(self, woerter):
        for n in range(len(woerter), 0, -1):
            e = self.genau.get(laut("".join(woerter[:n])))
            if e:
                return e, n, 1.0 if n == 1 or e.mehrwort else 0.85
        f = woerter[0]
        for b in _beugungen(f):
            e = self.genau.get(laut(b))
            if e:
                return e, 1, 0.95
        e = self.token.get(laut(f))
        if e:
            return e, 1, 0.7
        for k in (f,) + _beugungen(f):
            t = self.titel.get(laut(k))
            if t:
                return t[0], 1, 0.55 if len(t) == 1 else 0.45
        if f in GAENGIG:
            return None
        best = None
        for n in (1, 2):
            if n > len(woerter):
                break
            key = laut("".join(woerter[:n]))
            if len(key) < 4:
                continue
            for k, e in self.unscharf.get(key[0], ()):
                grenze = _erlaubt(max(len(key), len(k)))
                d = _abstand(key, k, grenze)
                if d <= grenze and (best is None or d < best[0]):
                    best = (d, e, n)
        if best:
            return best[1], best[2], 0.8 if best[0] == 1 else 0.65
        return None


# ---------- Auswertung ----------
class _Kandidat:
    __slots__ = ("eintrag", "von", "bis", "q", "wort", "korr", "praep")

    def __init__(self, eintrag, von, bis, q, wort, korr=False):
        self.eintrag, self.von, self.bis, self.q, self.wort, self.korr = eintrag, von, bis, q, wort, korr
        self.praep = False       # nur über "in/im/mit/…" gefunden


class _Bs:
    """Ein genannter Bildschirm: ("n", 2) oder ("ort", "links")."""
    __slots__ = ("wert", "laenge", "art", "wort")

    def __init__(self, wert, laenge, art, wort):
        self.wert, self.laenge, self.art, self.wort = wert, laenge, art, wort


def _bs_an(T, i):
    f = T[i][0]
    nxt = T[i + 1][0] if i + 1 < len(T) and T[i + 1][1] == "w" else None
    if f in SCHIRM_WORT:
        return _Bs(SCHIRM_WORT[f], 1, "voll", T[i][2])
    if f in ORT_ADJ and nxt in SCHIRM:
        return _Bs(ORT_ADJ[f], 2, "voll", T[i][2] + " " + T[i + 1][2])
    if f in SCHIRM and nxt is not None:
        j = i + 1 + (nxt == "nummer")
        if j < len(T) and T[j][1] == "w" and T[j][0] in ZAHL:
            return _Bs(ZAHL[T[j][0]], j - i + 1, "voll", T[i][2] + " " + T[j][2])
    if f in ORT_ADJ:
        return _Bs(ORT_ADJ[f], 1, "adj", T[i][2])
    if f in BLANK_ORT:
        return _Bs(BLANK_ORT[f], 1, "bare", T[i][2])
    return None


class _Zustand:
    def __init__(self):
        self.ziel = None
        self.auch = []
        self.aus = set()
        self.bs = None
        self.bs_korr = False
        self.offen = 0            # Korrekturfenster: so viele Wörter darf der Ersatz noch kommen
        self.vorher = False       # es gab schon ein Ziel, das ersetzt, ausgeschlossen oder abgebrochen wurde
        self.satz = 0
        self.ziel_satz = -1

    def setze(self, k):
        if k.eintrag.appid in self.aus:
            return
        if self.offen or k.korr:
            if self.ziel is not None and self.ziel.eintrag.appid != k.eintrag.appid:
                self.vorher = True
            k.korr = self.vorher
            self.ziel, self.offen = k, 0
            self.ziel_satz = self.satz
        elif self.ziel is None:
            k.korr = self.vorher
            self.ziel, self.ziel_satz = k, self.satz
        elif k.eintrag.appid != self.ziel.eintrag.appid and all(a.eintrag.appid != k.eintrag.appid for a in self.auch):
            self.auch.append(k)

    def bildschirm(self, b):
        if self.offen and self.bs is not None:
            self.bs, self.bs_korr, self.offen = b, True, 0
        elif self.bs is None:
            self.bs = b

    def ausschliessen(self, appid):
        self.aus.add(appid)
        self.vorher = True
        if self.ziel is not None and self.ziel.eintrag.appid == appid:
            self.ziel = None
        self.auch = [a for a in self.auch if a.eintrag.appid != appid]

    def abbrechen(self):
        if self.ziel is not None or self.bs is not None:
            self.vorher = True
        self.ziel, self.auch, self.bs, self.offen = None, [], None, 0


def _schluss(T, j, fertig, komma):
    """Kommt bei j nur noch ein Satzzeichen (Satzende, bei komma=True auch Komma) oder, fertig, gar nichts?"""
    if j >= len(T):
        return fertig
    f, art, _ = T[j]
    return art == "p" and (f in _SATZENDE or (komma and f == ","))


def _folge(T, i, liste):
    for seq in liste:
        if i + len(seq) <= len(T) and all(T[i + k][1] == "w" and T[i + k][0] == seq[k] for k in range(len(seq))):
            return len(seq)
    return 0


class Erkenner:
    """Lokaler Ort-Erkenner für den Vorlauf. Quellen injizierbar (Liste oder Funktion), Standard = Windows."""

    def __init__(self, fenster=None, start=None, monitore=None):
        self._q_fenster = self._quelle(fenster, fenster_lesen)
        self._q_start = self._quelle(start, start_lesen)
        self._q_monitore = self._quelle(monitore, monitore_lesen)
        self._bild = _Bild((), (), ())          # nur Aliasse, bis neu() gelaufen ist
        self._letzt = None                      # (Text, fertig, Bild, Ort, Info)

    @staticmethod
    def _quelle(q, standard):
        if q is None:
            return standard
        return q if callable(q) else (lambda: q)

    # --- öffentliche API ---
    def neu(self):
        """Neue Äußerung: Fenster und Bildschirme frisch lesen (Startmenü bleibt gecacht)."""
        try:
            layout = list(self._q_monitore() or [])
        except Exception:
            layout = []
        try:
            fenster = list(self._q_fenster() or [])
        except Exception:
            fenster = []
        try:
            start = self._q_start() or []
        except Exception:
            start = []
        self._bild = _Bild(fenster, start, layout)
        self._letzt = None

    def text(self, teiltext, fertig=False):
        """Bestes Ziel im aktuellen Teiltext oder None. fertig=True: auch das letzte Wort zählt."""
        bild = self._bild
        letzt = self._letzt
        if letzt and letzt[0] == teiltext and letzt[1] == fertig and letzt[2] is bild:
            return letzt[3]
        try:
            ort, info = self._auswerten(teiltext, fertig, bild)
        except Exception:                                    # der Vorlauf darf den Hauptweg nie stören
            ort, info = None, None
        self._letzt = (teiltext, fertig, bild, ort, info)
        return ort

    def hinweis(self):
        """Eine kurze Zeile für das Modell: nur App, Bildschirm, sichtbar/vorne. Nie Titel oder Inhalte."""
        if not self._letzt or not self._letzt[3]:
            return None
        o, info = self._letzt[3], self._letzt[4]
        kopf = "Vorlauf (lokal, unbestätigt): "
        if o.art == "monitor":
            return kopf + f"gemeint ist vermutlich Bildschirm {o.monitor}{info['wo']}."
        if o.art == "fenster":
            s = "Fenster offen" if o.sichtbar else "Fenster offen, aber minimiert"
            wm = info["fenster_monitor"]
            if wm:
                s += f" auf Bildschirm {wm}{info['fwo']}"
            if o.sichtbar:
                s += ", im Vordergrund" if o.vorne else ", nicht im Vordergrund"
            if info["genannt"] and info["genannt"] != wm:
                s += f"; genannt wurde Bildschirm {info['genannt']}{info['wo']}"
            if info["anzahl"] > 1:
                s += f"; {info['anzahl']} Fenster dieser App offen"
        else:
            s = "kein Fenster offen, " + ("Startmenü-Eintrag vorhanden" if info["start"] else
                                          "Windows-App" if info["eingebaut"] else "kein Startmenü-Eintrag gefunden")
            if info["genannt"]:
                s += f"; genannt wurde Bildschirm {info['genannt']}{info['wo']}"
        zeile = kopf + f"Ziel vermutlich {o.app} – {s}."
        if info["auch"]:
            zeile += " Außerdem genannt: " + ", ".join(info["auch"]) + "."
        return zeile

    def anzeige(self):
        """Ehrliche Insel-Zeile, z. B. "Outlook · links gefunden" / "Paint · Startweg gefunden". Nie "erledigt"."""
        if not self._letzt or not self._letzt[3]:
            return None
        o, info = self._letzt[3], self._letzt[4]
        lage = info["lage"]
        if o.art == "monitor":
            return f"Bildschirm {lage or o.monitor}"
        if o.art == "fenster":
            if not o.sichtbar:
                return f"{o.app} · minimiert gefunden"
            return f"{o.app} · {lage} gefunden" if lage else f"{o.app} · gefunden"
        return f"{o.app} · Startweg gefunden" if info["start"] or info["eingebaut"] else f"{o.app} · nicht offen"

    # --- intern ---
    def _auswerten(self, text, fertig, bild):
        T = zerlegen(text, fertig)
        st = _Zustand()
        n = len(T)
        tipp_danach = False
        i = 0
        while i < n:
            f, art, roh = T[i]
            if art == "x":                                   # Zitat: nie Ziel, trennt Wortgruppen
                i += 1
                continue
            if art == "p":
                if f == ":" and i > 0 and T[i - 1][0] in DOPPELPUNKT_WORTE:
                    break                                    # ab hier Diktat
                st.satz += 1
                i += 1
                continue
            m = _folge(T, i, STOPP)
            if not (m and _schluss(T, i + m, fertig, komma=True)):
                m = _folge(T, i, STOPP_ENDE)
                m = m if m and _schluss(T, i + m, fertig, komma=False) else 0
            if m:
                st.abbrechen()                               # „Öffne Outlook. Stopp.“
                i += m
                continue
            m = _folge(T, i, ABBRUCH)
            if m:
                aus = self._ziel_nach(T, i + m, bild, fertig) if T[i + m - 1][0] == "nicht" else None
                if aus:                                      # "doch nicht in Outlook, sondern …"
                    st.ausschliessen(aus.eintrag.appid)
                    i = aus.bis
                else:
                    st.abbrechen()
                    i += m
                continue
            m = _folge(T, i, KORREKTUR)
            if m:
                if fertig and all(t[1] == "p" for t in T[i + m:]):
                    st.abbrechen()                           # „Öffne Outlook. Nein.“: Korrektur ohne Ersatz
                else:
                    st.offen = 5
                i += m
                continue
            if f == "nicht":
                j = i + 1
                if j < n and T[j][1] == "w" and T[j][0] == "nur":
                    i = j + 1                                # "nicht nur in X" schließt nichts aus
                    continue
                if j < n and T[j][1] == "w" and T[j][0] == "mehr":
                    j += 1
                aus = self._ziel_nach(T, j, bild, fertig)
                if aus:
                    st.ausschliessen(aus.eintrag.appid)
                    i = aus.bis
                    continue
                if ((j < n and T[j][1] == "p") or (j >= n and fertig)) and st.ziel is not None \
                        and st.ziel_satz == st.satz:
                    st.abbrechen()                           # "Öffne Outlook nicht."
                i += 1
                continue
            if f in DIKTAT:
                if i + 1 >= n:
                    break                                    # was folgt, ist noch offen
                nf = T[i + 1][0]
                if f in TIPP and nf in PRAEP:
                    tipp_danach = True                       # „Tippe in Teams: …“
                    i += 1
                    continue
                if f in ("sag", "sage") and nf == "mal" and T[i + 1][1] == "w":
                    i += 2                                   # „Sag mal, …“ ist kein Diktat
                    continue
                # Ab hier Nutztext, auch ohne Doppelpunkt („Schreib Jana, öffne Outlook …“). Ein Ort zählt nur,
                # wenn er gleich danach mit Präposition kommt: „Schreib in Word …“, „Sag Jana in Teams, dass …“.
                j = i + 1
                while j < min(n, i + 3) and T[j][1] == "w" and T[j][0] not in PRAEP and T[j][0] not in HANDLUNG \
                        and T[j][0] not in PRONOMEN and T[j][0] != "dass":
                    j += 1
                if j < n and T[j][1] == "w" and T[j][0] in PRAEP:
                    k = self._ausloeser(T, j, bild, st, fertig)
                    if isinstance(k, _Kandidat):
                        st.setze(k)
                break
            b = _bs_an(T, i)
            if b and (b.art == "voll" or (st.offen and (st.bs is not None or st.ziel is not None))):
                st.bildschirm(b)
                i += b.laenge
                continue
            k = self._ausloeser(T, i, bild, st, fertig)
            if k == "aus":
                i += 1
                continue
            if k:
                st.setze(k)
                i = k.bis
                b = _bs_an(T, i) if i < n and T[i][1] == "w" else None
                if b and b.art == "bare":                    # "Outlook links"
                    st.bildschirm(b)
                    i += b.laenge
                if tipp_danach:
                    break
                continue
            if st.offen:
                k = self._app_an(T, i, bild)                 # "ach nein, Teams"
                if k:
                    k.q *= 0.85
                    st.setze(k)
                    i = k.bis
                    continue
                st.offen -= 1
            i += 1
        woerter = {laut(t[0]) for t in T if t[1] == "w" and len(t[0]) >= 5}
        return self._ergebnis(st, bild, woerter)

    def _app_an(self, T, j, bild):
        if j >= len(T) or T[j][1] != "w":
            return None
        woerter = []
        for f, art, _ in T[j:j + 3]:
            if art != "w":
                break
            woerter.append(f)
        r = bild.suche(tuple(woerter))
        if not r:
            return None
        e, m, q = r
        return _Kandidat(e, j, j + m, q, " ".join(t[2] for t in T[j:j + m]))

    def _beispiel(self, T, von, bis):
        return any(t[1] == "w" and t[0] in BEISPIEL for t in T[max(0, von - 3):bis + 3])

    def _ziel_nach(self, T, j, bild, fertig):
        """Für "nicht (in) X" und "doch nicht X": Ziel direkt danach (ohne Auslöser) oder None."""
        n = len(T)
        if j < n and T[j][1] == "w" and T[j][0] in PRAEP:
            j += 1
        s = 0
        while j < n and s < 3 and T[j][1] == "w" and T[j][0] in PRAEP_FUELL:
            j += 1
            s += 1
        return self._app_an(T, j, bild)

    def _ausloeser(self, T, i, bild, st, fertig):
        k = self._ausloeser_roh(T, i, bild, st, fertig)
        if isinstance(k, _Kandidat) and k.eintrag.appid in GENERISCH:
            j = k.bis                                        # "die Einstellungen in Outlook" = Outlook
            if j < len(T) and T[j][1] == "w" and T[j][0] in ("von", "in", "im", "bei", "beim", "der", "des"):
                j += 1
                while j < len(T) and T[j][1] == "w" and T[j][0] in PRAEP_FUELL:
                    j += 1
                k2 = self._app_an(T, j, bild)
                if k2 and k2.eintrag.appid not in GENERISCH:
                    k2.q *= 0.9
                    k2.korr = k.korr
                    return k2
        return k

    def _ausloeser_roh(self, T, i, bild, st, fertig):
        n = len(T)
        f = T[i][0]
        if f in INFINITIV:                                   # "Kannst du Paint öffnen"
            j = i - 1
            nein = False
            while j >= 0 and T[j][1] == "w" and (T[j][0] in ZURUECK_FUELL or T[j][0] == "nicht"):
                nein = nein or T[j][0] == "nicht"
                j -= 1
            if j >= 0 and T[j][1] == "w":
                for s in (j - 2, j - 1, j):
                    if s < 0:
                        continue
                    k = self._app_an(T, s, bild)
                    if k and k.bis == j + 1 and not self._beispiel(T, k.von, k.bis):
                        if nein:
                            st.ausschliessen(k.eintrag.appid)
                            return "aus"
                        if st.ziel is None or st.ziel.eintrag.appid != k.eintrag.appid:
                            k.q *= 0.95
                            k.bis = i + 1
                            return k
                        return None
        if f in VERBEN or f in MACH:
            j = i + 1
            korr = False
            s = 0
            while j < n and s < 6 and T[j][1] == "w":
                b = _bs_an(T, j)
                if b and b.art == "voll":
                    st.bildschirm(b)
                    j += b.laenge
                    continue
                if T[j][0] in FUELL_KORR:
                    korr = True
                elif T[j][0] not in FUELL:
                    break
                j += 1
                s += 1
            k = self._app_an(T, j, bild)
            if not k or self._beispiel(T, i, k.bis):
                return None
            if f in MACH:                                    # nur "mach X auf" / "ruf X auf"
                e = k.bis
                while e < n and T[e][1] == "w" and T[e][0] in ZURUECK_FUELL:
                    e += 1
                schluss = (e + 1 >= n and fertig) or (e + 1 < n and (T[e + 1][1] == "p" or T[e + 1][0] in NACH_AUF))
                if not (e < n and T[e][0] == "auf" and schluss):
                    return None
            k.korr = korr
            return k
        if f in PRAEP:
            if i > 0 and T[i - 1][1] == "w" and T[i - 1][0] in ("wie", "als"):
                return None                                  # "so wie in Outlook" = Vergleich
            j = i + 1
            s = 0
            while j < n and s < 3 and T[j][1] == "w":
                b = _bs_an(T, j)
                if b and (b.art == "voll" or (b.art == "adj" and st.offen and st.bs is not None)):
                    st.bildschirm(b)
                    return None
                if T[j][0] not in PRAEP_FUELL:
                    break
                j += 1
                s += 1
            k = self._app_an(T, j, bild)
            if not k or self._beispiel(T, i, k.bis):
                return None
            k.q *= 0.9
            k.praep = True
            return k
        return None

    def _ergebnis(self, st, bild, woerter):
        genannt = None
        if st.bs is not None:
            w = st.bs.wert
            if isinstance(w, int):
                genannt = w if 1 <= w <= len(bild.layout) else None
            else:
                for idx, o in enumerate(bild.orte):
                    if o == w or (w == "mitte" and o.startswith("Mitte")):
                        genannt = idx + 1
                        break

        def wo(m):
            return f" ({bild.orte[m - 1]})" if m and len(bild.layout) > 1 and 0 < m <= len(bild.orte) else ""

        def lage(m):
            if not m or len(bild.layout) < 2 or not 0 < m <= len(bild.orte):
                return ""
            o = bild.orte[m - 1]
            return "Mitte" if o.startswith("Mitte") else o
        info = {"genannt": genannt, "wo": wo(genannt), "fenster_monitor": None, "fwo": "", "anzahl": 0,
                "start": False, "eingebaut": False, "auch": [], "lage": ""}
        if st.ziel is None:
            if genannt is None:
                return None, info
            info["lage"] = lage(genannt)
            return Ort("", "monitor", None, None, genannt, True, False, st.bs.wort, 0.8, "monitor"), info
        k = st.ziel
        e = k.eintrag
        app = bild.apps.get(e.appid) if e.appid else None
        if e.art == "titel":
            kand = [w for w in bild.fenster if w.hwnd == e.hwnd]
            name = app.name if app else "Fenster"
        else:
            kand = [w for w in bild.fenster if w.appid == e.appid or (app and app.schluessel & w.teile)]
            name = app.name
        q = k.q
        wort_set = woerter if len(kand) > 1 else None
        best = None
        if kand:
            def punkte(w):
                p = 3 if w.appid == e.appid else 0
                p += 4 if genannt and w.monitor == genannt else 0
                p += 2 if w.vorne else 0
                p += 1 if w.sichtbar else 0
                p += 1.5 if wort_set and (w.woerter & wort_set) else 0
                return p
            bewertet = sorted(((punkte(w), w.z, w) for w in kand), key=lambda t: (-t[0], t[1]))
            best = bewertet[0][2]
            if len(bewertet) > 1 and bewertet[1][0] == bewertet[0][0]:
                q *= 0.75                                    # zwei gleich gute Fenster
            if not best.sichtbar:
                q *= 0.95
        else:
            q *= 0.9 if app and app.start else 0.85 if app and app.eingebaut else 0.5
            if k.praep:
                q *= 0.8                                     # "mit Python …": nicht offen, nur Präposition
        if st.offen:
            q *= 0.6                                         # Korrektur angekündigt, Ersatz fehlt noch
        q = round(max(0.0, min(1.0, q)), 2)
        if q < 0.5:
            return None, info
        grund = "korrigiert" if (k.korr or st.bs_korr) else "ziel"
        info["auch"] = [bild.apps[a.eintrag.appid].name for a in st.auch
                        if a.eintrag.appid in bild.apps and bild.apps[a.eintrag.appid].name != name]
        if best is not None:
            mon = genannt or best.monitor
            info.update(fenster_monitor=best.monitor, fwo=wo(best.monitor), anzahl=len(kand), lage=lage(mon))
            return Ort(name, "fenster", best.hwnd, best.pid, mon, best.sichtbar, best.vorne, k.wort, q, grund), info
        info.update(start=bool(app and app.start), eingebaut=bool(app and app.eingebaut), lage=lage(genannt))
        return Ort(name, "start", None, None, genannt, False, False, k.wort, q, grund), info
