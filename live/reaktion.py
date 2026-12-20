"""Vorlauf R. Nur Hinweise aus Teiltext; kein Tastendruck, kein Fokuswechsel."""
import re

from vorlauf import falten


# Ein Teiltext darf eine Berechnung auslösen. Er ist nie eine Eingabefreigabe.
DIKTAT = re.compile(r'(?i)[„“”"«»:]|\b(?:beispiel|schreib\w*|tipp\w*|dikt\w*|sag[e]?|zitier\w*)\b')
VORSICHT = re.compile(DIKTAT.pattern + r'|\b(?:nicht|nein|nee|stopp?|halt|warte|abbrechen|'
                      r'nachricht|sende\w*|schick\w*|lösch\w*)\b')
WIDERRUF = re.compile(r"(?i)\b(?:doch nicht|lieber nicht|lass es|lass das|abbrechen|stopp?)\W*$")
FUELLWORTE = frozenset("hi hallo hey also ich du mir mal bitte jetzt kurz gerne vielleicht eben doch noch "
                       "kannst könntest würde möchte hätte dass der die das den dem ein eine einen und "
                       "für auf aus von mit zum zur".split())


def planbar(text, ort, pause=False):
    """Nur Rechenstart. Ohne erkannten Ort braucht das Modell etwas Inhalt, aber kein Signalwort."""
    if VORSICHT.search(text):
        return False
    if ort and ort.app and ort.sicher >= .65:
        return True
    woerter = {w for w in re.findall(r"\w+", text.lower()) if len(w) >= 3} - FUELLWORTE
    return len(woerter) >= 3 or (len(woerter) >= 2 and (pause or text.endswith((".", "!", "?"))))


def navigation(text, ort):
    """Nur eine vollständige, eindeutige App-Navigation darf die zweite Pause überspringen.
    Kein unscharfer Treffer, kein Fensterinhalt, kein zweiter Auftrag und kein Diktat."""
    if not ort or not ort.app or ort.grund != "ziel" or ort.sicher < .8:
        return False
    ziel = falten(ort.app)
    if not ziel or falten(ort.wort) != ziel:
        return False
    ziel = re.escape(ziel)
    ortsangabe = r"(?:auf dem (?:linken|rechten|mittleren) (?:bildschirm|monitor) )?"
    objekt = ortsangabe + r"(?:(?:mal|bitte|den|die|das|kurz) )*" + ziel
    return bool(re.fullmatch(
        r"(?:bitte )?(?:(?:oeffne|starte|wechsle zu|wechsel zu|gehe? zu|zeige?(?: mir)?) "
        + objekt + r"|mache? " + objekt + r" auf|kannst du " + objekt + r" (?:oeffnen|starten))(?: bitte)?",
        falten(text.rstrip(".!"))))


def zielsuche(text, ort):
    """Einzelne, abgeschlossene Suchbitte. Kein Diktat, keine Kette, kein freier Texteinsatz."""
    if not (ort and ort.app and ort.sicher >= .8 and ort.grund == "ziel"
            and text.endswith((".", "!")) and len(text) <= 160 and planbar(text, ort)):
        return False
    if re.search(r"(?i)[.!?;…]|\b(?:und|oder|aber|dann|danach|wenn|falls|bevor|statt|ohne)\b", text[:-1]):
        return False
    return bool(re.fullmatch(
        r"(?i)(?:(?:bitte )?(?:suche?|finde) .+|(?:ich möchte|ich will|kannst du|könntest du) .+ "
        r"(?:suchst|findest|suchen|finden))[.!]", text))


def fensterpunkt(ort, gui, target_pid):
    """Nur auf eine tatsächlich sichtbare Stelle des erkannten Fensters zeigen, nie durch ein anderes."""
    if not (ort and ort.art == "fenster" and ort.sichtbar and ort.hwnd and ort.pid and ort.sicher >= .8):
        return None
    return sichtpunkt(ort.hwnd, ort.pid, gui, target_pid)


def sichtpunkt(h, pid, gui, target_pid):
    try:
        if not h or not pid or not gui.IsWindowVisible(h) or gui.IsIconic(h) or target_pid(h) != pid:
            return None
        l, t, r, b = gui.GetWindowRect(h)
        for x, y in ((l + (r - l) // 3, t + 23), ((l + r) // 2, (t + b) // 2), (r - 28, (t + b) // 2)):
            hit = gui.WindowFromPoint((x, y))
            if hit == h or (hit and gui.IsChild(h, hit)):
                return x, y
    except Exception:  # Fenster kann zwischen zwei Abfragen verschwinden.
        return None
    return None
