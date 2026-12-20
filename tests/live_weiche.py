"""Tests für die Weiche (live/weiche.py, ZURUF_WEICHE=1).

  python tests\\live_weiche.py          Regeln und Engine-Einbau, ohne Netz
  python tests\\live_weiche.py --echt   zusätzlich: echte UIA-Aufnahme + echte Decision-Anfrage („Öffne Outlook“),
                                         KEIN Klick (Schlüssel „Zuruf/Google“ nötig, kostet ~0,0003 $)
"""
import asyncio
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["ZURUF_SPRACHE"] = "neu"
os.environ["ZURUF_WEICHE"] = "1"
import live_speech as ls  # noqa: E402  (Testordner für Logs/Einstellungen)

desktop = ls.desktop
import frueh  # noqa: E402
import weiche  # noqa: E402

check = ls.check


def antwort(text, wahl="el_1", conf=.97, klar=1.9, risiko=.01, quelle="taskleiste", name="Outlook (classic) – 1 aktives Fenster",
            rolle="Button", titel="WhatsApp Web", x=900, y=1400):
    el = {"id": wahl, "quelle": quelle, "rolle": rolle, "name": name, "x": x, "y": y}
    return {"text": text, "wahl": wahl, "conf": conf, "klar": klar, "risiko": risiko, "element": el, "titel": titel, "ms": 230}


def regeln():
    r = []
    w = weiche.Weiche.__new__(weiche.Weiche)
    u = w.urteil
    faelle = [
        ("eindeutig, ungefährlich", antwort("Öffne Outlook"), True),
        ("keins", {**antwort("x"), "wahl": "keins"}, False),
        ("schon da", {**antwort("x"), "wahl": "schon_da"}, False),
        ("unsicher (conf 0,62)", antwort("x", conf=.62), False),
        ("mehrdeutig (klar 1,2)", antwort("x", klar=1.2), False),
        ("riskant (Senden 0,99)", antwort("x", risiko=.99), False),
        ("Risiko fehlt", antwort("x", risiko=None), False),
        ("Risiko 0,0 zählt als sicher", antwort("x", risiko=0.0), True),
        ("Textfeld: Tippen plant der Hauptweg", antwort("x", rolle="Edit", quelle="fenster"), False),
        ("Taskleisten-Knopf des Fensters vorne (würde minimieren)",
         antwort("x", titel="Posteingang - Alex - Outlook"), False),
        ("Anruf-Knopf ist erlaubt (kein Senden/Löschen)", antwort("x", quelle="fenster", name="Audioanruf", titel="Teams"), True),
        ("Fehler", {"text": "x", "fehler": 429}, False),
        ("keine Antwort", None, False),
    ]
    bad = [n for n, a, soll in faelle if u(a)[0] != soll]
    r.append(check("Weiche: lokale Schwellen (conf ≥ 0,80, Eindeutigkeit ≥ 1,35, Risiko < 0,35, kein Textfeld, "
                   "kein Minimieren des vorderen Fensters)", not bad, str(bad)))

    import threading
    w._lock = threading.Lock()
    w.antworten = {frueh.falten("Öffne Outlook"): antwort("Öffne Outlook")}
    ok = [w.passende(t) is not None for t in ("Öffne Outlook", "Öffne Outlook und schreib Max eine Mail")]
    nein = [w.passende(t) is not None for t in ("Öffne Outlook, ach nein, Teams", "Öffne Outlook ach nein doch nicht",
                                                 "Öffne Teams")]
    r.append(check("Weiche: Antwort gilt für denselben Text und eine Fortsetzung, nicht nach Korrektur/Rücknahme",
                   all(ok) and not any(nein), f"{ok} {nein}"))
    r.append(check("Weiche: Taskleisten-Name gekürzt („Outlook (classic) – 1 aktives …“ -> outlook)",
                   weiche.kurz_name("Outlook (classic) – 1 aktives Fenster angeheftet") == "outlook"
                   and weiche.kurz_name("Explorer angeheftet") == "explorer"))
    return r


