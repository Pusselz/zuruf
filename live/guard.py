"""Schutzstufen und Freigaben für Zuruf Live.

Stufen (Einstellung "mode"):
  sicher  Freigabe-Karte vor unumkehrbaren Aktionen und vor lokalen Risiko-Regeln von Zuruf.exe.
  voll    Voller Zugriff: lokale Risiko-Regeln fragen nicht mehr, unumkehrbare Aktionen schon.
  yolo    keine Freigabe-Karten. Gilt nur bis zum Neustart (aus der Datei gelesen wird "sicher").
Immer (alle Stufen): Esc Esc stoppt, eigene Eingabe unterbricht, Admin-Fenster und reservierte
Tasten sind gesperrt, Sicherheitsprüfungen der OpenAI-API brauchen eine Freigabe-Karte.
Einstellungen: %LOCALAPPDATA%\\Zuruf\\live-settings.json, z. B. {"mode": "voll", "cursor": true, "tag": "…"}.
Eine Stufe außer "sicher" gilt nur mit gültigem "tag" (HMAC-SHA256 über die Stufe); der Schlüssel liegt
DPAPI-geschützt (nur dieser Windows-Benutzer) in live-settings.key. Ohne gültiges tag -> "sicher".
"""
import ctypes
import hashlib
import hmac
import json
import os
import queue
import re
import threading
import time
from pathlib import Path

SETTINGS = Path(os.environ.get("LOCALAPPDATA", ".")) / "Zuruf" / "live-settings.json"
KEY = SETTINGS.with_name("live-settings.key")
MODES = ("sicher", "voll", "yolo")
DEFAULTS = {"mode": "sicher", "cursor": True}
UNCHECKED = "Ziel nicht prüfbar"
UNCHECKED_VOLL = "Ziel nicht prüfbar – ohne Karte (Voller Zugriff)"


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data, protect):
    """CryptProtectData/CryptUnprotectData (Benutzerbereich, ohne Rückfrage). Fehler -> OSError."""
    crypt, kernel = ctypes.WinDLL("crypt32"), ctypes.WinDLL("kernel32")
    buf = ctypes.create_string_buffer(data, len(data))
    src, out = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), _Blob()
    fn = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(out)):    # 1 = UI_FORBIDDEN
        raise OSError("DPAPI")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def _key(create=False):
    """32-Byte-Schlüssel für das tag; fehlt oder kaputt -> None (create: neu anlegen)."""
    try:
        key = _dpapi(KEY.read_bytes(), False)
        if len(key) == 32:
            return key
    except OSError:
        pass
    if not create:
        return None
    try:
        key = os.urandom(32)
        KEY.parent.mkdir(parents=True, exist_ok=True)
        KEY.write_bytes(_dpapi(key, True))
        return key
    except OSError:
        return None


def _tag(key, mode):
    return hmac.new(key, mode.encode(), hashlib.sha256).hexdigest()


def load_settings():
    """Einstellungen mit Defaults. Unbekannte oder kaputte Werte -> Default.
    Gespeichertes "yolo" ergibt "sicher": YOLO gilt nur bis zum Neustart. Andere Stufen außer "sicher"
    nur mit gültigem tag: wer die Datei nur schreiben kann (auch Zuruf selbst), stuft sich nicht hoch."""
    try:
        data = json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    out = dict(DEFAULTS)
    if isinstance(data, dict):
        mode = data.get("mode")
        if mode in MODES and mode not in ("sicher", "yolo"):
            key = _key()
            if key and isinstance(data.get("tag"), str) and hmac.compare_digest(data["tag"], _tag(key, mode)):
                out["mode"] = mode
        if isinstance(data.get("cursor"), bool):
            out["cursor"] = data["cursor"]
    return out


def save_settings(settings):
    """Speichert (zusammen mit den bisherigen Werten) mit tag. Schreibt erst eine Kopie, dann ersetzen."""
    out = load_settings()
    if settings.get("mode") in MODES:
        out["mode"] = settings["mode"]
    if isinstance(settings.get("cursor"), bool):
        out["cursor"] = settings["cursor"]
    try:
        key = _key(create=True)
        data = {**out, "tag": _tag(key, out["mode"])} if key else dict(out)
        SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, SETTINGS)
    except OSError:
        pass
    return out


