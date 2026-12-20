"""Offline-Test für Schutzstufen und Freigabe-Karten (kein Modell, keine Kosten, keine echte Eingabe).

1. Reine Funktionen: guard.irreversible(), guard.decide(), Dialoge, Felder, Einstellungen.
2. Engine mit geskriptetem Modell: request_approval, API-Sicherheitsprüfung, Stopp, „nein“, YOLO, exe-Ende,
   Permit-Bindung, hold-Zeilen, Notizen, Kartenbild, ZURUF_GUARD-Prüfung mit Fake-Inspector.
3. Inspector liest den Punkt in der Bildschirmmitte und den Fokus (nur lesen) und misst die Zeit.
4. Ende zu Ende mit echter Zuruf.exe, nur --dry-input und --fake-screens (ZURUF_GUARD-Protokoll).
Aufruf:  python -B tests/live_guard.py
"""
import asyncio
import base64
import io
import json
import os
import sys
import tempfile
import time
from pathlib import Path

LIVE = Path(__file__).resolve().parents[1] / "live"
sys.path.insert(0, str(LIVE))
os.environ["ZURUF_SESSION_DIR"] = tempfile.mkdtemp()
os.environ["ZURUF_LIVE"] = "1"
import desktop  # noqa: E402
import guard  # noqa: E402

_tmp = Path(tempfile.mkdtemp())
guard.SETTINGS, guard.KEY = _tmp / "live-settings.json", _tmp / "live-settings.key"   # nie die echten Einstellungen
APP = ["Code.exe"]                     # Programm im Vordergrund (Chat-App-Regel), im Test fest
guard.front_app = lambda point=None: APP[0]
desktop.keys_down = lambda: False      # Freigabe-Tasten gelten als losgelassen (eigener Test unten)
_spawn = desktop.asyncio.create_subprocess_exec
SPAWNED = []


async def guarded(*args, **kw):
    assert "--dry-input" in args and "--fake-screens" in args, "Test darf keine echte Eingabe auslösen"
    SPAWNED.append(args)
    return await _spawn(*args, **kw)

desktop.asyncio.create_subprocess_exec = guarded
desktop.open_windows = lambda limit=40, layout=(): "- Testbild"
desktop.front_title = lambda: "WhatsApp"     # Fenster bei der Modell-Karte (Permit-Bindung)
SENDEN = (960, 540)            # physischer Punkt, an dem der Fake-Inspector „Senden“ meldet


class FakeInspector:
    """at_point: „Senden“ bei SENDEN, sonst „Weiter“ (oder point). Fokus: focus (Name oder dict).
    access: Menü-/Dialogeintrag (dict) zur Zugriffstaste."""
    def __init__(self, focus=None, point=None, error=False, access=None):
        if isinstance(focus, str):
            focus = {"name": focus, "via": "near", "window": "WhatsApp", "target": True}
        self.focus, self.point, self.error, self.access_hit, self.asked = focus, point, error, access, []

    def at_point(self, x, y, limit=None):
        self.asked.append((x, y))
        if self.error:
            return {"error": "Zeitlimit"}
        if self.point:
            return dict(self.point)
        hit = abs(x - SENDEN[0]) <= 3 and abs(y - SENDEN[1]) <= 3
        return {"name": "Senden" if hit else "Weiter", "control": "Button", "window": "WhatsApp", "target": True}

    def send_near_focus(self, limit=None):
        self.asked.append("focus")
        return {"error": "Zeitlimit"} if self.error else dict(self.focus or {})

    def focused(self, limit=None):
        self.asked.append("focused")
        return {"error": "Zeitlimit"} if self.error else dict(self.focus or {})

    def access(self, letter, limit=None):
        self.asked.append(("access", letter))
        return {"error": "Zeitlimit"} if self.error else dict(self.access_hit or {"name": "", "via": "access"})


class Pipe:
    def __init__(self):
        self.data = b""

    def write(self, d):
        self.data += d

    async def drain(self):
        pass

    def is_closing(self):
        return False

    def close(self):
        pass

    def lines(self):
        return [json.loads(x) for x in self.data.decode().splitlines()]


class FakeProc:
    returncode = None

    def __init__(self):
        self.stdin = Pipe()

    async def wait(self):
        while self.returncode is None:
            await asyncio.sleep(.02)
        return self.returncode


class Scripted(desktop.Engine):
    """Antworten der Reihe nach; merkt sich, was gesendet wurde und welche Freigaben die exe erfragt."""
    def __init__(self, script=(), focus=None):
        self.log, self.reqs, self.answers = [], [], []
        super().__init__("sk-test", lambda k, v: self.log.append((k, v)))
        self.script, self.sent = list(script), []
        self.inspector = FakeInspector(focus)

    async def call(self, items):
        self.sent.append(items)
        call, text, fcalls = self.script.pop(0)
        self.prev = f"r{len(self.sent)}"
        return call, text, fcalls

    async def check(self, req):
        self.reqs.append(req)
        out = await super().check(req)
        self.answers.append(out)
        return out

    def cards(self):
        return [v for k, v in self.log if k == "approval"]

    def memos(self):
        return [v for k, v in self.log if k == "msg"]

    def toasts(self):
        return [v for k, v in self.log if k == "toast"]

    def wait_card(self, n=1, t=8.0):
        end = time.time() + t
        while time.time() < end:
            shown = [c for c in self.cards() if c]
            if len(shown) >= n:
                return shown[n - 1]
            time.sleep(.01)
        return None

    def sync(self, coro, t=30):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(t)

    def start(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)


def check(name, ok, detail=""):
    print(("OK   " if ok else "FEHL ") + name + (f"  ({detail})" if detail and not ok else ""), flush=True)
    return bool(ok)


def approval_call(**args):
    return {"type": "function_call", "call_id": "a1", "name": "request_approval",
            "arguments": json.dumps(args, ensure_ascii=False)}


def rows_of(card):
    return dict(map(tuple, (card or {}).get("rows", [])))


def jpeg(w=1440, h=810):
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (w, h), (40, 90, 160)).save(out, "JPEG", quality=70)
    return base64.b64encode(out.getvalue()).decode()


def size_of(b64):
    from PIL import Image
    return Image.open(io.BytesIO(base64.b64decode(b64))).size


VIDEO = dict(action="senden", summary="Video 'urlaub.mp4' an Felix in WhatsApp senden",
             recipient="Felix", file="urlaub.mp4")
EVENT = {"image": "", "width": 1440, "height": 810, "results": [], "details": [],
         "layout": [[0, 0, 1920, 1080]], "monitor": 1}