def einbau():
    r = []
    echt_schluessel, weiche.schluessel = weiche.schluessel, lambda: "test"     # kein echter Schlüssel, kein Netz
    e = desktop.Engine("sk-test", lambda k, v: None)
    weiche.schluessel = echt_schluessel
    try:
        r.append(check("Engine: ZURUF_WEICHE=1 legt die Weiche an", e.weiche is not None and e.weiche.bereit))
        w = e.weiche
        w.anstossen = lambda text: None         # keine echte Anfrage
        e.shot = ("", (1280, 720), (0, 0, 2560, 1440))

        def neue(text, a):
            rd = e.neue_rede(time.monotonic())
            rd.teile, e.partial, e.spur = [text], "", []
            e.weiche_rede = e.weiche_hinweis = None
            w.antworten = {frueh.falten(a["text"]): a} if a else {}
            w._frage_laeuft = w._auf_laeuft = False
            w._naechster = None
            return rd

        neue("Öffne Outlook", antwort("Öffne Outlook", x=900, y=1400))
        t = time.monotonic()
        klick = asyncio.run(e.schnellweg(1280, 720))
        ms = (time.monotonic() - t) * 1000
        r.append(check("Schnellweg: eindeutige Antwort -> Klick in Bildpixeln (Bildschirm 900,1400 -> Bild 450,700), "
                       "ohne Warten", klick == "click 450,700" and ms < 100, f"{klick} {ms:.0f} ms"))
        r.append(check("Schnellweg: Übergabe für den Hauptweg nennt den Klick und „nicht noch einmal“",
                       bool(e.weiche_hinweis) and "Outlook (classic)" in e.weiche_hinweis
                       and "nicht noch einmal" in e.weiche_hinweis, str(e.weiche_hinweis)))
        r.append(check("Schnellweg: höchstens einmal je Äußerung", asyncio.run(e.schnellweg(1280, 720)) is None))

        neue("Schreib Sebi", antwort("Schreib Sebi", conf=.48))
        t = time.monotonic()
        klick = asyncio.run(e.schnellweg(1280, 720))
        ms = (time.monotonic() - t) * 1000
        r.append(check("Schnellweg: unsichere Antwort zum reifen Text -> Hauptweg sofort (kein Warten)",
                       klick is None and e.weiche_hinweis is None and ms < 100, f"{klick} {ms:.0f} ms"))

        neue("Öffne Outlook", antwort("Öffne Outlook", x=3000, y=500))
        r.append(check("Schnellweg: Ziel außerhalb des Bild-Monitors -> Hauptweg",
                       asyncio.run(e.schnellweg(1280, 720)) is None))

        neue("Öffne Outlook", None)
        w._frage_laeuft = True                  # Antwort „kommt gleich“, kommt aber nie
        t = time.monotonic()
        klick = asyncio.run(e.schnellweg(1280, 720))
        ms = (time.monotonic() - t) * 1000
        r.append(check(f"Schnellweg: wartet auf eine ausstehende Antwort höchstens {weiche.WARTEN_MAX:.2f} s nach reifem Text",
                       klick is None and weiche.WARTEN_MAX * 1000 - 50 < ms < weiche.WARTEN_MAX * 1000 + 250, f"{ms:.0f} ms"))

        async def rennen():
            e.sprache, e.typ_fragt, e.busy = "neu", True, True
            e.vorlauf = set()
            e.window_choices = lambda layout: ("Test", [], 0, 0)
            e.vorwaermen = lambda: None
            rd = neue("Öffne bitte", antwort("Öffne bitte", wahl="keins"))
            rd.fertig = True
            ev = dict(image="test", width=1280, height=720, layout=[[0, 0, 2560, 1440]])
            cancelled = asyncio.Event()

            async def modell(items):
                await asyncio.sleep(.02)
                rd.teile = ["Öffne bitte die Übersicht"]
                w.antworten[frueh.falten(rd.teile[0])] = antwort(rd.teile[0], name="Übersicht")
                w._wecken()
                try:
                    await asyncio.sleep(.2)
                    return None, "OK", []
                finally:
                    cancelled.set()

            e.call = modell
            result = await e.turn(0, ev, "Öffne bitte")
            r.append(check("Später Treffer trotz frühem keins ohne offene Anfrage gewinnt gegen Hauptweg",
                           result.get("commands") == ["click 450,700"] and cancelled.is_set()
                           and w._on_update is None, str(result)))
            neue("Öffne bitte", antwort("Öffne bitte", wahl="keins"))
            e.rede.fertig = True
            e.call = lambda _: asyncio.sleep(.01, result=(None, "OK", []))
            result = await asyncio.wait_for(e.turn(0, ev, "Öffne bitte"), .4)
            r.append(check("Hauptweg gewinnt ohne Warten auf die Weiche",
                           result["action"] == "done" and w._on_update is None))
            rd = neue("Öffne bitte", antwort("Öffne bitte", wahl="keins"))
            rd.fertig = True
            wait = ({"call_id": "w", "actions": [{"type": "wait"}]}, "", [])
            e.call = lambda _: asyncio.sleep(.01, result=wait)
            await e.turn(0, ev, "Öffne bitte")
            rd.teile = ["Öffne bitte die Übersicht"]
            w.antworten[frueh.falten(rd.teile[0])] = antwort(rd.teile[0], name="Übersicht")
            e.prev = "antwort-mit-wait"
            result = await e.turn(1, dict(ev, results=["info"], details=["gewartet"]), "Öffne bitte")
            r.append(check("Decision kann den ersten Klick auch nach einem Modell-wait übernehmen",
                           result.get("commands") == ["click 450,700"] and not e.prev and not e.pending,
                           str(result)))

        asyncio.run_coroutine_threadsafe(rennen(), e.loop).result(4)
        neue("Öffne Outlook", antwort("Öffne Outlook"))
        w.bereit = False
        r.append(check("Schnellweg: ohne gültigen Schlüssel aus", asyncio.run(e.schnellweg(1280, 720)) is None))
    finally:
        e.close()
    return r