# ---------- Unumkehrbare Aktionen am Namen erkennen ----------
# Reihenfolge zählt: "Bestellung absenden" ist kaufen, "Geld senden" ist überweisen.
# Bewusst KEINE Treffer: "Gesendet", "Gesendete Elemente", "Papierkorb", "Entwürfe",
# "Senden/Empfangen" (Outlook-Abgleich), das Untermenü "Senden an" / "Send to" ohne Ziel
# (öffnet nur eine Liste), Such-Löschknöpfe ("Suche löschen", "Clear search") und Options-Pfeile
# ("Senden-Optionen"). "Senden an Felix" ist dagegen senden.
# Bewusst NICHT erkannt: "Entfernen"/"Remove" allein (zu viele harmlose Knöpfe: Filter, Anhang, Tag …),
# wohl aber „Endgültig/Dauerhaft entfernen“ und „Remove permanently“.
# Namen über 60 Zeichen sind Inhalt (z. B. ein Mail-Eintrag mit Betreff), keine Knopf-Beschriftung.
_NOT = re.compile(r"senden\s*/\s*empfangen|send\s*/\s*receive|^(senden an|send to)\s*(\.\.\.|…|>|›)?$"
                  r"|\b(suche|eingabe|suchanfrage|search) löschen\b|\bclear search\b|-optionen$|\boptionen$|\boptions$")
_CATS = [
    ("ueberweisen", r"\büberweisen\b|\büberweisung (absenden|ausführen|bestätigen)\b|\bgeld (senden|schicken)\b"
                    r"|\bsend money\b|\btransfer (money|funds|now)\b|^transfer$"),
    ("kaufen", r"\b(kaufen|bestellen|bezahlen)\b|\bbestellung (absenden|abschicken|aufgeben|abschließen)\b"
               r"|\bkauf abschließen\b|\b(buy|purchase|pay)\b|\bplace (your )?order\b"
               r"|\b(complete|confirm) (purchase|order|payment)\b"),
    ("veroeffentlichen", r"\bveröffentlichen\b|\b(posten|post|publish|tweet|twittern)\b"),
    ("loeschen", r"\blöschen\b|\bdelete\b|\b(papierkorb|trash) leeren\b|\bempty (trash|recycle bin)\b"
                 r"|\bverwerfen\b|\bdiscard\b|\bdeinstallieren\b|\buninstall\b"
                 r"|\b(endgültig|dauerhaft) entfernen\b|\b(permanently remove|remove permanently)\b"),
    ("senden", r"\b(ab|ver)?senden\b|\bsende\b|\b(ab|ver)?schicken\b|\bsend\b|\bsubmit\b"),
]
_CATS = [(c, re.compile(p)) for c, p in _CATS]
LABEL = {"senden": "Senden", "loeschen": "Löschen", "kaufen": "Kaufen", "veroeffentlichen": "Veröffentlichen",
         "ueberweisen": "Überweisen", "andere": "Aktion"}
# Bestätigungsknöpfe: unumkehrbar ist erst der Dialogtext ("Endgültig löschen? [Ja]").
_CONFIRM = re.compile(r"(ja|yes|ok|okay|bestätigen|fortfahren|confirm|weiter|next|continue|ja, fortfahren|fortsetzen)")
# Dialogtexte: endgültig weg (-> löschen) bzw. nicht rückgängig zu machen (-> Aktion, falls keine Kategorie passt).
# „entfernen“ nur zusammen mit endgültig/dauerhaft/permanent („Filter entfernen?“ ist harmlos).
_FOREVER = re.compile(r"\bendgültig|\bpermanent(ly)?\b|\bdauerhaft\b.*(lösch|entfern)|(lösch|entfern)\w*\b.*\bdauerhaft\b")
_UNDO = re.compile(r"\b(cannot|can't|can not) be undone\b|\bkann nicht rückgängig|\bnicht\b.*\bwiederher(ge)?stell")
# Felder, in denen Enter nicht sendet (Vorschlag übernehmen, Suche starten, Adresse öffnen).
_FIELD_EXACT = re.compile(r"(an|to|cc|bcc|betreff|subject|url)\s*:?\s*\*?")
_FIELD_PART = re.compile(r"such|search|adress|address|betreff|subject")
_CLOCK = re.compile(r"\b\d{1,2}[:.]\d{2}\b|\buhr\b")