def part_functions():
    r = []
    pos = {"Senden": "senden", "Send": "senden", "Absenden": "senden", "Nachricht senden": "senden",
           "Senden (Strg+Eingabe)": "senden", "Submit": "senden", "Verschicken": "senden",
           "Senden an Felix": "senden", "Löschen": "loeschen", "Endgültig löschen": "loeschen",
           "Delete": "loeschen", "Papierkorb leeren": "loeschen", "Empty Recycle Bin": "loeschen",
           "Verwerfen": "loeschen", "Entwurf verwerfen": "loeschen", "Discard": "loeschen",
           "Deinstallieren": "loeschen", "Uninstall": "loeschen", "Endgültig entfernen": "loeschen",
           "Dauerhaft entfernen": "loeschen", "Dauerhaft löschen": "loeschen", "Permanently delete": "loeschen",
           "Remove permanently": "loeschen",
           "Jetzt kaufen": "kaufen", "Zahlungspflichtig bestellen": "kaufen", "Buy now": "kaufen",
           "Place order": "kaufen", "Pay": "kaufen", "Bezahlen": "kaufen", "Bestellung absenden": "kaufen",
           "Veröffentlichen": "veroeffentlichen", "Posten": "veroeffentlichen", "Publish": "veroeffentlichen",
           "Post": "veroeffentlichen", "Überweisen": "ueberweisen", "Jetzt überweisen": "ueberweisen",
           "Send money": "ueberweisen", "Geld senden": "ueberweisen"}
    # „Entfernen“/„Remove“ bewusst NICHT erkannt: zu viele harmlose Knöpfe (Filter, Anhang, Tag, Kontakt aus Liste).
    neg = ["Gesendet", "Gesendete Elemente", "Sent", "Sent Items", "Papierkorb", "Entwürfe", "Drafts",
           "Senden an", "Senden an …", "Send to", "Senden/Empfangen", "Alle Ordner senden/empfangen",
           "Bestellungen", "In den Warenkorb", "Zur Kasse", "Einkaufen", "Payment", "Gelöschte Elemente",
           "Posteingang", "Posts", "Antworten", "Weiterleiten", "Datei", "Weiter", "", None,
           "Felix Meier: Kannst du mir das Video bitte heute noch senden? Ich brauche es für morgen früh",
           "Suche löschen", "Eingabe löschen", "Suchanfrage löschen", "Clear search", "Search löschen",
           "Senden-Optionen", "Send options", "Entfernen", "Remove", "Ja", "OK"]
    wrong = {n: guard.irreversible(n) for n in pos if guard.irreversible(n) != pos[n]}
    r.append(check(f"irreversible: {len(pos)} Beschriftungen erkannt (de+en)", not wrong, str(wrong)))
    hits = {n: guard.irreversible(n) for n in neg if guard.irreversible(n)}
    r.append(check(f"irreversible: {len(neg)} harmlose Namen ohne Fehlalarm (auch Entfernen/Remove)", not hits, str(hits)))

    tgt = [(50007, "Mama: Kannst du das Paket abschicken?", False), (50007, "Felix, 12:30, Senden?", False),
           (50007, "Senden", True), (50004, "Nachricht senden", False), (50030, "Senden", False), (50000, "Senden", True)]
    bad = [(c, n) for c, n, want in tgt if guard.target_ok(c, n) != want]
    r.append(check("target_ok: Chat-Vorschau (Doppelpunkt/Uhrzeit), Textfeld, Dokument kein Ziel", not bad, str(bad)))
    conf = {"Ja": True, "&Ja": True, "Yes": True, "OK": True, "Bestätigen": True, "Fortfahren": True, "Confirm": True,
            "Weiter": True, "Continue": True, "Ja, fortfahren": True, "Fortsetzen": True,
            "Nein": False, "Abbrechen": False, "Ja, Felix": False, "Weiterleiten": False}
    bad = [n for n, want in conf.items() if guard.confirm_name(n) != want]
    r.append(check("confirm_name: Ja/Yes/OK/Bestätigen/Fortfahren/Confirm/Weiter/Continue/Fortsetzen", not bad, str(bad)))
    dlg = [(["Datei löschen", "Möchten Sie diese Datei endgültig löschen?"], "loeschen"),
           (["Delete File", "Are you sure you want to permanently delete this file?"], "loeschen"),
           (["Endgültig entfernen?"], "loeschen"),
           (["Element dauerhaft entfernen?"], "loeschen"), (["Kontakt entfernen", "Wird dauerhaft entfernt."], "loeschen"),
           (["Filter entfernen?"], None), (["Sie bleiben dauerhaft angemeldet."], None),
           (["Programm deinstallieren", "Soll Foo wirklich deinstalliert werden?"], "loeschen"),
           (["Foo", "Soll Foo jetzt neu gestartet werden?"], None),
           (["Microsoft Store", "Möchten Sie die App deinstallieren?"], "loeschen"),
           (["Warnung", "This action cannot be undone."], "andere"),
           (["Achtung", "Das kann nicht rückgängig gemacht werden."], "andere"),
           (["Gelöschte Elemente sind nicht wiederherstellbar."], "andere"),
           (["Formular absenden?", "Das kann nicht rückgängig gemacht werden."], "senden"),
           (["Speichern unter", "Die Datei existiert bereits. Ersetzen?"], None), ([], None)]
    bad = [(t, guard.dialog_category(t)) for t, want in dlg if guard.dialog_category(t) != want]
    r.append(check("dialog_category: endgültig/permanently/dauerhaft entfernen -> löschen, „nicht rückgängig“ -> "
                   "Aktion, harmlose Dialoge nicht", not bad, str(bad)))
    keys = {"l": "l", "j": "j", "alt+l": "l", "alt+1": "1", "press": None, "enter": None, "ctrl+l": None,
            "shift+a": None, "alt": None, "alt+f4": None, "space": None}
    bad = {k: guard.access_key(k) for k, want in keys.items() if guard.access_key(k) != want}
    r.append(check("access_key: Buchstabe oder Alt+Buchstabe", not bad, str(bad)))
    acc = [("Alt+L", "Löschen", "l", True), ("L", "Löschen", "l", True), ("alt, h, d", "Löschen", "d", True),
           ("", "&Löschen", "l", True), ("", "Lö&schen", "s", True), ("Alt+J", "Ja", "n", False),
           ("", "Löschen", "l", False), (None, None, "l", False)]
    bad = [a for a in acc if guard.access_match(*a[:3]) != a[3]]
    r.append(check("access_match: UIA-AccessKey (letzte Taste) oder „&x“ im Namen", not bad, str(bad)))
    # Chat-/Mail-App per Programmname: (Programm, Tasten, Fokus-Info, erwartet)
    edit = {"control": "Edit", "focus": "Nachricht eingeben"}
    apps = [("WhatsApp.exe", "enter", edit, "WhatsApp"), ("WhatsApp.Root.exe", "enter", edit, "WhatsApp"),
            ("ms-teams.exe", "enter", {"control": "Document"}, "Teams"), ("Teams.exe", "enter", edit, "Teams"),
            ("slack.exe", "enter", {"control": "Pane"}, "Slack"), ("Discord.exe", "enter", {"error": "Zeitlimit"}, "Discord"),
            ("Telegram.exe", "enter", {"control": "50099"}, "Telegram"), ("Signal.exe", "enter", {}, "Signal"),
            ("WhatsApp.exe", "shift+enter", edit, None), ("WhatsApp.exe", "ctrl+enter", edit, None),
            ("WhatsApp.exe", "enter", {"control": "ListItem", "focus": "Felix"}, None),
            ("WhatsApp.exe", "enter", {"control": "Button", "focus": "Anhängen"}, None),
            ("WhatsApp.exe", "enter", {"control": "Edit", "focus": "Suchen"}, None),
            ("OUTLOOK.EXE", "enter", edit, None), ("OUTLOOK.EXE", "ctrl+enter", edit, "Outlook"),
            ("olk.exe", "alt+s", {"control": "Document"}, "Outlook"), ("thunderbird.exe", "ctrl+enter", edit, "Thunderbird"),
            ("OUTLOOK.EXE", "ctrl+enter", {"control": "Edit", "focus": "Betreff"}, None),
            ("chrome.exe", "enter", edit, None), ("Code.exe", "ctrl+enter", edit, None), ("", "enter", edit, None)]
    bad = [(a, k, guard.app_send({"kind": "press", "keys": k}, {**f, "app": a})) for a, k, f, want in apps
           if guard.app_send({"kind": "press", "keys": k}, {**f, "app": a}) != want]
    r.append(check(f"app_send: {len(apps)} Fälle (Enter in Chat-Apps, Strg+Enter/Alt+S in Outlook/Thunderbird)",
                   not bad, str(bad)))
    fields = {("An", ""): True, ("To", ""): True, ("Cc:", ""): True, ("Bcc", ""): True, ("Betreff", ""): True,
              ("Subject", ""): True, ("Suchen", ""): True, ("Search mail", ""): True, ("Adress- und Suchleiste", ""): True,
              ("", "SearchBox"): True, ("URL", ""): True, ("Nachricht eingeben", ""): False,
              ("Type a message", ""): False, ("Nachricht an Felix", ""): False, ("", "messageInput"): False}
    bad = [k for k, want in fields.items() if guard.field_name(*k) != want]
    r.append(check("field_name: An/To/Cc/Bcc/Betreff/Subject/Suche/Adresse/URL, Chat-Eingabe nicht", not bad, str(bad)))

    send = {"name": "Senden", "window": "WhatsApp"}
    click = {"kind": "click", "x": 1, "y": 1}
    enter = {"kind": "press", "keys": "enter"}
    space = {"kind": "press", "keys": "space"}
    drag = {"kind": "drag", "x": 1, "y": 1, "x2": 400, "y2": 300}
    wipe = {"kind": "hotkey", "keys": "shift+delete"}
    ja = {"name": "Ja", "window": "Datei löschen", "dialog": ["Datei löschen", "Möchten Sie diese Datei endgültig löschen?"]}
    ja_ok = {"name": "Ja", "window": "Speichern unter", "dialog": ["Speichern unter", "Die Datei existiert bereits. Ersetzen?"]}
    err = {"error": "Zeitlimit"}
    weiter = {"name": "Weiter", "window": "WhatsApp"}
    letter, alt_l = {"kind": "press", "keys": "l"}, {"kind": "hotkey", "keys": "alt+l"}
    ASK, ALLOW = {"sicher": "ask", "voll": "ask", "yolo": "allow"}, {"sicher": "allow", "voll": "allow", "yolo": "allow"}
    UNCHECKED = {"sicher": "ask", "voll": "allow", "yolo": "allow"}
    cases = [  # (Fall, req, info, permit, {Stufe: erwartet})
        ("Klick auf Weiter", click, {"name": "Weiter"}, None, ALLOW),
        ("Klick auf Senden", click, send, None, ASK),
        ("Doppelklick auf Löschen", {"kind": "double"}, {"name": "Löschen"}, None, ASK),
        ("Klick in Textfeld „Nachricht senden“", click, {"name": "Nachricht senden", "target": False}, None, ALLOW),
        ("Rechtsklick auf Senden", {"kind": "rightclick"}, send, None, ALLOW),
        ("Ziehen ab Senden (drag/stroke)", drag, send, None, ASK),
        ("Ziehen ab Weiter", drag, {"name": "Weiter"}, None, ALLOW),
        ("Ziehen ab Weiter auf Senden (Endpunkt)", drag, {**weiter, "end": send}, None, ASK),
        ("Ziehen ab Weiter auf Weiter", drag, {**weiter, "end": weiter}, None, ALLOW),
        ("Ziehen, Endpunkt nicht lesbar", drag, {**weiter, "end": err}, None, UNCHECKED),
        ("Ziehen, Start nicht lesbar, Ende Senden", drag, {**err, "end": send}, None, ASK),
        ("Taste „l“ im Menü auf „Löschen“", letter, {"name": "Löschen", "via": "access"}, None, ASK),
        ("Alt+L im Dialog auf „Löschen“", alt_l, {"name": "&Löschen", "via": "access"}, None, ASK),
        ("Taste „j“ auf „Ja“ im Löschdialog", {"kind": "press", "keys": "j"}, {**ja, "via": "access"}, None, ASK),
        ("Taste „l“ ohne Menü/Dialog", letter, {"name": "", "via": "access"}, None, ALLOW),
        ("Taste „l“ im Menü auf „Link kopieren“", letter, {"name": "Link kopieren", "via": "access"}, None, ALLOW),
        ("Taste „l“, Menü nicht lesbar", letter, err, None, UNCHECKED),
        ("Enter in WhatsApp-Textfeld ohne Knopf", enter, {"control": "Edit", "focus": "", "app": "WhatsApp.exe"}, None, ASK),
        ("Enter in WhatsApp, Fokus nicht lesbar", enter, {**err, "app": "WhatsApp.exe"}, None, ASK),
        ("Enter in Outlook-Textfeld ohne Knopf", enter, {"control": "Edit", "app": "OUTLOOK.EXE"}, None, ALLOW),
        ("Klick auf „Weiter“ im Dialog „cannot be undone“", click,
         {"name": "Weiter", "dialog": ["Achtung", "This cannot be undone."]}, None, ASK),
        ("Enter mit Senden-Knopf", enter, send, None, ASK),
        ("Strg+Enter mit Senden-Knopf", {"kind": "hotkey", "keys": "ctrl+enter"}, send, None, ASK),
        ("Alt+S mit Senden-Knopf", {"kind": "hotkey", "keys": "alt+s"}, send, None, ASK),
        ("Leertaste auf fokussiertem „Kaufen“", space, {"name": "Kaufen", "via": "focus"}, None, ASK),
        ("Leertaste auf fokussiertem „Weiter“", space, {"name": "Weiter", "via": "focus"}, None, ALLOW),
        ("Enter ohne Senden-Knopf", enter, {}, None, ALLOW),
        ("Strg+A mit Senden-Knopf", {"kind": "hotkey", "keys": "ctrl+a"}, send, None, ALLOW),
        ("Umschalt+Entf ohne lokale Regel", wipe, None, None, ASK),
        ("Umschalt+Entf mit lokaler Regel", {**wipe, "local": "Tastenkombination shift+delete"}, None, None, ASK),
        ("Klick auf „Ja“ im Löschdialog", click, ja, None, ASK),
        ("Enter auf „Ja“ im Löschdialog", enter, {**ja, "via": "focus"}, None, ASK),
        ("Klick auf „Ja“ im harmlosen Dialog", click, ja_ok, None, ALLOW),
        ("Klick, Inspector-Fehler", click, err, None, UNCHECKED),
        ("Klick, nicht gelesen (None)", click, None, None, UNCHECKED),
        ("Enter, Inspector-Fehler", enter, err, None, UNCHECKED),
        ("Leertaste, Inspector-Fehler", space, err, None, UNCHECKED),
        ("Ziehen, Inspector-Fehler", drag, err, None, UNCHECKED),
        ("Strg+A, Inspector-Fehler", {"kind": "hotkey", "keys": "ctrl+a"}, err, None, ALLOW),
        ("lokale Regel (Alt+F4)", {"kind": "hotkey", "keys": "alt+f4", "local": "schließt das Fenster"}, None, None,
         {"sicher": "ask", "voll": "allow", "yolo": "allow"}),
        ("lokale Regel, Stufe unbekannt", {"kind": "press", "keys": "enter", "local": "Terminal"}, None, None, {"quatsch": "ask"}),
        ("Permit senden, gleiches Fenster, gleicher Schritt", click, send, "gut", {"sicher": "allow", "voll": "allow", "yolo": "allow"}),
        ("Permit andere (kein Joker)", click, send, "andere", {"sicher": "ask", "voll": "ask"}),
        ("Permit senden für Löschen", click, {"name": "Löschen", "window": "WhatsApp"}, "gut", {"sicher": "ask", "voll": "ask"}),
        ("Permit aus anderem Fenster", click, {**send, "window": "Outlook"}, "gut", {"sicher": "ask", "voll": "ask"}),
        ("Permit aus früherem Schritt", click, send, "alt", {"sicher": "ask", "voll": "ask"}),
        ("Permit schon benutzt", click, send, "benutzt", {"sicher": "ask", "voll": "ask"}),
    ]
    bad, n = [], 0
    for name, req, info, kind, expect in cases:
        for mode, want in expect.items():
            permit = None
            if kind:
                permit = {"category": "andere" if kind == "andere" else "senden", "window": "WhatsApp",
                          "turn": 6 if kind == "alt" else 7, "used": kind == "benutzt"}
            got, why = guard.decide(req, mode, info, permit, 7)
            n += 1
            if got != want:
                bad.append(f"{name}/{mode}: {got} ({why})")
            if got == "allow" and kind == "gut" and mode != "yolo" and not permit["used"]:
                bad.append(f"{name}/{mode}: Permit nicht verbraucht")
    r.append(check(f"decide: {n} Fälle über alle Stufen", not bad, "; ".join(bad)))
    why = {m: guard.decide(click, m, err, None, 1)[1] for m in ("sicher", "voll")}
    r.append(check("Inspector-Fehler: sicher „Ziel nicht prüfbar“, voll mit Notiz-Text",
                   why == {"sicher": guard.UNCHECKED, "voll": guard.UNCHECKED_VOLL}, str(why)))
    p = {"category": "senden", "window": "WhatsApp", "turn": 3, "used": False}
    first = guard.decide(click, "sicher", send, p, 3)[0]
    second = guard.decide(click, "sicher", send, p, 3)[0]
    r.append(check("Permit gilt für genau eine Aktion", (first, second) == ("allow", "ask"), f"{first}, {second}"))

    r.append(check("Einstellungen: Default ohne Datei", guard.load_settings() == {"mode": "sicher", "cursor": True}))
    guard.save_settings({"mode": "voll"})
    guard.save_settings({"cursor": False})
    r.append(check("Einstellungen: speichern und laden", guard.load_settings() == {"mode": "voll", "cursor": False},
                   str(guard.load_settings())))
    guard.save_settings({"mode": "yolo"})
    saved = json.loads(guard.SETTINGS.read_text(encoding="utf-8"))
    r.append(check("Einstellungen: YOLO wird gespeichert, aber als „sicher“ geladen (gilt nur bis zum Neustart)",
                   saved["mode"] == "yolo" and guard.load_settings()["mode"] == "sicher", f"{saved}, {guard.load_settings()}"))
    guard.SETTINGS.write_text('{"mode": "turbo", "cursor": "ja"}', encoding="utf-8")
    r.append(check("Einstellungen: unbekannte Stufe -> sicher", guard.load_settings() == {"mode": "sicher", "cursor": True}))
    guard.SETTINGS.write_text("{kaputt", encoding="utf-8")
    r.append(check("Einstellungen: kaputte Datei -> Defaults", guard.load_settings() == {"mode": "sicher", "cursor": True}))
    # Integritätszeichen: Stufe außer „sicher“ nur mit gültigem tag (Schlüssel DPAPI-geschützt).
    guard.save_settings({"mode": "voll", "cursor": True})
    saved = json.loads(guard.SETTINGS.read_text(encoding="utf-8"))
    raw_key = guard.KEY.read_bytes()
    r.append(check("Einstellungen: tag gespeichert, Schlüsseldatei DPAPI-geschützt (nicht die 32 Rohbytes)",
                   len(saved.get("tag", "")) == 64 and len(raw_key) > 32 and guard._key() not in raw_key
                   and guard.load_settings()["mode"] == "voll", f"{saved}, {len(raw_key)}"))
    forged = {"selbst geschrieben ohne tag": {"mode": "voll", "cursor": True},
              "falsches tag": {"mode": "voll", "cursor": True, "tag": "0" * 64},
              "tag von „sicher“": {"mode": "voll", "cursor": True, "tag": guard._tag(guard._key(), "sicher")},
              "tag kein Text": {"mode": "voll", "cursor": True, "tag": 5}}
    bad = []
    for label, data in forged.items():
        guard.SETTINGS.write_text(json.dumps(data), encoding="utf-8")
        if guard.load_settings() != {"mode": "sicher", "cursor": True}:
            bad.append(label)
    guard.SETTINGS.write_text(json.dumps(saved), encoding="utf-8")
    guard.KEY.write_bytes(b"kaputt")
    if guard.load_settings()["mode"] != "sicher":
        bad.append("Schlüssel kaputt")
    guard.KEY.unlink()
    if guard.load_settings()["mode"] != "sicher":
        bad.append("Schlüssel fehlt")
    r.append(check("Einstellungen: Hochstufen über die Datei ohne gültiges tag -> sicher", not bad, str(bad)))
    guard.save_settings({"mode": "voll"})
    r.append(check("Einstellungen: fehlender Schlüssel wird beim Speichern neu angelegt",
                   guard.KEY.is_file() and guard.load_settings()["mode"] == "voll"))
    guard.SETTINGS.unlink()

    texts = [desktop.refused_text("senden", "Senden", False, 120), desktop.refused_text("loeschen", "Löschen", False, 120),
             desktop.refused_text("senden", "Senden", True, 120), desktop.refused_text(None, None, False, 120)]
    r.append(check("Abschlusstexte nach Ablehnung/Zeitgrenze",
                   texts == ["Nicht gesendet – du hast abgelehnt.", "„Löschen“ nicht ausgeführt – du hast abgelehnt.",
                             "Nicht ausgeführt – keine Freigabe innerhalb von 2 Minuten.",
                             "Nicht ausgeführt – du hast abgelehnt."], str(texts)))
    return r