def echt():
    """Echte Aufnahme + Decision für „Öffne Outlook“; klickt nichts."""
    r = []
    import win32gui
    w = weiche.Weiche(lambda *a, **k: None)
    if not w.bereit:
        return [check("echt: Schlüssel Zuruf/Google vorhanden", False)]
    h = win32gui.GetForegroundWindow()
    t = time.monotonic()
    w.neu(h, win32gui.GetWindowText(h))
    while w._auf_laeuft and time.monotonic() - t < 5:
        time.sleep(.01)
    auf_ms = (time.monotonic() - t) * 1000
    r.append(check("echt: UIA-Aufnahme (Vordergrund + Taskleiste)", bool(w.aufnahme and w.aufnahme["elemente"]),
                   f"{auf_ms:.0f} ms, {len(w.aufnahme['elemente']) if w.aufnahme else 0} Elemente"))
    t = time.monotonic()
    w.anstossen("Öffne Outlook")
    while w.passende("Öffne Outlook") is None and time.monotonic() - t < 5:
        time.sleep(.01)
    a = w.passende("Öffne Outlook")
    name = (a or {}).get("element", {}) or {}
    r.append(check("echt: Decision antwortet mit einem Ziel", bool(a and a.get("wahl")),
                   f"{(time.monotonic() - t) * 1000:.0f} ms, wahl={a and a.get('wahl')} {name.get('name', '')[:40]!r} "
                   f"urteil={w.urteil(a)}"))
    return r


if __name__ == "__main__":
    ergebnisse = regeln() + einbau() + (echt() if "--echt" in sys.argv else [])
    print(f"\n{sum(ergebnisse)}/{len(ergebnisse)} bestanden")
    sys.exit(0 if all(ergebnisse) else 1)