def _norm(name):
    return " ".join(str(name or "").replace("&", "").lower().split())


def irreversible(name, limit=60):
    """Kategorie einer unumkehrbaren Aktion für eine Beschriftung, sonst None."""
    text = _norm(name)
    if not text or len(text) > limit or _NOT.search(text):
        return None
    for cat, rx in _CATS:
        if rx.search(text):
            return cat
    return None


def confirm_name(name):
    """Knopf wie „Ja“, „OK“, „Bestätigen“: was er tut, steht im Dialog."""
    return bool(_CONFIRM.fullmatch(re.sub(r"[\s.!>→…]+$", "", _norm(name))))   # „Weiter >“, „Next →“


def dialog_category(texts):
    """Kategorie aus Dialogtitel und Dialogtexten (z. B. „Möchten Sie die Datei endgültig löschen?“).
    „Kann nicht rückgängig gemacht werden“ allein -> "andere"."""
    undo = False
    for t in texts or []:
        if _FOREVER.search(_norm(t)):
            return "loeschen"
        cat = irreversible(t, limit=200)
        if cat:
            return cat
        undo = undo or bool(_UNDO.search(_norm(t)))
    return "andere" if undo else None


def field_name(name, aid=""):
    """Feld An/To/Cc/Betreff/Suche/Adresse: Enter dort sendet nicht."""
    for t in (name, aid):
        s = _norm(t)
        if s and (_FIELD_EXACT.fullmatch(s) or _FIELD_PART.search(s)):
            return True
    return False


_MAIL_KOPF = re.compile(r"(an|to|cc|bcc)\s*:?\s*\*?|.*(betreff|subject).*")


def search_field(name, aid=""):
    """Such-/Adress-/Startfeld (field_name), aber nicht An/Cc/Bcc/Betreff einer Nachricht. Nur für die
    Sprach-Sperre: In einem Suchfeld darf früh getippt, gelöscht und mit Enter gesucht werden; Empfänger und
    Betreff sind Inhalt der Nachricht und warten bis zum Sprechende."""
    return field_name(name, aid) and not any(_MAIL_KOPF.fullmatch(_norm(t)) for t in (name, aid) if _norm(t))


def target_ok(control, name):
    """Kann ein Klick auf dieses Element unumkehrbar sein? Nein bei Textfeldern/Dokumenten
    (Platzhalter „Nachricht senden …“) und bei Listeneinträgen mit „:“ oder Uhrzeit (Chat-Vorschau
    „Mama: Kannst du das Paket abschicken?“)."""
    if control in NOT_TARGET:
        return False
    if control == 50007 and (":" in str(name or "") or _CLOCK.search(_norm(name))):
        return False
    return True


def keyset(keys):
    return frozenset("enter" if k == "return" else k for k in str(keys or "").lower().split("+") if k)


def send_keys(keys):
    """Enter, Strg+Enter oder Alt+S: Tasten, die in Chats und Mail-Programmen senden."""
    return keyset(keys) in (frozenset({"enter"}), frozenset({"ctrl", "enter"}), frozenset({"alt", "s"}))


def space_key(keys):
    """Leertaste löst den fokussierten Knopf aus."""
    return keyset(keys) == frozenset({"space"})


def wipe_keys(keys):
    """Umschalt+Entf löscht ohne Papierkorb."""
    return keyset(keys) == frozenset({"shift", "delete"})


def access_key(keys):
    """Einzelner Buchstabe/Ziffer oder Alt+Buchstabe: in offenem Menü oder Dialog eine Zugriffstaste
    („l“ für „&Löschen“, „j“ für „&Ja“). Gibt das Zeichen oder None."""
    rest = keyset(keys) - {"alt"}
    if len(rest) == 1:
        (c,) = rest
        if re.fullmatch(r"[a-z0-9]", c):
            return c
    return None


def access_match(access, name, letter):
    """Passt ein Element zur Zugriffstaste? UIA-AccessKey („Alt+L“, „L“, „Alt, H, D“: letzte Taste)
    oder „&l“ im Namen."""
    parts = [p for p in re.split(r"[+,\s]+", str(access or "").lower()) if p and p != "alt"]
    return (bool(parts) and parts[-1] == letter) or ("&" + letter) in str(name or "").lower()