def part_engine():
    r = []
    W = (1440, 810, [(0, 0, 1920, 1080)], 1)

    # Stufe nur beim Start aus der Datei, nie über reload(); YOLO aus der Datei -> sicher.
    guard.save_settings({"mode": "voll"})
    e = Scripted()
    r.append(check("Start liest Stufe aus der Datei (voll)", e.mode == "voll"))
    guard.save_settings({"mode": "yolo"})
    e.mode = "sicher"
    e.reload()
    r.append(check("reload() ändert die Stufe nicht (kein Selbst-Hochstufen)", e.mode == "sicher"))
    e.close()
    e = Scripted()
    r.append(check("Neustart mit YOLO in der Datei -> sicher", e.mode == "sicher"))
    e.close()
    guard.SETTINGS.unlink()

    # request_approval: Karte, hold-Zeilen an die exe, falsche id ignoriert, Hotkey-Ja -> Permit, Notiz.
    e = Scripted()
    e.proc = FakeProc()
    e.turn_no = 5
    fut = e.start(e.function(approval_call(**VIDEO), *W))
    card = e.wait_card()
    rows = rows_of(card)
    r.append(check("Karte gemeldet (Quelle modell, Titel, Untertitel, Hotkey, frisches Bild ohne Hinweis, point)",
                   card is not None and card["source"] == "modell" and card["title"] == "Freigabe: Senden"
                   and card["subtitle"] == "Zuruf fragt vor dem Ausführen" and card["hotkey"] == "Strg+Alt+Enter"
                   and card["timeout"] == 120 and card["thumb"] and "Bild" not in rows and card["point"] is None,
                   str(card and {**card, "thumb": len(card["thumb"])})))
    r.append(check("Karte: erste Zeile „Aktion“, dann Empfänger, Datei, Fenster",
                   card and [k for k, _ in card["rows"]] == ["Aktion", "Empfänger", "Datei", "Fenster"]
                   and "urlaub.mp4" in rows["Aktion"] and rows["Empfänger"] == "Felix", str(card and card["rows"])))
    r.append(check("hold:true an die exe, solange die Karte offen ist", e.proc.stdin.lines() == [{"hold": True}],
                   str(e.proc.stdin.lines())))
    e.resolve("falsche-id", True)
    time.sleep(.3)
    r.append(check("falsche Karten-id wird ignoriert", not fut.done()))
    e.busy = True                      # Sprache bestätigt nie (busy, damit es kein neuer Auftrag wird)
    e.submit("ja, mach")
    time.sleep(.3)
    r.append(check("„ja“ per Sprache bestätigt nicht, Hinweis auf den Hotkey als Toast (nicht ins Gespräch)",
                   not fut.done() and e.toasts() == ["Freigeben geht nur mit Strg+Alt+Enter"]
                   and "Freigeben geht nur mit Strg+Alt+Enter" not in e.memos() and e.steer == ["ja, mach"],
                   f"{e.toasts()}, {e.memos()}, {e.steer}"))
    e.steer = []
    e.resolve(card["id"], True)
    out = fut.result(5)["output"]
    r.append(check("Hotkey-Ja -> „Freigegeben“ + Permit (Kategorie, Fenster, Schritt)",
                   out == "Freigegeben" and e.permit == {"category": "senden", "window": "WhatsApp", "turn": 5, "used": False},
                   f"{out}, {e.permit}"))
    r.append(check("hold:false nach der Entscheidung", e.proc.stdin.lines() == [{"hold": True}, {"hold": False}],
                   str(e.proc.stdin.lines())))
    r.append(check("Notiz „Freigegeben: Senden – …“", e.memos()[-1] == "Freigegeben: Senden – " + VIDEO["summary"],
                   str(e.memos()[-1:])))
    r.append(check("Karte danach ausgeblendet", e.cards()[-1] is None))

    # Ablehnung, Zeitgrenze, gesprochenes Nein, Stopp: Permit weg, Notizen.
    fut = e.start(e.function(approval_call(**VIDEO), *W))
    card = e.wait_card(2)
    e.resolve(card["id"], False)
    out = fut.result(5)["output"]
    r.append(check("Ablehnung -> „Abgelehnt – nicht ausführen“, Permit verworfen, Notiz",
                   out == "Abgelehnt – nicht ausführen" and e.permit is None and e.refused == "senden"
                   and e.memos()[-1].startswith("Abgelehnt: Senden – "), f"{out}, {e.permit}, {e.memos()[-1:]}"))
    e.approval_timeout = .3
    out = e.sync(e.function(approval_call(**VIDEO), *W))["output"]
    r.append(check("Zeitgrenze -> „Keine Antwort – nicht ausführen“, Notiz",
                   out == "Keine Antwort – nicht ausführen" and e.memos()[-1].startswith("Keine Freigabe (Zeit abgelaufen): Senden"),
                   f"{out}, {e.memos()[-1:]}"))
    e.approval_timeout = 120
    fut = e.start(e.function(approval_call(**VIDEO), *W))
    e.wait_card(4)
    steers = len([1 for k, _ in e.log if k == "steer"])
    e.submit("Nein, nicht an Felix!")
    out = fut.result(5)["output"]
    time.sleep(.1)
    r.append(check("gesprochenes „Nein“ lehnt ab, Notiz „Per Sprache abgelehnt“, KEIN Folgeauftrag/steer",
                   out == "Abgelehnt – nicht ausführen" and e.steer == [] and "Per Sprache abgelehnt" in e.memos()
                   and len([1 for k, _ in e.log if k == "steer"]) == steers, f"{out}, steer={e.steer}, {e.memos()[-3:]}"))
    # Ein Nein kurz NACH dem Schließen (Esc kam vor der Spracherkennung) wird kein Folgeauftrag.
    e.submit("nee, lass das")
    time.sleep(.2)
    late = list(e.steer)
    e.card_closed = (time.monotonic() - 4, False)
    e.submit("nein")
    time.sleep(.2)
    r.append(check("Nein bis 3 s nach dem Schließen einer abgelehnten Karte: kein Folgeauftrag; danach normal",
                   late == [] and e.steer == ["nein"], f"{late}, {e.steer}"))
    e.steer = []
    no = ["nein", "Nö", "nee", "no", "nope", "stopp", "stop", "halt", "abbrechen", "lass das", "bitte nicht",
          "ach doch nicht", "nicht senden"]
    no += ["halt, warte", "no way"]
    yes = ["ja", "Nordsee", "nochmal", "Notiz", "halte kurz", "Nonstop", "senden", "noch nicht fertig?",
           "das ist halt so", "halt mal eben die Datei offen", "ich hab halt keine Zeit", "no problem, mach weiter so"]
    bad = [t for t in no if not desktop.refuses(t)] + [t for t in yes if desktop.refuses(t)]
    r.append(check("Nein-Erkennung: nee/nope/lass das/stopp …; „halt“/„no“ nur als erstes Wort von <= 3 Wörtern",
                   not bad, str(bad)))
    e.busy = False
    e.permit = {"category": "senden", "window": "WhatsApp", "turn": 5, "used": False}
    fut = e.start(e.function(approval_call(**VIDEO), *W))
    e.wait_card(5)
    e.stop()
    out = fut.result(5)["output"]
    r.append(check("stop() während Karte -> abgelehnt, Permit weg", out == "Abgelehnt – nicht ausführen" and e.permit is None, out))
    e.close()

    # YOLO: keine Karte für das Modell, Stufe wird gemeldet, Anweisungen passen zur Stufe.
    e = Scripted()
    sicher = e.instructions()
    e.mode = "yolo"
    out = e.sync(e.function(approval_call(**VIDEO), *W))["output"]
    r.append(check("YOLO: sofort „Freigegeben (YOLO)“ ohne Karte", out == "Freigegeben (YOLO)" and not e.cards(), out))
    r.append(check("Stufe wird gemeldet", ("mode", "yolo") in e.log))
    r.append(check("Anweisungen je Stufe", "zuerst request_approval" in sicher and "unwiderruflichen Schritten" not in sicher
                   and "YOLO-Modus" in e.instructions() and "zuerst request_approval" not in e.instructions()))
    e.mode = "turbo"
    r.append(check("unbekannte Stufe -> sicher", e.mode == "sicher"))
    e.close()

    # API-Sicherheitsprüfung: Karte in allen Stufen, deutscher Text, konkrete Aktion, hold, kein Permit.
    checks = [{"id": "sc1", "code": "malicious_instructions", "message": "We've detected instructions that may cause …"}]
    api = {"type": "computer_call", "call_id": "c9", "pending_safety_checks": checks,
           "actions": [{"type": "click", "x": 720, "y": 405}, {"type": "type", "text": "max@example.com"}]}
    for mode in ("sicher", "yolo"):
        e = Scripted([(api, "", [])])
        e.mode = mode
        e.proc = FakeProc()
        fut = e.start(e.turn(0, {**EVENT, "image": jpeg()}, "Mach weiter"))
        card = e.wait_card()
        rows = rows_of(card)
        r.append(check(f"API-Prüfung: Karte deutsch, Aktion konkret, Bild und Punkt ({mode})",
                       card is not None and card["source"] == "api" and card["subtitle"] == "Sicherheitsprüfung von OpenAI"
                       and rows.get("Prüfung") == "Die Seite enthält fremde Anweisungen an Zuruf."
                       and card["rows"][0][0] == "Aktion" and "Klick auf „Senden“" in rows["Aktion"]
                       and "max@example.com" in rows["Aktion"] and card["point"] == list(SENDEN)
                       and size_of(card["thumb"]) == (480, 270), str(card and {**card, "thumb": len(card["thumb"])})))
        if card:
            e.resolve(card["id"], True)
        reply = fut.result(5)
        item = e.output_item("data:image/jpeg;base64,")
        r.append(check(f"API-Ja führt aus, bestätigt die Prüfung, gibt KEIN Permit ({mode})",
                       reply == {"action": "view", "commands": ["click 720,405", "type max@example.com"]}
                       and item.get("acknowledged_safety_checks") == checks and e.permit is None
                       and e.proc.stdin.lines() == [{"hold": True}, {"hold": False}],
                       f"{reply}, {item.get('acknowledged_safety_checks')}, {e.permit}, {e.proc.stdin.lines()}"))
        e.close()
    e = Scripted([({**api, "pending_safety_checks": [{"id": "x", "code": "neu", "message": "Original text"}]}, "", [])])
    fut = e.start(e.turn(0, EVENT, "Mach weiter"))
    card = e.wait_card()
    e.resolve(card["id"], False)
    reply = fut.result(5)
    r.append(check("API: unbekannter Code -> Originaltext; Nein verwirft die Aktion",
                   rows_of(card).get("Prüfung") == "Original text" and reply["action"] == "done"
                   and reply["text"].startswith("Abgebrochen") and e.prev is None and e.pending is None, f"{card}, {reply}"))
    e.close()

    # Abgelehnte Freigabe und Klick im selben Modellschritt: der Klick wird nicht ausgeführt.
    both = {"type": "computer_call", "call_id": "c2", "actions": [{"type": "click", "x": 720, "y": 405}]}
    e = Scripted([(both, "", [approval_call(**VIDEO)])])
    fut = e.start(e.turn(0, EVENT, "Schick Felix das Video"))
    e.resolve(e.wait_card()["id"], False)
    reply = fut.result(5)
    r.append(check("abgelehnt + Klick im selben Schritt -> nichts ausgeführt",
                   reply == {"action": "done", "text": "Nicht gesendet – du hast abgelehnt."}, str(reply)))
    e.close()

    # Permit gilt nur bis zum nächsten Schritt und wird bei neuer Aufgabe verworfen.
    e = Scripted([(None, "Fertig.", [])])
    e.permit = {"category": "senden", "window": "WhatsApp", "turn": 0, "used": False}
    e.sync(e.turn(0, EVENT, "x"))
    r.append(check("neuer Modellschritt verwirft das Permit", e.permit is None and e.turn_no == 1))
    e.close()

    # ZURUF_GUARD-Prüfung (Engine.check) mit Fake-Inspector.
    e = Scripted(focus="Senden")
    e.shot = (jpeg(), (1440, 810), (0, 0, 1920, 1080))
    click = {"id": 1, "cmd": "click 960,540", "kind": "click", "x": 960, "y": 540, "local": None, "window": "WhatsApp"}
    fut = e.start(e.check(click))
    card = e.wait_card()
    r.append(check("Klick auf Senden: Karte (klick, Untertitel, Aktion zuerst, Punkt, Bild 480×270)",
                   card is not None and card["source"] == "klick" and card["title"] == "Freigabe: Senden"
                   and card["subtitle"] == "Erkannt vor dem Klick" and card["rows"][0] == ["Aktion", "Klick auf „Senden“"]
                   and card["point"] == [960, 540] and size_of(card["thumb"]) == (480, 270),
                   str(card and {**card, "thumb": len(card["thumb"])})))
    e.resolve(card["id"], True)
    r.append(check("Hotkey-Ja -> ok und card:true an die exe", fut.result(5) == (True, "vom Nutzer freigegeben", True)))
    n = len(e.cards())
    e.permit = {"category": "senden", "window": "WhatsApp", "turn": e.turn_no, "used": False}
    out = e.sync(e.check(click))
    r.append(check("Permit des Modells: Klick ohne zweite Karte, card:false, Permit verbraucht",
                   out == (True, "freigegeben", False) and len(e.cards()) == n and e.permit["used"], str(out)))
    for label, permit in (("anderes Fenster", {"window": "Outlook"}), ("früherer Schritt", {"turn": e.turn_no - 1}),
                          ("Kategorie andere", {"category": "andere"})):
        e.permit = {"category": "senden", "window": "WhatsApp", "turn": e.turn_no, "used": False, **permit}
        shown = len([c for c in e.cards() if c])
        fut = e.start(e.check(click))
        card = e.wait_card(shown + 1)
        if card:
            e.resolve(card["id"], True)
        fut.result(5)
        r.append(check(f"Permit gilt nicht bei {label}: Karte", card is not None))
    n = len(e.cards())
    out = e.sync(e.check({**click, "x": 100, "y": 100, "cmd": "click 100,100"}))
    r.append(check("Klick auf „Weiter“ ohne Karte", out[0] and len(e.cards()) == n))
    asked = len(e.inspector.asked)
    out = e.sync(e.check({**click, "kind": "rightclick", "cmd": "click 960,540 right"}))
    r.append(check("Rechtsklick ohne Karte und ohne Inspector", out[0] and len(e.cards()) == n and len(e.inspector.asked) == asked))
    e.permit = None
    e.declined = None
    shown = len([c for c in e.cards() if c])
    fut = e.start(e.check({"id": 4, "cmd": "press enter", "kind": "press", "keys": "enter", "local": None, "window": "WhatsApp"}))
    card = e.wait_card(shown + 1)
    e.permit = {"category": "senden", "window": "WhatsApp", "turn": e.turn_no, "used": False}
    e.resolve(card["id"], False)
    ok, why, shown = fut.result(5)
    r.append(check("Enter mit Senden-Knopf nahe Fokus: Karte „könnte … auslösen“, Nein -> abgelehnt, Permit weg",
                   not ok and not shown and "abgelehnt" in why and card["subtitle"] == "Erkannt vor der Taste"
                   and card["rows"][0] == ["Aktion", "Enter könnte „Senden“ auslösen"] and e.permit is None
                   and e.declined == "Nicht gesendet – du hast abgelehnt.", f"{card}, {why}, {e.declined}"))

    def ask_card(req, inspector=None, resolve=True, mode=None):
        """Eine Anfrage prüfen; gibt (Karte oder None, Ergebnis)."""
        if inspector:
            e.inspector = inspector
        if mode:
            e.mode = mode
        n = len([c for c in e.cards() if c])
        fut = e.start(e.check(req))
        end = time.time() + 5
        while not fut.done() and time.time() < end and len([c for c in e.cards() if c]) == n:
            time.sleep(.01)
        card = [c for c in e.cards() if c][n] if len([c for c in e.cards() if c]) > n else None
        if card:
            e.resolve(card["id"], resolve)
        return card, fut.result(5)

    space = {"id": 6, "cmd": "press space", "kind": "press", "keys": "space", "local": None, "window": "Shop"}
    card, out = ask_card(space, FakeInspector({"name": "Jetzt kaufen", "via": "focus", "window": "Shop"}))
    r.append(check("Leertaste auf fokussiertem „Jetzt kaufen“: Karte", card and card["title"] == "Freigabe: Kaufen"
                   and card["rows"][0] == ["Aktion", "Leertaste auf „Jetzt kaufen“"] and e.inspector.asked == ["focused"],
                   str(card)))
    card, out = ask_card(space, FakeInspector({"name": "Weiter", "via": "focus"}))
    r.append(check("Leertaste auf „Weiter“: keine Karte", card is None and out[0]))
    drag = {"id": 7, "cmd": "drag 720,405 900,600", "kind": "drag", "x": 960, "y": 540, "x2": 1200, "y2": 800,
            "local": None, "window": "WhatsApp"}
    card, out = ask_card(drag, FakeInspector(), resolve=False)
    r.append(check("Ziehen ab „Senden“: Karte, Start und Ende geprüft, Nein -> nicht ausgeführt",
                   card and card["rows"][0] == ["Aktion", "Ziehen ab „Senden“"] and card["point"] == [960, 540]
                   and e.inspector.asked == [(960, 540), (1200, 800)] and out[0] is False, f"{card}, {out}"))
    card, out = ask_card({**drag, "id": 71, "x": 100, "y": 100, "x2": 960, "y2": 540}, FakeInspector(), resolve=False)
    r.append(check("Ziehen auf „Senden“ (Endpunkt, Menü drücken-ziehen-loslassen): Karte am Endpunkt",
                   card and card["title"] == "Freigabe: Senden" and card["rows"][0] == ["Aktion", "Ziehen auf „Senden“"]
                   and card["point"] == [960, 540] and out[0] is False, f"{card and card['rows']}, {out}"))
    # Chat-App ohne lesbaren Senden-Knopf: Enter im Textfeld sendet (Programmname).
    enter = {"id": 72, "cmd": "press enter", "kind": "press", "keys": "enter", "local": None, "window": "WhatsApp"}
    APP[0] = "WhatsApp.exe"
    card, out = ask_card(enter, FakeInspector({"name": "", "via": "focus", "control": "Edit", "focus": "Nachricht",
                                               "window": "WhatsApp", "target": True}), resolve=False)
    r.append(check("Enter im WhatsApp-Textfeld ohne Knopf: Karte „Enter sendet in WhatsApp“",
                   card and card["title"] == "Freigabe: Senden" and card["rows"][0] == ["Aktion", "Enter sendet in WhatsApp"]
                   and out[0] is False, str(card and card["rows"])))
    card, out = ask_card(enter, FakeInspector(error=True), resolve=False, mode="voll")
    r.append(check("Enter in WhatsApp, Fokus nicht lesbar (voll): trotzdem Karte", card and card["title"] == "Freigabe: Senden",
                   str(card and card["rows"])))
    APP[0] = "Code.exe"
    card, out = ask_card(enter, FakeInspector({"name": "", "via": "focus", "control": "Edit", "focus": "Nachricht",
                                               "window": "Code", "target": True}), mode="sicher")
    r.append(check("Enter in anderem Programm ohne Knopf: keine Karte", card is None and out[0], str(card)))
    # Zugriffstaste im offenen Menü/Dialog.
    menu = {"name": "Löschen", "control": "MenuItem", "window": "Explorer", "target": True, "via": "access"}
    card, out = ask_card({"id": 73, "cmd": "press l", "kind": "press", "keys": "l", "local": None, "window": "Explorer"},
                         FakeInspector(access=menu), resolve=False)
    r.append(check("Taste „l“ im Kontextmenü auf „Löschen“: Karte", card and card["title"] == "Freigabe: Löschen"
                   and card["rows"][0] == ["Aktion", "Taste L wählt „Löschen“"] and e.inspector.asked == [("access", "l")]
                   and out[0] is False, str(card and card["rows"])))
    yes = {"name": "Ja", "control": "Button", "window": "Datei löschen", "target": True, "via": "access",
           "dialog": ["Datei löschen", "Möchten Sie diese Datei endgültig löschen?"]}
    card, out = ask_card({"id": 74, "cmd": "hotkey alt+j", "kind": "hotkey", "keys": "alt+j", "local": None,
                          "window": "Datei löschen"}, FakeInspector(access=yes), resolve=False)
    r.append(check("Alt+J auf „&Ja“ im Löschdialog: Karte mit Dialogtext", card and card["title"] == "Freigabe: Löschen"
                   and "endgültig" in rows_of(card).get("Dialog", ""), str(card and card["rows"])))
    real_menu = guard.menu_or_dialog
    for open_menu, want in ((False, None), (True, "Freigabe: Ziel nicht prüfbar")):
        guard.menu_or_dialog = lambda: open_menu
        card, out = ask_card({"id": 75, "cmd": "press l", "kind": "press", "keys": "l", "local": None, "window": "x"},
                             FakeInspector(error=True), resolve=False)
        r.append(check(f"Taste „l“, UIA nicht lesbar, Win32-Menü {'offen: Karte' if open_menu else 'zu: keine Karte'}",
                       (card or {}).get("title") == want, str(card)))
    guard.menu_or_dialog = real_menu
    wipe = {"id": 8, "cmd": "hotkey shift+delete", "kind": "hotkey", "keys": "shift+delete",
            "local": "Tastenkombination shift+delete", "window": "Explorer"}
    card, out = ask_card(wipe, FakeInspector(), mode="voll")
    r.append(check("Umschalt+Entf in voll: Karte „Löschen“", card and card["title"] == "Freigabe: Löschen"
                   and card["rows"][0] == ["Aktion", "Umschalt + Entf löscht ohne Papierkorb"], str(card)))
    card, out = ask_card(wipe, mode="sicher")
    r.append(check("Umschalt+Entf in sicher: Regel-Karte", card and card["source"] == "regel"
                   and card["rows"][0] == ["Aktion", "Umschalt + Entf löscht ohne Papierkorb"], str(card)))
    dialog = {"name": "Ja", "control": "Button", "window": "Datei löschen", "target": True,
              "dialog": ["Datei löschen", "Möchten Sie diese Datei endgültig löschen?"]}
    card, out = ask_card({**click, "id": 9}, FakeInspector(point=dialog), mode="voll")
    r.append(check("Klick auf „Ja“ im Dialog „endgültig löschen“: Karte mit Dialogtext (auch voll)",
                   card and card["title"] == "Freigabe: Löschen" and card["rows"][0] == ["Aktion", "Klick auf „Ja“"]
                   and "endgültig löschen" in rows_of(card).get("Dialog", ""), str(card)))
    enter_ja = {"id": 10, "cmd": "press enter", "kind": "press", "keys": "enter", "local": None, "window": "Datei löschen"}
    card, out = ask_card(enter_ja, FakeInspector({**dialog, "via": "focus"}))
    r.append(check("Enter auf „Ja“ im Löschdialog: Karte", card and card["title"] == "Freigabe: Löschen", str(card)))
    e.mode = "sicher"
    card, out = ask_card({**click, "id": 11}, FakeInspector(error=True), resolve=False)
    r.append(check("Inspector-Fehler (sicher): Karte „Ziel nicht prüfbar“", card and card["title"] == "Freigabe: Ziel nicht prüfbar"
                   and card["rows"][0] == ["Aktion", "Klick – Ziel nicht erkennbar"] and out[0] is False, str(card)))
    notes = len(e.memos())
    card, out = ask_card({**click, "id": 12}, FakeInspector(error=True), mode="voll")
    r.append(check("Inspector-Fehler (voll): ohne Karte, mit Notiz", card is None and out[0]
                   and e.memos()[notes:] == [guard.UNCHECKED_VOLL], f"{card}, {e.memos()[notes:]}"))

    e.mode = "sicher"
    e.step_lines, e.step_pos = ["click 10,10", "type Remove-Item C:\\Daten -Recurse", "press enter"], 0
    term = {"id": 13, "cmd": "press enter", "kind": "press", "keys": "enter",
            "local": "Enter in einem Terminal-Fenster (führt einen Befehl aus)", "window": "PowerShell"}
    card, out = ask_card(term)
    rows = rows_of(card)
    r.append(check("Terminal-Enter: Zeile „Befehl im Terminal“ = getippter Text, keine rohe Befehlszeile",
                   card and card["source"] == "regel" and card["subtitle"] == "Riskante Eingabe"
                   and card["rows"][0][0] == "Aktion" and rows.get("Befehl im Terminal") == "Remove-Item C:\\Daten -Recurse"
                   and "Befehl" not in rows, str(card)))
    card, _ = ask_card({"id": 14, "cmd": "hotkey alt+f4", "kind": "hotkey", "keys": "alt+f4",
                        "local": "Tastenkombination alt+f4", "window": "Editor"})
    r.append(check("Alt+F4: „Schließt „Editor““", card and card["rows"][0] == ["Aktion", "Schließt „Editor“"], str(card)))
    card, _ = ask_card({"id": 15, "cmd": "hotkey win+r", "kind": "hotkey", "keys": "win+r",
                        "local": "Tastenkombination win+r", "window": "Explorer"})
    r.append(check("Win+R: „Öffnet „Ausführen““", card and card["rows"][0] == ["Aktion", "Öffnet „Ausführen“"], str(card)))
    e.mode = "voll"
    n = len(e.cards())
    out = e.sync(e.check({"id": 16, "cmd": "hotkey alt+f4", "kind": "hotkey", "keys": "alt+f4",
                          "local": "Alt+F4 schließt das Fenster", "window": "Editor"}))
    r.append(check("lokale Regel (voll): ohne Karte", out[0] and len(e.cards()) == n))
    e.mode = "yolo"
    e.inspector = FakeInspector()
    notes = len(e.memos())
    out = e.sync(e.check(click))
    r.append(check("yolo: Klick auf Senden ohne Karte, Notiz „YOLO: …“",
                   out == (True, "YOLO", False) and len(e.cards()) == n
                   and e.memos()[notes:] == ["YOLO: Klick auf „Senden“ in „WhatsApp“"], f"{out}, {e.memos()[notes:]}"))
    e.inspector = FakeInspector(focus="Senden")
    notes = len(e.memos())
    out = e.sync(e.check({"id": 17, "cmd": "press enter", "kind": "press", "keys": "enter",
                          "local": "Enter in einem Terminal-Fenster", "window": "WhatsApp"}))
    r.append(check("yolo mit lokaler Regel: Ziel trotzdem gelesen, Notiz „YOLO: …“",
                   out == (True, "YOLO", False) and e.memos()[notes:] == ["YOLO: Enter könnte „Senden“ auslösen in „WhatsApp“"],
                   f"{out}, {e.memos()[notes:]}"))
    e.inspector = FakeInspector()

    # Antwortzeile an die exe: genau {"guard": id, "ok": bool, "why": str, "card": bool}.
    proc = FakeProc()
    e.sync(e.guard_line(json.dumps(click), proc))
    e.sync(e.guard_line("{kaputt", proc))
    lines = proc.stdin.lines()
    r.append(check("Antwortzeilen an die exe (mit card)", lines[0] == {"guard": 1, "ok": True, "why": "YOLO", "card": False}
                   and lines[1]["ok"] is False and lines[1]["guard"] is None and lines[1]["card"] is False, str(lines)))

    class Broken(FakeInspector):
        def at_point(self, x, y, limit=None):
            raise RuntimeError("kaputt")
    e.mode, e.inspector = "sicher", Broken()
    proc = FakeProc()
    e.sync(e.guard_line(json.dumps({**click, "id": 21}), proc))
    r.append(check("Ausnahme in der Prüfung: trotzdem Antwort ok:false „Prüfung fehlgeschlagen: …“, card:false",
                   proc.stdin.lines() == [{"guard": 21, "ok": False, "why": "Prüfung fehlgeschlagen: RuntimeError",
                                           "card": False}], str(proc.stdin.lines())))

    # Kartenbild frisch vom Bildschirm (physische Pixel), nur bei Fehler aus dem letzten Modellbild + Hinweis.
    b64, fresh = e.thumb([960, 540])
    wb64, wfresh = e.thumb(None)
    r.append(check("Kartenbild frisch: 480×270 um den Punkt, ohne Punkt Vordergrundfenster ≤ 480×300",
                   fresh and size_of(b64) == (480, 270) and wfresh and all(v <= m for v, m in zip(size_of(wb64), (480, 300))),
                   f"{fresh}, {b64 and size_of(b64)}, {wfresh}"))
    e.shot = (jpeg(), (1440, 810), (0, 0, 1920, 1080))

    def fail(point):
        raise OSError("kein Bild")
    e.grab_now = fail
    sizes = [size_of(e.thumb([0, 0])[0]), size_of(e.thumb([1919, 1079])[0]), size_of(e.thumb(None)[0] or jpeg(1, 1)),
             size_of(e.thumb([5000, 5000])[0] or jpeg(1, 1))]
    stale = e.thumb([1, 1])[1]
    shot, e.shot = e.shot, ("kaputt", (1440, 810), (0, 0, 1920, 1080))
    r.append(check("Kartenbild Rückfall: 480×270 auch am Rand, sonst höchstens 480×300, nicht frisch, Fehler -> leer",
                   sizes[:2] == [(480, 270)] * 2 and all(w <= 480 and h <= 300 for w, h in sizes[2:]) and stale is False
                   and e.thumb([1, 1]) == ("", False), str(sizes)))
    e.shot = shot
    card, _ = ask_card({**click, "id": 22}, FakeInspector(), mode="sicher")
    r.append(check("Kartenbild aus dem Modellbild: Zeile „Bild: Stand vor diesem Schritt“ (zuletzt)",
                   card and card["rows"][-1] == ["Bild", "Stand vor diesem Schritt"] and card["thumb"], str(card and card["rows"])))
    e.close()
    return r