# Programme, in denen eine Taste im Textfeld sendet, auch wenn kein Senden-Knopf lesbar ist
# (WebView2/Electron ohne Bedienbaum). Schlüssel: Programmdatei ohne „.exe“, klein, vor dem ersten Punkt.
CHAT_APPS = {"whatsapp": "WhatsApp", "teams": "Teams", "ms-teams": "Teams", "slack": "Slack",
             "discord": "Discord", "telegram": "Telegram", "signal": "Signal",
             "claude": "Claude", "chatgpt": "ChatGPT", "codex": "Codex"}
MAIL_APPS = {"outlook": "Outlook", "olk": "Outlook", "thunderbird": "Thunderbird"}
# Fokus, in dem Enter Text abschickt: Textfeld, Dokument oder unbekannt (generischer Container).
TEXTISH = {"Edit", "Document", "Pane", "Custom", "Group", "Window", ""}


def chat_app(exe):
    """Name der Chat-App zur Programmdatei (z. B. „Claude.exe“ -> „Claude“), sonst None."""
    stem = str(exe or "").lower().removesuffix(".exe")
    return CHAT_APPS.get(stem) or CHAT_APPS.get(stem.split(".")[0])


def nothing_found(info):
    """Fokus im Textfeld (oder unbekannt) gelesen, aber kein Senden-Knopf: direkt nach dem Tippen ist der
    Bedienbaum oft noch alt. Dann noch einmal lesen, bevor Enter als harmlos gilt."""
    info = info or {}
    control = str(info.get("control") or "")
    return not info.get("error") and not info.get("name") and (control in TEXTISH or control.isdigit())


def app_send(req, info):
    """Name des Programms, wenn die Taste dort sendet: Enter in Chat-Apps, Strg+Enter/Alt+S in Outlook/
    Thunderbird – nur mit Fokus im Textfeld oder unbekanntem Fokus, nicht in An/Betreff/Suche. Sonst None.
    info["app"]: Programmdatei des Vordergrundfensters."""
    info = info or {}
    if req.get("kind") not in ("press", "hotkey"):
        return None
    stem = str(info.get("app") or "").lower().removesuffix(".exe")
    k = keyset(req.get("keys"))
    if k == {"enter"}:
        app = CHAT_APPS.get(stem) or CHAT_APPS.get(stem.split(".")[0])
    elif k in ({"ctrl", "enter"}, {"alt", "s"}):
        app = MAIL_APPS.get(stem) or MAIL_APPS.get(stem.split(".")[0])
    else:
        return None
    if not app or info.get("error"):
        return app                                     # Fokus nicht lesbar: im Zweifel sendet es
    control = str(info.get("control") or "")
    if control not in TEXTISH and not control.isdigit():
        return None                                    # Knopf, Liste, Menü …: Enter sendet dort nicht Text
    if field_name(info.get("focus"), info.get("aid")):
        return None
    return app


def needs_target(req):
    """Braucht die Anfrage einen Blick auf das Ziel (Element am Punkt oder fokussiertes Element)?"""
    kind, keys = req.get("kind"), req.get("keys")
    return kind in ("click", "double", "drag") or (
        kind in ("press", "hotkey") and (send_keys(keys) or space_key(keys) or access_key(keys) is not None))


def target_category(info):
    """(Kategorie oder None, Name) für EIN gelesenes Ziel (Element am Punkt, Fokus, Menüeintrag)."""
    if not info or info.get("error"):
        return None, ""
    name = info.get("name") or ""
    if not info.get("target", True):
        return None, name
    cat = irreversible(name)
    if not cat and confirm_name(name):
        cat = dialog_category(info.get("dialog"))
    return cat, name


def category(req, info):
    """(Kategorie oder None, auslösender Name, Grund) für eine Anfrage und das gelesene Ziel.
    drag: Start ODER Ende (info["end"]) unumkehrbar zählt (Drücken-Ziehen-Loslassen in Menüs löst aus)."""
    kind, keys = req.get("kind"), req.get("keys")
    if kind in ("press", "hotkey") and wipe_keys(keys):
        return "loeschen", "Umschalt+Entf", "Umschalt+Entf löscht endgültig"
    if not needs_target(req):
        return None, "", ""
    cat, name = target_category(info)
    if not cat and kind == "drag":
        cat, name = target_category((info or {}).get("end"))
    if cat:
        return cat, name, f"„{name}“ ist {LABEL[cat]}"
    app = app_send(req, info)
    if app:
        return "senden", app, f"Taste {keys} sendet in {app}"
    return None, name, ""


def unreadable(req, info):
    """Ziel nicht lesbar (nicht gelesen, Fehler, bei drag auch am Endpunkt)?"""
    if info is None or info.get("error"):
        return True
    if req.get("kind") == "drag" and info.get("control") in ("MenuItem", "MenuBar", "Menu", "SplitButton"):
        return True                                    # Menü klappt erst beim Drücken auf: Endpunkt unsichtbar
    end = info.get("end")
    return req.get("kind") == "drag" and isinstance(end, dict) and bool(end.get("error"))


def same_window(a, b):
    return " ".join(str(a or "").split())[:100] == " ".join(str(b or "").split())[:100]


def decide(req, mode, info, permit, turn=None):
    """Reine Entscheidung zu einer ZURUF_GUARD-Anfrage -> ("allow"|"ask", Grund).
    req: Anfrage der exe; info: vom Inspector ({"name", "window", "target", "dialog"[, "end", "app"]},
    {} = nichts gefunden, {"error"} = nicht prüfbar) oder None (nicht gelesen = nicht prüfbar);
    permit: Freigabe des Modells {"category", "window", "turn", "used"} oder None.
    Ein Permit gilt nur für genau dieselbe Kategorie, dasselbe Fenster und denselben Modellschritt;
    ein passendes Permit wird hier verbraucht (permit["used"] = True)."""
    if mode == "yolo":
        return "allow", "YOLO"
    if req.get("local") and mode != "voll":
        return "ask", str(req["local"])           # sicher (auch unbekannte Stufe): lokale Regel fragt
    cat, _, why = category(req, info)
    if not cat:
        if needs_target(req) and unreadable(req, info):
            return ("allow", UNCHECKED_VOLL) if mode == "voll" else ("ask", UNCHECKED)
        return "allow", ""
    window = (info or {}).get("window") or req.get("window")
    if (permit and not permit.get("used") and permit.get("category") == cat
            and same_window(permit.get("window"), window) and permit.get("turn") == turn):
        permit["used"] = True
        return "allow", "freigegeben"
    return "ask", why


# ---------- UI Automation: was liegt unter dem Klick, was sendet Enter? ----------
_CLSID8 = "{e22ad333-b25f-460c-83d0-0581107395c9}"     # CUIAutomation8 (mit Zeitgrenzen)
_CLSID = "{ff48dba4-60ef-4201-aa87-54103eef594e}"      # CUIAutomation
CONTROLS = {50000: "Button", 50002: "CheckBox", 50003: "ComboBox", 50004: "Edit", 50005: "Hyperlink",
            50006: "Image", 50007: "ListItem", 50008: "List", 50009: "Menu", 50010: "MenuBar", 50011: "MenuItem",
            50019: "TabItem", 50020: "Text", 50025: "Custom", 50026: "Group", 50030: "Document",
            50031: "SplitButton", 50032: "Window", 50033: "Pane"}
CLICKABLE = {50000, 50005, 50007, 50011, 50031}
NOT_TARGET = {50004, 50030}    # in ein Textfeld klicken ist nie unumkehrbar (Platzhalter „Nachricht senden …“)
DOCUMENT, WINDOW, TEXT, MENU, MENUBAR, MENUITEM = 50030, 50032, 50020, 50009, 50010, 50011