def part_engine2():
    """Karten-ids, Tasten loslassen, exe-Ende während Karte, Stopp/Ablehnung im Schritt, ZURUF_GUARD_DROPPED."""
    r = []
    W = (1440, 810, [(0, 0, 1920, 1080)], 1)
    a, b = Scripted(), Scripted()
    ids = []
    for e in (a, b):
        fut = e.start(e.function(approval_call(**VIDEO), *W))
        ids.append(e.wait_card()["id"])
        e.resolve(ids[-1], False)
        fut.result(5)
        e.close()
    r.append(check("Karten-ids prozessweit eindeutig (neue Engine beginnt nicht wieder bei k1)",
                   ids[0] != ids[1] and all(i.startswith("k") and len(i) > 8 for i in ids), str(ids)))

    # hold:false erst, wenn Strg/Alt/Enter losgelassen sind.
    calls = []
    desktop.keys_down = lambda: calls.append(time.time()) or len(calls) <= 20
    e = Scripted()
    e.proc = FakeProc()
    fut = e.start(e.function(approval_call(**VIDEO), *W))
    e.resolve(e.wait_card()["id"], True)
    t = time.time()
    fut.result(5)
    r.append(check("hold:false erst nach dem Loslassen der Freigabe-Tasten", len(calls) > 20
                   and e.proc.stdin.lines() == [{"hold": True}, {"hold": False}] and time.time() - t >= .15,
                   f"{len(calls)} Abfragen, {e.proc.stdin.lines()}"))
    calls.clear()
    desktop.keys_down = lambda: True                     # Taste klemmt: höchstens 3 s
    fut = e.start(e.function(approval_call(**VIDEO), *W))
    e.resolve(e.wait_card(2)["id"], True)
    t = time.time()
    fut.result(10)
    r.append(check("Taste klemmt: hold:false nach höchstens ~3 s", 2.8 <= time.time() - t <= 4.5, f"{time.time() - t:.1f} s"))
    desktop.keys_down = lambda: False
    e.close()

    # exe endet, während eine hold-Karte offen ist: Karte zu, Notiz, kein weiterer Modellaufruf.
    e = Scripted([(None, "", [approval_call(**VIDEO)]), (None, "ZWEITER AUFRUF", [])])
    e.proc = FakeProc()
    fut = e.start(e.turn(0, EVENT, "Schick Felix das Video"))
    e.wait_card()
    e.proc.returncode = 1
    reply = fut.result(5)
    r.append(check("exe endet während Modell-Karte: Karte zu, Notiz „Abgebrochen – Zuruf wurde unterbrochen“, "
                   "kein weiterer Modellaufruf", reply == {"action": "done", "text": desktop.BROKEN + "."}
                   and e.cards()[-1] is None and desktop.BROKEN in e.memos() and len(e.sent) == 1
                   and e.proc.stdin.lines() == [{"hold": True}], f"{reply}, {e.memos()}, {len(e.sent)} Aufrufe"))
    e.close()

    # Stopp während Modell-Karte: sofort fertig, kein weiterer Modellaufruf.
    e = Scripted([(None, "", [approval_call(**VIDEO)]), (None, "ZWEITER AUFRUF", [])])
    fut = e.start(e.turn(0, EVENT, "Schick Felix das Video"))
    e.wait_card()
    e.stop()
    reply = fut.result(5)
    r.append(check("Stopp während Modell-Karte: „Gestoppt.“ ohne weiteren Modellaufruf",
                   reply == {"action": "done", "text": "Gestoppt."} and len(e.sent) == 1 and e.prev is None,
                   f"{reply}, {len(e.sent)} Aufrufe"))
    e.close()

    # Ablehnung in einer Zwischenrunde gilt für den ganzen Schritt.
    later = {"type": "computer_call", "call_id": "c5", "actions": [{"type": "click", "x": 720, "y": 405}]}
    e = Scripted([(None, "", [approval_call(**VIDEO)]), (later, "", [])])
    fut = e.start(e.turn(0, EVENT, "Schick Felix das Video"))
    e.resolve(e.wait_card()["id"], False)
    reply = fut.result(5)
    r.append(check("abgelehnt in Zwischenrunde, Klick in der nächsten Antwort desselben Schritts -> nichts ausgeführt",
                   reply == {"action": "done", "text": "Nicht gesendet – du hast abgelehnt."} and len(e.sent) == 2, str(reply)))
    e.close()

    # ZURUF_GUARD_DROPPED: die exe verwirft eine freigegebene Eingabe -> Notiz und Ergebnis.
    async def fake_exe(*args, **kw):
        assert "--dry-input" in args and "--fake-screens" in args
        out = asyncio.StreamReader()
        out.feed_data(('ZURUF_GUARD_DROPPED {"id": 1, "why": "Freigabe-Tasten noch gedrückt"}\n'
                       "Ergebnis: Unterbrochen\n").encode())
        out.feed_eof()
        proc = FakeProc()
        proc.stdout, proc.returncode = out, 0
        return proc
    e = Scripted()
    e.extra_args = ["--dry-input", "--fake-screens", "1920x1080"]
    desktop.asyncio.create_subprocess_exec = fake_exe
    try:
        e.sync(e.on_utterance("Testauftrag"))
    finally:
        desktop.asyncio.create_subprocess_exec = guarded
    agent = [v for k, v in e.log if k == "agent"]
    r.append(check("ZURUF_GUARD_DROPPED -> Notiz „Nicht ausgeführt: …“ und Ergebnis",
                   "Nicht ausgeführt: Freigabe-Tasten noch gedrückt" in e.memos()
                   and agent == ["Nicht ausgeführt: Freigabe-Tasten noch gedrückt."], f"{e.memos()}, {agent}"))
    e.close()
    return r