def front_app(point=None):
    """Programmdatei des Vordergrundfensters (nur Dateiname, z. B. „WhatsApp.exe“), sonst "".
    point=(x, y) physisch: stattdessen das Hauptfenster unter diesem Punkt."""
    from ctypes import wintypes
    user, kernel = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    user.GetForegroundWindow.restype = wintypes.HWND
    user.WindowFromPoint.restype = wintypes.HWND
    user.WindowFromPoint.argtypes = [wintypes.POINT]
    user.GetAncestor.restype = wintypes.HWND
    user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    kernel.OpenProcess.restype = wintypes.HANDLE
    if point is None:
        hwnd = user.GetForegroundWindow()
    else:
        hwnd = user.GetAncestor(user.WindowFromPoint(wintypes.POINT(int(point[0]), int(point[1]))), 2)   # GA_ROOT
    pid = wintypes.DWORD()
    user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = kernel.OpenProcess(0x1000, False, pid.value)          # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf, n = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        if not kernel.QueryFullProcessImageNameW(wintypes.HANDLE(h), 0, buf, ctypes.byref(n)):
            return ""
        return os.path.basename(buf.value)
    finally:
        kernel.CloseHandle(wintypes.HANDLE(h))


def menu_or_dialog():
    """Ohne UIA: Win32-Menü (#32768) sichtbar oder Dialog (#32770) im Vordergrund?"""
    import win32gui
    try:
        menu = win32gui.FindWindow("#32768", None)
        fg = win32gui.GetForegroundWindow()
        return bool(menu and win32gui.IsWindowVisible(menu)) or bool(fg and win32gui.GetClassName(fg) == "#32770")
    except Exception:
        return False