NOISE = ("Live-Ziel oder Freigabe verloren", "Eingabe durch Nutzer",     # echte Eingaben am PC
         "Nutzer hat Maus/Tastatur benutzt")
TRIES = 6


def wait_idle(need_ms=1500, limit_s=20):
    """Wartet, bis am PC need_ms lang keine Eingabe kam (GetLastInputInfo); höchstens limit_s."""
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


def disturbed(retries):
    """Zusatz für die Fehlermeldung, wenn alle Versuche durch echte Eingaben gestört waren."""
    return f" – Umgebung gestört: {retries}× durch echte Eingaben am PC unterbrochen, bitte ohne Eingaben wiederholen" \
        if retries >= TRIES else ""


def e2e(script, mode="sicher", focus=None, decide=None, tries=TRIES, ok=None):
    """Eine Aufgabe mit echter exe (Trockenlauf). decide(e, card) -> True/False/None (None: nicht antworten).
    Echte Maus-/Tastatureingaben am PC brechen die exe ab („Live-Ziel oder Freigabe verloren“, „Eingabe durch
    Nutzer“) oder lassen eine freigegebene Eingabe als „stale“ verwerfen (anderes Fenster vorne, 0 Klicks): dann
    neu, vorher auf Leerlauf warten. ok(e, answer) sagt, ob der Lauf ungestört war (Standard: nicht abgebrochen).
    e.spawns: exe-Starts in genau diesem Versuch."""
    for attempt in range(tries):
        wait_idle()
        before = len(SPAWNED)
        e = Scripted([tuple(s) for s in script], focus=focus)
        e.mode = mode
        e.extra_args = ["--dry-input", "--fake-screens", "1920x1080"]
        fut = e.start(e.on_utterance("Testauftrag"))
        seen = 0
        while not fut.done():
            shown = [c for c in e.cards() if c]
            if decide and len(shown) > seen:
                seen = len(shown)
                yes = decide(e, shown[-1])
                if yes is not None:
                    e.resolve(shown[-1]["id"], yes)
            time.sleep(.01)
        fut.result()
        e.close()
        e.spawns = len(SPAWNED) - before
        answer = next((v for k, v in e.log if k == "agent"), "")
        # Die exe meldet eine wegen echter Eingabe verworfene Aktion nur dem Modell (Rückmeldung im nächsten
        # Schritt); das geskriptete Modell antwortet trotzdem „Erledigt.“. Auch das ist eine gestörte Umgebung.
        noisy = [n for n in NOISE if n in answer or n in json.dumps(e.sent, ensure_ascii=False)]
        if not noisy and (ok is None or ok(e, answer)):
            return e, answer, attempt
        time.sleep(.7)
    if noisy and not any(n in answer for n in NOISE):
        answer += f" ({noisy[0]})"           # für die Meldung: Umgebung gestört, nicht der Schutz
    return e, answer, tries