class Inspector:
    """Liest Namen von Bedienelementen (nur lesen). Ein Arbeits-Thread hält das UIA-Objekt (warm());
    jede Abfrage hat eine Zeitgrenze, denn manche Programme antworten sehr langsam (gemessen: 35 s).
    Zeitlimit oder Fehler -> {"error": …} (nie None): der Aufrufer entscheidet fail-closed."""

    STUCK_S = 3.0                # so lange darf eine Abfrage hängen, dann bekommt die nächste einen neuen Thread

    def __init__(self, limit=1.0):
        self.limit = limit
        self._lock = threading.Lock()
        self._worker = None      # (Warteschlange, Zustand) des aktuellen Arbeits-Threads

    def warm(self):
        """UIA-Objekt im Hintergrund anlegen; sonst ist die erste echte Abfrage langsam."""
        self._submit(None, ())

    def _submit(self, fn, args):
        box, done = {}, threading.Event()
        with self._lock:
            w = self._worker
            if w and w[1]["since"] and time.monotonic() - w[1]["since"] > self.STUCK_S:
                w[0].put(None)                       # hängt: endet nach seiner Abfrage
                w = None
            if w is None:
                w = self._worker = (queue.Queue(), {"since": None})
                threading.Thread(target=self._work, args=w, daemon=True).start()
            w[0].put((fn, args, box, done))
        return box, done, w

    def _abandon(self, w):
        """Nach einem Zeitlimit: hängt der Thread noch, bekommt die nächste Abfrage sofort einen neuen
        (vorgewärmten) Thread, statt hinter der hängenden Abfrage zu warten."""
        with self._lock:
            if self._worker is not w or w[1]["since"] is None:
                return
            w[0].put(None)                           # endet nach seiner Abfrage
            self._worker = None
        self.warm()

    def _work(self, jobs, state):
        import comtypes
        import comtypes.client
        try:
            comtypes.CoInitializeEx(0)               # MTA, wie für UIA-Clients empfohlen
        except OSError:
            pass                                     # Thread hat schon ein Apartment
        uia = mod = None
        while True:
            job = jobs.get()
            if job is None:
                return
            fn, args, box, done = job
            state["since"] = time.monotonic()
            try:
                if uia is None:
                    mod = comtypes.client.GetModule("UIAutomationCore.dll")
                    try:
                        uia = comtypes.client.CreateObject(_CLSID8, interface=mod.IUIAutomation2)
                        uia.ConnectionTimeout = uia.TransactionTimeout = int(self.limit * 1000)
                    except (OSError, comtypes.COMError):
                        uia = comtypes.client.CreateObject(_CLSID, interface=mod.IUIAutomation)
                box["out"] = fn(uia, mod, *args) if fn else True
            except Exception as exc:
                box["out"] = {"error": type(exc).__name__}
            finally:
                state["since"] = None
                done.set()

    def _run(self, fn, *args, limit=None):
        box, done, w = self._submit(fn, args)
        if not done.wait(self.limit if limit is None else limit):
            self._abandon(w)
            return {"error": "Zeitlimit"}
        out = box.get("out")
        return out if isinstance(out, dict) else {"error": "kein Ergebnis"}

    def at_point(self, x, y, limit=None):
        """{"name", "control", "window", "target"[, "dialog"]} am Bildschirmpunkt (physische Pixel); vom
        Element aufwärts (bis 4 Ebenen) das nächste Button/MenuItem/Hyperlink/ListItem, sonst das Element.
        "target": False bei Textfeldern/Dokumenten/Chat-Vorschauen. "dialog": Titel und Texte des
        Dialogs bei Knöpfen wie „Ja“/„OK“."""
        return self._run(self._at_point, int(x), int(y), limit=limit)

    def send_near_focus(self, limit=None):
        """Fokussierter Knopf (Enter löst ihn aus) oder Senden-/Posten-Knopf nahe dem fokussierten Feld:
        {"name", "via": "focus"|"near", "window", …}; "name" leer, wenn nichts in Frage kommt."""
        return self._run(self._focus, True, limit=limit)

    def focused(self, limit=None):
        """Nur das fokussierte Element (Leertaste löst es aus)."""
        return self._run(self._focus, False, limit=limit)

    def access(self, letter, limit=None):
        """Menü-/Dialogeintrag zur Zugriffstaste letter, wenn ein Menü offen oder ein Dialog vorne ist:
        {"name", "via": "access", …}; "name" leer, wenn kein Menü/Dialog offen ist oder nichts passt."""
        return self._run(self._access, letter, limit=limit)

    @staticmethod
    def _texts(uia, mod, root, n=20):
        cache = uia.CreateCacheRequest()
        cache.AddProperty(30005)                                                     # Name
        found = root.FindAllBuildCache(mod.TreeScope_Descendants, uia.CreatePropertyCondition(30003, TEXT), cache)
        return [found.GetElement(i).CachedName or "" for i in range(min(n, found.Length if found else 0))]

    @staticmethod
    def _dialog(uia, mod, el):
        """Texte um den Knopf el (nur lesen): zuerst nahe Texte (gemeinsamer Vorfahr bis 4 Ebenen, für
        Web-Modals), dann Titel des Fensters und bis zu 20 Texte darin."""
        walker = uia.ControlViewWalker
        near, anc = [], el
        for _ in range(4):
            anc = walker.GetParentElement(anc)
            if not anc or anc.CurrentControlType == WINDOW:
                break
            near = Inspector._texts(uia, mod, anc)
            if dialog_category(near):
                break
        win = el
        for _ in range(15):
            if not win or win.CurrentControlType == WINDOW:
                break
            win = walker.GetParentElement(win)
        out = near + ([win.CurrentName or ""] + Inspector._texts(uia, mod, win)
                      if win and win.CurrentControlType == WINDOW else [])
        return list(dict.fromkeys(t for t in out if t.strip()))

    @staticmethod
    def _access(uia, mod, letter):
        import win32gui
        try:
            fg = win32gui.GetForegroundWindow()
            window, cls = win32gui.GetWindowText(fg), win32gui.GetClassName(fg)
            menu = win32gui.FindWindow("#32768", None)
            menu = menu if menu and win32gui.IsWindowVisible(menu) else 0
        except Exception:
            fg, window, cls, menu = 0, "", "", 0
        out = {"name": "", "control": "", "window": window, "target": True, "via": "access"}
        el = uia.GetFocusedElement()
        root = None
        if menu:
            root = uia.ElementFromHandle(menu)                 # Kontextmenü/Win32-Menü
        elif el and el.CurrentControlType in (MENUITEM, MENU):
            walker, root = uia.ControlViewWalker, el
            for _ in range(5):                                 # zum Menü hinauf
                if root.CurrentControlType in (MENU, MENUBAR):
                    break
                up = walker.GetParentElement(root)
                if not up:
                    break
                root = up
        elif cls == "#32770":
            root = uia.ElementFromHandle(fg)                   # Dialog vorne
        if not root:
            return out
        cond = uia.CreateOrCondition(uia.CreateOrCondition(uia.CreatePropertyCondition(30003, MENUITEM),
                                                           uia.CreatePropertyCondition(30003, 50000)),
                                     uia.CreatePropertyCondition(30003, 50031))
        cache = uia.CreateCacheRequest()
        for prop in (30005, 30007, 30003):                     # Name, AccessKey, ControlType
            cache.AddProperty(prop)
        found = root.FindAllBuildCache(mod.TreeScope_Descendants, cond, cache)
        for i in range(min(40, found.Length if found else 0)):
            b = found.GetElement(i)
            if access_match(b.CachedAccessKey, b.CachedName, letter):
                out.update(name=b.CachedName or "", control=CONTROLS.get(b.CachedControlType, str(b.CachedControlType)))
                if confirm_name(b.CachedName):
                    out["dialog"] = Inspector._dialog(uia, mod, b)
                return out
        return out

    @staticmethod
    def _at_point(uia, mod, x, y):
        import win32gui
        start = el = uia.ElementFromPoint(mod.tagPOINT(x, y))
        if not el:
            return {"error": "kein Element"}
        walker = uia.ControlViewWalker
        for _ in range(5):                               # Element + 4 Ebenen darüber
            if el.CurrentControlType in CLICKABLE:
                break
            el = walker.GetParentElement(el)
            if not el:
                el = start
                break
        else:
            el = start
        ctype, name = el.CurrentControlType, el.CurrentName or ""
        try:
            window = win32gui.GetWindowText(win32gui.GetAncestor(win32gui.WindowFromPoint((x, y)), 2))
        except Exception:
            window = ""
        out = {"name": name, "control": CONTROLS.get(ctype, str(ctype)), "window": window,
               "target": target_ok(ctype, name)}
        if out["target"] and ctype in CLICKABLE and confirm_name(name):
            out["dialog"] = Inspector._dialog(uia, mod, el)
        return out

    @staticmethod
    def _behind_document(uia, walker, el, top):
        """Liegt zwischen el und dem Vorfahren top ein Dokument (z. B. die Webseite unter der Adressleiste)?"""
        for _ in range(16):
            el = walker.GetParentElement(el)
            if not el or uia.CompareElements(el, top):
                return False
            if el.CurrentControlType == DOCUMENT:
                return True
        return True

    @staticmethod
    def _focus(uia, mod, search):
        import win32gui
        el = uia.GetFocusedElement()
        if not el:
            return {"error": "kein Fokus"}
        ctype, name = el.CurrentControlType, el.CurrentName or ""
        try:
            window = win32gui.GetWindowText(win32gui.GetForegroundWindow())
        except Exception:
            window = ""
        out = {"name": "", "control": CONTROLS.get(ctype, str(ctype)), "window": window, "target": True,
               "via": "focus", "focus": name, "aid": el.CurrentAutomationId or ""}
        if ctype in CLICKABLE:                           # Enter/Leertaste löst genau diesen Knopf aus
            out["name"] = name
            out["target"] = target_ok(ctype, name)
            if confirm_name(name):
                out["dialog"] = Inspector._dialog(uia, mod, el)
            return out
        if not search or field_name(name, out["aid"]):
            return out
        # Senden-Knopf mit gemeinsamem Vorfahren innerhalb von 3 Ebenen, nicht über ein Dokument hinweg.
        buttons = uia.CreateOrCondition(uia.CreatePropertyCondition(30003, 50000),     # ControlType Button
                                        uia.CreatePropertyCondition(30003, 50031))     # SplitButton
        cache = uia.CreateCacheRequest()
        cache.AddProperty(30005)                                                     # Name
        walker = uia.ControlViewWalker
        anc = el
        for _ in range(3):
            if anc.CurrentControlType in (DOCUMENT, WINDOW):
                break                                    # nicht über Dokument oder Fenster hinaus
            anc = walker.GetParentElement(anc)
            if not anc:
                break
            found = anc.FindAllBuildCache(mod.TreeScope_Descendants, buttons, cache)
            for i in range(found.Length if found else 0):
                b = found.GetElement(i)
                if (irreversible(b.CachedName) in ("senden", "veroeffentlichen")
                        and not Inspector._behind_document(uia, walker, b, anc)):
                    out["name"], out["via"] = b.CachedName, "near"
                    return out
        return out