def clicks_of(e):
    return [v for k, v in e.log if k == "pointer" and v.get("kind") == "click"]


def part_e2e():
    r = []
    click = {"type": "computer_call", "call_id": "c1", "actions": [{"type": "click", "x": 720, "y": 405}]}
    hot = {"type": "computer_call", "call_id": "c2", "actions": [{"type": "keypress", "keys": ["ctrl", "enter"]}]}
    drag = {"type": "computer_call", "call_id": "c3", "actions": [{"type": "drag", "path": [[720, 405], [900, 600]]}]}
    stroke = {"type": "computer_call", "call_id": "c4", "actions": [{"type": "drag", "path": [[720, 405], [800, 500], [900, 600]]}]}
    done = (None, "Erledigt.", [])
    stale = []                     # Versuche, in denen die exe einen per Karte freigegebenen Klick verwarf

    def executed(e, a):
        """Klick kam an (sonst Umgebung: die exe verwarf ihn, z. B. anderes Fenster vorne -> ZURUF_GUARD_DROPPED)."""
        if len(clicks_of(e)) == 1:
            return True
        if any(card for _, _, card in e.answers):
            stale.append(any(m.startswith("Nicht ausgeführt: ") for m in e.memos()))
        return False

    e, answer, retries = e2e([(click, "", []), done], decide=lambda e, c: False)
    if any(n in answer for n in NOISE):
        r.append(check("Ende zu Ende: exe läuft ungestört", False, answer + disturbed(retries)))
        return r
    if not SPAWNED:
        r.append(check("Ende zu Ende: exe gestartet", False, answer))
        return r
    args = SPAWNED[-1]
    r.append(check("exe bekommt --live-guard (am Ende; danach höchstens --guard-type, Sprachweg neu)",
                   args[-1] == "--live-guard" or list(args[-2:]) == ["--live-guard", "--guard-type"],
                   str(args[-4:])))
    if not e.reqs:
        r.append(check("exe sendet ZURUF_GUARD vor dem Klick", False,
                       "keine GUARD-Zeile – diese Zuruf.exe kann das Protokoll noch nicht (neu bauen)"))
        return r
    req = e.reqs[0]
    r.append(check("ZURUF_GUARD-Anfrage vollständig", req.get("id") == 1 and req.get("kind") == "click"
                   and (req.get("x"), req.get("y")) == SENDEN and req.get("cmd") == "click 720,405"
                   and "local" in req and "window" in req, str(req)))
    r.append(check("Nein: Klick nicht ausgeführt, Aufgabe endet mit „Nicht gesendet – du hast abgelehnt.“",
                   not clicks_of(e) and answer == "Nicht gesendet – du hast abgelehnt.",
                   f"{answer}, {len(clicks_of(e))} Klicks" + disturbed(retries)))
    moves = [v for k, v in e.log if k == "pointer" and v.get("kind") == "move"]
    r.append(check("Cursor gleitet schon während der Prüfung zum Ziel", len(moves) >= 1, str(moves)))
    card = next((c for c in e.cards() if c), {})
    r.append(check("Karte mit frischem Bild (480×270) und Punkt, ohne Hinweis „Stand vor diesem Schritt“",
                   card.get("point") == list(SENDEN) and card.get("thumb") and size_of(card["thumb"]) == (480, 270)
                   and "Bild" not in rows_of(card), str({**card, "thumb": len(card.get("thumb", ""))})))

    e, answer, retries = e2e([(click, "", []), done], decide=lambda e, c: True, ok=executed)
    r.append(check("Ja: Klick ausgeführt (card:true)", len(clicks_of(e)) == 1 and answer == "Erledigt." and len(e.reqs) == 1
                   and e.answers[0] == (True, "vom Nutzer freigegeben", True),
                   f"{answer}, {len(clicks_of(e))} Klicks, {e.reqs}, {e.answers}, {e.memos()}" + disturbed(retries)))

    e, answer, retries = e2e([(hot, "", []), done], focus="Senden", decide=lambda e, c: False)
    req = e.reqs[0] if e.reqs else {}
    r.append(check("Strg+Enter neben Senden-Knopf: Karte, Nein -> nicht gesendet",
                   req.get("kind") == "hotkey" and guard.send_keys(req.get("keys")) and len([c for c in e.cards() if c]) == 1
                   and answer == "Nicht gesendet – du hast abgelehnt.", f"{req}, {answer}" + disturbed(retries)))

    e, answer, retries = e2e([(click, "", []), done], mode="yolo", decide=lambda e, c: False, ok=executed)
    r.append(check("YOLO: keine Karte, Klick ausgeführt, Notiz", not [c for c in e.cards() if c] and len(clicks_of(e)) == 1
                   and answer == "Erledigt." and "YOLO: Klick auf „Senden“ in „WhatsApp“" in e.memos(),
                   f"{answer}, {e.cards()}, {e.memos()}" + disturbed(retries)))

    # Modell kündigt an (request_approval), Hotkey während des Modellschritts (hold), Klick läuft ohne zweite Karte.
    e, answer, retries = e2e([(None, "", [approval_call(**VIDEO)]), (click, "", []), done],
                             decide=lambda e, c: True, ok=executed)
    shown = [c for c in e.cards() if c]
    r.append(check("request_approval -> Hotkey -> Klick ausgeführt (hold während readReply, Permit, card:false)",
                   len(shown) == 1 and shown[0]["source"] == "modell" and len(clicks_of(e)) == 1 and answer == "Erledigt."
                   and e.answers and e.answers[0] == (True, "freigegeben", False),
                   f"{answer}, {len(shown)} Karten, {len(clicks_of(e))} Klicks, {e.answers}" + disturbed(retries)))

    # API-Karte während readReply: hold, Ja -> Eingabe läuft.
    checks = [{"id": "sc1", "code": "irrelevant_domain", "message": "x"}]
    api = {**click, "pending_safety_checks": checks}
    e, answer, retries = e2e([(api, "", []), done], mode="voll", decide=lambda e, c: True if c["source"] == "api" else False,
                             ok=lambda e, a: a == "Erledigt." or "abgelehnt" in a)
    shown = [c for c in e.cards() if c]
    r.append(check("API-Karte mit hold: Ja -> weiter, danach Klick-Karte (kein Permit nach API)",
                   [c["source"] for c in shown] == ["api", "klick"] and answer == "Nicht gesendet – du hast abgelehnt.",
                   f"{answer}, {[c['source'] for c in shown]}" + disturbed(retries)))

    # Ziehen/Strich ab „Senden“: GUARD kind drag mit Start- und Endpunkt.
    for name, call in (("drag", drag), ("stroke", stroke)):
        e, answer, retries = e2e([(call, "", []), done], decide=lambda e, c: False)
        req = e.reqs[0] if e.reqs else {}
        r.append(check(f"{name} ab „Senden“: GUARD kind drag mit x2/y2, Karte, Nein -> nicht ausgeführt",
                       req.get("kind") == "drag" and (req.get("x"), req.get("y")) == SENDEN
                       and (req.get("x2"), req.get("y2")) == (1200, 800) and len([c for c in e.cards() if c]) == 1
                       and answer == "Nicht gesendet – du hast abgelehnt.", f"{req}, {answer}" + disturbed(retries)))

    # Ziehen auf „Senden“ (Endpunkt): Start 540,270 (Bild) = 720,360 physisch, Ende 720,405 = SENDEN.
    to_send = {"type": "computer_call", "call_id": "c6", "actions": [{"type": "drag", "path": [[540, 270], [720, 405]]}]}
    e, answer, retries = e2e([(to_send, "", []), done], decide=lambda e, c: False)
    card = next((c for c in e.cards() if c), {})
    r.append(check("drag auf „Senden“ (Endpunkt): Karte „Ziehen auf „Senden““ am Endpunkt, Nein -> nicht ausgeführt",
                   card.get("rows", [[None]])[0] == ["Aktion", "Ziehen auf „Senden“"] and card.get("point") == list(SENDEN)
                   and answer == "Nicht gesendet – du hast abgelehnt.",
                   f"{card.get('rows')}, {card.get('point')}, {answer}" + disturbed(retries)))

    # Gesprochenes „Nein“ zur Klick-Karte: genau ein exe-Start (in diesem Versuch), kein Folgeauftrag „Nein“.
    def say_no(e, card):
        e.submit("Nein")
        return None
    e, answer, retries = e2e([(click, "", []), done, (None, "FOLGE-AUFGABE", [])], decide=say_no)
    agents = [v for k, v in e.log if k == "agent"]
    r.append(check("gesprochenes „Nein“: genau ein exe-Start, kein Folgeauftrag",
                   e.spawns == 1 and agents == ["Nicht gesendet – du hast abgelehnt."] and len(e.sent) == 1,
                   f"{e.spawns} Starts, {agents}, {len(e.sent)} Modellaufrufe" + disturbed(retries)))
    print(f"     Von der exe verworfene Freigaben in diesen Läufen: {len(stale)}")
    r.append(check("verworfene Freigabe (falls aufgetreten): Notiz „Nicht ausgeführt: …“ aus ZURUF_GUARD_DROPPED",
                   all(stale), f"{stale.count(False)} von {len(stale)} ohne Notiz"))
    guard.SETTINGS.unlink(missing_ok=True)
    return r


def part_inspector():
    import ctypes
    w, h = ctypes.windll.user32.GetSystemMetrics(0), ctypes.windll.user32.GetSystemMetrics(1)
    r = []
    insp = guard.Inspector()
    insp.warm()
    time.sleep(1.5)                                       # wie beim Engine-Start: vorwärmen
    t = time.perf_counter()
    info = insp.at_point(w // 2, h // 2)                 # nur lesen
    dt = (time.perf_counter() - t) * 1000
    shape = isinstance(info, dict) and (set(info) >= {"name", "control", "window", "target"} or "error" in info)
    print(f"     Inspector Bildschirmmitte: {dt:.0f} ms, {{{', '.join(f'{k}: {str(v)[:40]}' for k, v in info.items())}}}")
    r.append(check("Inspector: Lesetest mit Zeitgrenze (<= 1100 ms), Ergebnis immer ein dict", shape and dt <= 1100,
                   f"{dt:.0f} ms, {info}"))
    t = time.perf_counter()
    info = insp.send_near_focus()
    dt = (time.perf_counter() - t) * 1000
    print(f"     Inspector Fokus: {dt:.0f} ms, {info}")
    r.append(check("Inspector: Fokus lesen (<= 1100 ms), dict", isinstance(info, dict) and dt <= 1100, f"{dt:.0f} ms, {info}"))
    out = insp._run(lambda uia, mod: time.sleep(.4) or {}, limit=.05)           # hängende Abfrage
    again = insp.at_point(w // 2, h // 2)
    r.append(check("Inspector: Zeitlimit -> {error} statt None, danach geht es weiter",
                   out == {"error": "Zeitlimit"} and "name" in again, f"{out}, {again}"))
    return r


def main():
    results = part_functions() + part_engine() + part_engine2() + part_inspector() + part_e2e()
    print(f"\n{sum(results)}/{len(results)} bestanden")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
