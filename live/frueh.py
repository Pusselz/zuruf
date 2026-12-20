"""Früh vorläufig starten, spät festlegen (ZURUF_SPRACHE=neu; „alt“ = bisheriges Verhalten).

Reine Regeln, ohne Fenster, Netz und Uhr. Der Code entscheidet nur WANN gestartet wird und WAS gesperrt ist,
solange der Nutzer spricht. Was zu tun ist, entscheidet das Modell. Keine App-Liste, keine Startwörter.
"""
import os
import re

# Schwellen (Sekunden). Messbar: jede Sperre und jede Freigabe steht mit Grund im Engine-Log.
RUHE_TIPPEN = 1.5       # so lange Ruhe nach dem letzten Laut, dann darf getippt werden („Nutzer ist fertig“)
RUHE_OFFEN = 3.0        # … endet der Text mitten im Satz (kein Satzzeichen, „und“, „ähm“): so lange (Denkpause)
RUHE_SENDEN = 3.0       # so lange Ruhe, dann dürfen Senden, Löschen und kartenpflichtige Aktionen laufen
                        # (mitten im Satz um RUHE_OFFEN - RUHE_TIPPEN länger)
STUMM = 2.0             # Laut ohne neuen Text gilt nach dieser Zeit nicht mehr als Sprechen (Musik, Spiel).
                        # Das ist die Grenze gegen Dauergeräusch: Die Sperre zählt nur, solange Text kommt.
ERSTTEXT = 2.5          # so lange nach Lautbeginn darf der erste Teiltext noch fehlen
LUECKE = 5.0            # Spracherkennung abgebrochen (ein Stück fehlt, es kann „nicht senden“ gewesen sein): so lange
                        # danach gilt weiter „Nutzer spricht“. Feste Zeit zum Wiederholen, keine Dauersperre.
HOER_AB = 0.15          # Insel zeigt „Ich höre …“, wenn der Laut so lange anhält (ein Klacken zeigt nichts) …
HOER_MAX = 2.5          # … und höchstens so lange ohne Text (Geräusch ohne Sprache)
HALT_MAX = 60.0         # längstes Warten eines Schritts ohne Modellaufruf; danach prüft das Modell neu
START_RUHE = 0.8        # Enter im Start-/Suchfeld während der Sprache: frei nach so viel Ruhe ohne neuen Text,
START_WARTEN = 2.0      # sobald der Nutzer erkennbar weiterredet, spätestens nach dieser Wartezeit
EINZELTASTEN = 2        # so viele einzelne Zeichentasten je Auftrag laufen während der Sprache (Kürzel wie Leertaste)
WECK_ABSTAND = 4.0      # ein wartender Auftrag ruft das Modell frühestens so lange nach dem letzten Aufruf wieder
WECK_MAX = 6            # … und höchstens so oft je Äußerung (danach erst bei „Nutzer ist fertig“ oder Korrektur)
WECK_FRUEH = 2          # solange noch nichts ausgeführt ist (Ziel noch unklar), wecken auch MEHRWORTE neue Wörter im
WECK_FRUEH_ABSTAND = 1.0    # Teiltext: höchstens so oft und mit diesem Abstand (zählt zu WECK_MAX)
WARTEN_KURZ = 3.5       # steht die Freigabe kurz bevor, wartet die Prüffrage so lange statt die Runde zu verwerfen
KURZ_ZEICHEN = 48       # „kurze Eingabe“ (Programmname, Suchbegriff): höchstens so lang …
KURZ_WORTE = 5          # … und so viele Wörter
ERSTWORTE = 1           # so viele Wörter mit Inhalt im Teiltext, dann startet der Auftrag schon vor dem ersten fertigen Stück
MEHRWORTE = 2           # so viele neue Wörter mit Inhalt im Teiltext wecken einen Auftrag, der noch nichts getan hat
# Reife vor dem ERSTEN Modellaufruf: Der Auftrag startet beim ersten Wort („Öffne“), der Aufruf dauert aber ~1 s
# und sieht nur den Text von seinem Beginn. Mit einem Wort wartet das Modell nur (gemessen 4 von 4) – der Aufruf
# wäre vertan. Darum wartet der erste Aufruf höchstens REIFE_MAX auf einen reifen Teiltext (reif()).
# ZURUF_REIFE=0 schaltet das ab (Messung).
try:
    REIFE_MAX = max(0.0, min(3.0, float(os.environ.get("ZURUF_REIFE", "1.5").replace(",", "."))))
except ValueError:
    REIFE_MAX = 1.5

# Zusatz zu den Anweisungen des Modells (nur „neu“).
STUECKWEISE = """
- Sprache kommt an, während der Nutzer noch redet. „Nutzer (spricht noch)“ heißt: Der Text ist unvollständig
  und kann mitten im Satz enden. Fang trotzdem sofort mit sinnvollen, umkehrbaren Schritten an: Ziel finden,
  Programm oder Fenster öffnen, hinnavigieren, scrollen, Feld anklicken. Antworte auf ein Bruchstück nie mit
  Text und frag nicht nach – arbeite, oder warte (wait), wenn noch nichts Sinnvolles zu tun ist.
- „Nutzer (spricht weiter – ganzer Text bis jetzt)“ ist derselbe Auftrag, genauer und länger; er ersetzt den
  bisherigen Text. Korrigiert sich der Nutzer („ach nein, …“), lass das Bisherige liegen und nimm das neue Ziel.
- Endgültiges erst nach „Nutzer ist fertig“: diktierten Text tippen, senden, löschen, speichern, bestätigen.
  Zuruf hält solche Eingaben vorher zurück („zurückgehalten“). Dann nicht wiederholen, sondern anderes
  Umkehrbares tun oder warten. Nach „Nutzer ist fertig“ steht dort der ganze Auftrag: Führe ihn mit dem
  dann aktuellen Bild zu Ende. Tippe nichts doppelt („Schon getippt“ beachten).
- Beim ersten Schritt liegt das aktuelle Bild schon bei: Fordere nicht erst ein screenshot an, sondern handle."""

ADMIN = ("Achtung: Das Vordergrundfenster läuft mit Admin-Rechten. Zuruf sendet dorthin keine Eingaben "
         "(Tasten und Klicks in dieses Fenster werden verworfen). Gib nicht auf: Hole zuerst ein normales "
         "Fenster nach vorne – activate_window, wenn angeboten, sonst ein Klick auf ein anderes sichtbares "
         "Fenster, auf sein Symbol in der Taskleiste oder auf den Start-Knopf. Danach geht alles wie gewohnt.")


def erstbild(raw=None):
    """Wie das erste Bild eines Auftrags zum Modell geht. „aufruf“ (Standard): als Antwort auf einen von Zuruf
    eingefügten screenshot-Aufruf des computer-Werkzeugs (computer_call + computer_call_output) – so erwartet das
    Modell den Bildschirm und handelt sofort. „nachricht“ (ZURUF_ERSTBILD=nachricht): Stand davor, Bild als
    input_image in der Nutzernachricht; das Modell fordert dann fast immer erst ein screenshot an (eine Runde mehr)."""
    raw = os.environ.get("ZURUF_ERSTBILD", "") if raw is None else raw
    return "nachricht" if str(raw).strip().lower() in ("nachricht", "alt", "old", "0", "aus", "input_image") else "aufruf"


def modus(raw=None):
    """„neu“ (Standard) oder „alt“ (ZURUF_SPRACHE=alt: Verhalten vor diesem Umbau)."""
    raw = os.environ.get("ZURUF_SPRACHE", "") if raw is None else raw
    return "alt" if str(raw).strip().lower() in ("alt", "old", "0", "aus") else "neu"


def _worte(text):
    return re.findall(r"[^\W_]+", str(text or "").lower())


# Wörter ohne Inhalt: Ein Stück nur aus ihnen startet noch nichts (es wartet auf das nächste Stück).
# Das ist eine Ausnahme vom Start, keine Bedingung für ihn: Jedes andere Stück startet sofort.
FUELL = frozenset(
    "hi hallo hey na ja jo ok okay gut so also äh ähm hm hmm mhm nun tja genau bitte danke mal kurz eben jetzt "
    "ich du mir mich dir wir es kannst könntest kann könnte würdest würde möchte will hätte wäre gern gerne "
    "vielleicht eventuell dass ob und oder dann noch einmal einfach schnell zuruf sag hör zu pass auf moment".split())


def nur_fuellwoerter(text):
    w = _worte(text)
    return all(x in FUELL for x in w)          # auch leer


# Reine Zustimmung ohne neuen Inhalt („Ja.“, „Okay, mach“, „Ja, passt so“, „Ja, schick“): ändert an einer offenen
# Freigabe nichts. „Moment“ und „Warte mal“ sind keine Zustimmung (der Nutzer bremst).
ZUSTIMMUNG = (FUELL - {"moment"}) | frozenset(
    "passt mach machs los klar richtig stimmt jawohl jep yes super prima perfekt alles in ordnung das ist "
    "schick schicke schicken abschicken senden sende absenden weiter weitermachen ausführen fortfahren".split())


def nur_zustimmung(text):
    """Nur Zustimmung oder Füllwörter (auch leer)? „Ja, aber an Lisa“ und „passt nicht“ sind es nicht."""
    return all(x in ZUSTIMMUNG for x in _worte(text))


def inhalt(text):
    """Zahl der Wörter mit Inhalt (alles außer Füllwörtern)."""
    return sum(1 for x in _worte(text) if x not in FUELL)


# Funktionswörter (Artikel, Präpositionen, Zeiger): tragen allein kein Ziel („Schreib in den …“). Nur für reif().
FUNKTION = frozenset(
    "der die das den dem des ein eine einen einem einer eines in im ins an am ans auf aufs aus bei beim mit nach von "
    "vom zu zum zur für über unter vor hinter durch um bis ohne gegen zwischen dort da hier dies diese diesen "
    "diesem dieser dieses mein meine meinen meinem dein deine deinen unser unsere ist sind war soll sollst".split())


def reif(text):
    """Reicht der Teiltext für einen ersten Modellaufruf, der etwas tun kann? Zwei tragende Wörter („Öffne
    Paint“) oder ein tragendes Wort in einem Satz ab vier Wörtern („kannst du mal Outlook“). Tragend = weder
    Füll- noch Funktionswort. Keine Wortliste für Programme oder Befehle; was zu tun ist, entscheidet das Modell."""
    w = _worte(text)
    g = sum(1 for x in w if x not in FUELL and x not in FUNKTION)
    return g >= 2 or (g >= 1 and len(w) >= 4)


def ziel_ergaenzt(alt, neu):
    """Ein einziges neues tragendes Wort kann schon das fehlende Ziel sein. Keine App-Liste."""
    vorher, jetzt = _worte(alt), _worte(neu)
    if not vorher or jetzt[:len(vorher)] != vorher or not reif(neu) or zurueck(neu):
        return False
    return any(w not in FUELL and w not in FUNKTION and w not in vorher for w in jetzt[len(vorher):])


# Typische Fehlerkennungen der Spracherkennung bei Geräusch ohne Sprache. Nur eine Ausnahme vom Start.
_PHANTOM = re.compile(r"(?i)^\W*(?:vielen dank(?: für(?:s| das) zu(?:schauen|hören))?|danke(?: schön)?(?: fürs zu(?:schauen|hören))?|"
                      # „Untertitel …“ nur in den bekannten Abspann-Formen („Untertitel einschalten“ ist ein Auftrag)
                      r"untertitel(?:ung)?(?:\W+(?:im auftrag\b|(?:aufgrund\s+)?der amara|von stephanie|des zdf\b|"
                      r"(?:zdf|ard|br|funk)\b).*)?|"
                      r"tschüss|bis zum nächsten mal|amara\.org.*)\W*$")


def phantom(text):
    return bool(_PHANTOM.match(str(text or "")))


def startbar(text):
    """Reicht der Teiltext für einen vorläufigen Start? Mindestens ERSTWORTE Wörter mit Inhalt, keine Rücknahme,
    keine bekannte Fehlerkennung. Was zu tun ist, entscheidet das Modell; solange der Nutzer spricht, lässt die
    Sperre nur Umkehrbares durch."""
    return inhalt(text) >= ERSTWORTE and not zurueck(text) and not phantom(text)


_OFFEN = re.compile(r"(?i)(?:\b(?:und|oder|aber|weil|dann|also|dass|äh+m?|hm+)\W*|[^.!?…\"'»“”)\s]\s*|,\s*)$")


def satz_offen(text):
    """Endet der Text mitten im Satz (kein Satzzeichen am Ende, oder ein Bindewort/„ähm“)? Dann ist eine Pause
    eher eine Denkpause: Tippen wartet RUHE_OFFEN statt RUHE_TIPPEN."""
    text = str(text or "").strip()
    return bool(text) and bool(_OFFEN.search(text))


_VOR = r"(?:(?:ach|och|oh|äh+m?|hm+|ne+|nein|nee|nö|halt|okay|ok|also|moment|warte|bitte)[\s,.!…-]+)*"
_KERN = (r"(?:stopp?|halt|abbrechen|abbruch|(?:(?:sofort|jetzt) )?aufhören|hör(?:e)?(?: (?:sofort|mal|jetzt|bitte))* auf|"
         r"doch nicht|lieber nicht|bitte nicht|lass (?:es|das)(?: (?:sein|bleiben))?|vergiss (?:es|das)|nein|nee|nö|"
         r"(?:(?:das|es) )?nicht (?:ab)?(?:senden|schicken|löschen|machen)|mach (?:das|es) (?:bitte )?nicht)")
_NACH = r"(?:[\s,.!…-]+(?:" + _KERN + r"|bitte|danke|sofort|jetzt|zuruf))*"
_REIN = re.compile(r"(?i)^\W*" + _VOR + _KERN + _NACH + r"\W*$")
# Rücknahme am Textende: nur nach einem Satzzeichen oder einem Wendewort („…, bitte doch nicht“, „… ach nee, lass
# es“). „Sag ihm, ich komme doch nicht“ ist keine (kein Satzzeichen direkt davor).
_AM_ENDE = re.compile(r"(?i)(?:[,.!…;–-]\s*(?:(?:ach|och|oh|nee|nein|ne|äh+m?|bitte|also)[\s,]+)*|"
                      r"\s(?:(?:ach|och|oh|nee|nein|ne|äh+m?)[\s,]+)+(?:bitte\s+)?)"
                      r"(?:doch nicht|lieber nicht|lass (?:es|das)(?: sein)?|vergiss (?:es|das))\W*$")
_DIKTAT = re.compile(r'[„“”"«»:]')


def nur_zurueck(text):
    """Besteht der Text NUR aus einer Rücknahme („stopp“, „nein, doch nicht“, „hör sofort auf“, „nicht senden“)?"""
    return bool(_REIN.match(str(text or "").strip()))


def zurueck(text):
    """Nimmt der Nutzer alles zurück? Reines „nein/stopp/doch nicht“ oder ein Text, der so endet
    („Öffne Outlook … ach nein, doch nicht“). Nicht bei Zitat oder Diktat („Schreib: bitte doch nicht“).
    Ein Ende auf „doch nicht“ zählt nur, wenn der Nutzer danach wirklich aufhört: Ein früh geschnittenes Stück
    kann mitten im Satz so enden („… ich will doch nicht, | dass du etwas schickst“) – das prüft die Engine."""
    text = str(text or "").strip()
    if not text:
        return False
    if _REIN.match(text):
        return True
    return bool(_AM_ENDE.search(" " + text)) and not _DIKTAT.search(text)


_KORREKTUR = re.compile(r"(?i)^\W*(?:(?:ach|och|oh|äh+m?|hm+|also|moment|warte)[\s,.!…-]+)*"
                        r"(?:nein|nee|nö|stopp?|falsch|quatsch|doch nicht|doch lieber)\b")


def korrektur(text):
    """Beginnt das Stück mit einer eindeutigen Korrektur („ach nein, Teams“)? Dann wird der laufende Stapel
    unterbrochen. „sondern“, „halt“, „ich meine“, „nicht so“ zählen nicht: Früh geschnittene Stücke beginnen
    oft mitten im Satz damit."""
    return bool(_KORREKTUR.match(str(text or "")))


_KORR_INNEN = re.compile(r"(?i)[.!?…;,]\s*(?P<vor>(?:(?:ach|och|oh|äh+m?|hm+|also|moment|warte)[\s,.!…-]+)*)"
                         r"(?P<kern>nein|nee|nö|stopp?|falsch|quatsch|doch nicht|doch lieber)\b(?P<nach>\s*(?:[.!?…;,]|$))?")
_WENDE_VOR = re.compile(r"(?i)\b(?:ach|och|oh|äh+m?)\b")
# Verben, nach denen Wortlaut folgt, den der Nutzer schreiben oder sagen lässt („Antworte Max, nein, ich komme
# nicht“). Allgemeine Verben, keine Programme. Nur Verbformen mit fester Endung: klein geschrieben überall, groß
# nur am Satzanfang – „Schreibtisch“, „Tipps“, „Öffne Sage“, „Fragebogen“ sind keine.
_SV = r"(?:(?:schreib|sag|tipp|schick|diktier|notier|frag|erzähl|formulier)(?:e|st|t|en|et)?|antworte(?:st|t|n)?|" \
      r"erwider(?:e|st|t|n)?|sende[tn]?)(?![\w-])"
_SPRECHVERB = re.compile(r"(?<![\w-])" + _SV + r"|(?:^|[.!?…;,])\W*(?i:" + _SV + r")")
# Nach einem Sprechverb ist „nein, …“ nur dann eine Korrektur, wenn eine kurze Parallelform folgt (ein Wort, Artikel
# + Substantiv oder dieselbe Präposition wie davor: „an Max, nein, an Lisa“). Diese Anfänge sind immer Wortlaut:
_WORTLAUT = frozenset("danke ich du er sie es wir ihr man das dies nicht nie kein keine wie was so leider bitte "
                      "schade gern gerne klar".split())
_PRAEP = frozenset("an auf in im ins für mit von vom zu zum zur nach bei beim aus über unter bis".split())
_ARTIKEL = frozenset("der die den dem ein eine einen einem einer".split())
_LIEBER = frozenset("doch lieber eher besser sondern".split())


def _parallel(davor, danach):
    """Folgt auf die Wende eine kurze Parallelform zum Text davor (statt eines Satzes oder „danke“)?"""
    w = re.findall(r"[^\W_]+", re.split(r"[.!?…;,]", danach.lstrip(" \t.!?…;,-"), maxsplit=1)[0])
    while w and w[0].lower() in _LIEBER:
        w = w[1:]
    if not w or w[0].lower() in _WORTLAUT:
        return False
    if len(w) == 1:
        return True
    if w[0].lower() in _PRAEP:
        return len(w) <= 3 and w[0].lower() in _worte(davor)
    return len(w) == 2 and w[0].lower() in _ARTIKEL and w[1][:1].isupper()


def _korr_innen(s):
    """Korrekturen mitten im Stück, nach einem Satzzeichen. Ohne Sprechverb davor: immer die Wendeform („…, ach
    nein, Teams“), ohne Wendewort „stopp/falsch/quatsch“ nur allein stehend („…, stopp, Paint“ – nicht „…, stopp
    die Musik“). Mit Sprechverb davor (auch in Wendeform) nur eine kurze Parallelform („Schick die Mail an Max,
    nein, an Lisa“); „Sag Max, nein danke“ und „Antworte Max, oh nein, das tut mir leid“ sind Wortlaut."""
    n = 0
    for m in _KORR_INNEN.finditer(s):
        if _SPRECHVERB.search(s[:m.start()]):
            if not _parallel(s[:m.start()], s[m.end("kern"):]):
                continue
        elif not _WENDE_VOR.search(m.group("vor")):
            if m.group("nach") is None and re.match(r"(?i)stop|falsch|quatsch", m.group("kern")):
                continue
        n += 1
    return n


def korrekturen(stuecke):
    """Zahl der Korrekturen in den Stücken einer Äußerung (fertige Stücke und der laufende Teiltext): am Anfang
    eines Stücks (wie korrektur) oder nach einem Satzzeichen mitten im Stück („Öffne Outlook. Ach nein, Teams“,
    siehe _korr_innen). Mitten im Stück nicht bei Zitat oder Diktat („Schreib Max: Hallo. Nein, ich komme nicht“,
    „Antworte Max, nein, ich komme nicht“) und nie ohne Satzzeichen davor („sag ihm nein danke“). Die Engine
    vergleicht die Zahl mit dem Stand davor: Nur eine neue Korrektur unterbricht – ein Auftrag, der mit „Stopp die
    Musik“ beginnt, unterbricht sich nicht selbst."""
    stuecke = [str(s or "") for s in stuecke]
    innen = not _DIKTAT.search(" ".join(stuecke))
    return sum(bool(_KORREKTUR.match(s)) + (_korr_innen(s) if innen else 0) for s in stuecke)


def falten(text):
    """Klein, ohne Umlaut-/Akzent-Unterschiede und Satzzeichen (nur für den Wortvergleich)."""
    t = str(text or "").lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        t = t.replace(a, b)
    return " ".join(re.findall(r"[a-z0-9]+", t))


def kurz_gesprochen(text, gesprochen):
    """Kurze Eingabe, die nur aus schon gesprochenen Wörtern besteht (Programmname, Suchbegriff)?
    Zusammen- und Getrenntschreibung zählt nicht („power point“ / „PowerPoint“). Nie ein Zeilenumbruch."""
    raw = str(text or "")
    t = falten(raw)
    if not t or len(raw) > KURZ_ZEICHEN or len(t.split()) > KURZ_WORTE or re.search(r"[\r\n]", raw):
        return False
    said = falten(gesprochen)
    if not said:
        return False
    eng = said.replace(" ", "")
    words = set(said.split())
    return t.replace(" ", "") in eng and all(w in words or w in eng for w in t.split())


# Tasten, die etwas entfernen (mit beliebigen Zusatztasten).
_LOESCH = {"delete", "backspace"}
_ZEICHEN = {"space", "plus", "minus", "comma", "period"}


def tasten_art(keys):
    """Art einer Taste für die Sperre: „senden“ (jede Kombination mit Enter außer Umschalt+Enter; Alt+S;
    Speichern Strg+S, Strg+Umschalt+S), „loeschen“ (Entf, Rücktaste, Strg+X), „tippen“ (Einfügen: Strg/Win+V mit
    beliebigen Zusatztasten, Umschalt+Einfg; Umschalt+Enter), „taste“ (ein einzelnes Zeichen, auch mit
    Umschalt: so ließe sich Text Buchstabe für Buchstabe tippen) oder None (Navigation: Pfeile, Tab, Esc, Win,
    Alt+Tab, Strg+Buchstabe …)."""
    k = {"enter" if x == "return" else x for x in str(keys or "").lower().split("+") if x}
    if "enter" in k:
        return "tippen" if k == {"shift", "enter"} else "senden"
    if k & _LOESCH or k == {"ctrl", "x"}:
        return "loeschen"
    if ("v" in k and k & {"ctrl", "win"}) or k == {"shift", "insert"}:
        return "tippen"
    if k in ({"alt", "s"}, {"ctrl", "s"}, {"ctrl", "shift", "s"}):
        return "senden"
    rest = k - {"shift"}
    if len(rest) == 1 and (len(next(iter(rest))) == 1 or rest <= _ZEICHEN):
        return "taste"
    return None


def einzeltaste(line):
    op, _, arg = str(line).partition(" ")
    return op in ("press", "hotkey") and tasten_art(arg) == "taste"


def _echt(line):
    return line.split(" ", 1)[0] not in ("sleep", "settle", "wait", "move", "monitor")


def startfolge(davor):
    """Abfolge „Win (oder Win+S/Q/R) → [kurze Eingabe]“ direkt vor diesem Befehl? davor: bisher ausgeführte
    Befehlszeilen des Auftrags (neueste zuletzt). Gibt "start" (direkt nach der Win-Taste), "eingabe" (nach
    Win und einer Eingabe) oder None. Das ist der universelle Startweg von Windows, keine App-Liste."""
    rest = [l for l in davor if _echt(l)]
    typed = False
    while rest and rest[-1].startswith("type "):
        typed = True
        rest.pop()
    if not rest:
        return None
    last = rest[-1]
    op, _, arg = last.partition(" ")
    keys = set(arg.lower().split("+"))
    if (op == "press" and arg.lower() == "win") or (op == "hotkey" and "win" in keys and keys <= {"win", "s", "q", "r"}):
        return "eingabe" if typed else "start"
    return None


def start_enter(kind, keys, davor, suchfeld):
    """Reines Enter im Such-/Adress-/Startfeld oder direkt nach „Win → kurze Eingabe“: Es startet oder sucht nur."""
    return (kind in ("press", "hotkey") and str(keys or "").lower() in ("enter", "return")
            and bool(suchfeld or startfolge(davor) == "eingabe"))


_WENDE = re.compile(r"(?i)\b(?:nein|nee|nö|stopp?|halt|falsch|quatsch|doch nicht|lieber nicht|doch lieber|"
                    r"lass (?:es|das)|vergiss|nicht)\b")


def _danach(gesprochen, getippt):
    """Was der Nutzer nach dem (letzten Vorkommen des) getippten Begriff(s) gesagt hat; None: Begriff nicht gesagt."""
    ziel = falten(getippt).replace(" ", "")
    w = _worte(gesprochen)
    if not ziel or not w:
        return None
    f = [falten(x) for x in w]
    for j in range(len(w), 0, -1):                       # letztes Vorkommen des Begriffs
        for i in range(max(0, j - KURZ_WORTE), j):
            if "".join(f[i:j]) == ziel:
                return " ".join(w[j:])
    return None


def redet_weiter(gesprochen, getippt):
    """Hat der Nutzer nach dem getippten Begriff erkennbar weitergeredet (mindestens 2 Wörter mit Inhalt, keine
    Rücknahme oder Korrektur)? Dann nimmt er den Begriff nicht mehr zurück: Enter im Startmenü darf laufen."""
    rest = _danach(gesprochen, getippt)
    return rest is not None and inhalt(rest) >= 2 and not _WENDE.search(rest)


def korrigiert_danach(gesprochen, getippt):
    """Folgt direkt auf den getippten Begriff eine Korrektur („Öffne Outlook ach nein …“, auch ohne Satzzeichen im
    Teiltext)? Dann gilt der Begriff nicht mehr: Enter im Startmenü bleibt aus. Ein „nicht“ später im Satz („Öffne
    Outlook und schreib Max, dass ich nicht komme“) ist keine Korrektur des Begriffs."""
    rest = _danach(gesprochen, getippt)
    return bool(rest) and korrektur(rest)


def text_getippt(zeilen):
    """Wurde in diesen Befehlszeilen schon Text getippt, der keine Start-Eingabe war (Win → Begriff)? Danach kann
    ein Klick „Senden“ sein; davor ist er Navigation."""
    return any(l.startswith("type ") and startfolge(zeilen[:i]) is None for i, l in enumerate(zeilen))


def sperr_art(kind, cmd, keys, stufe, gesprochen, davor, suchfeld, karte):
    """Muss dieser Befehl warten, bis der Nutzer fertig ist? -> (Art, Grund) oder None.
    kind/cmd/keys: Anfrage der exe; stufe: 0 Nutzer spricht, 1 Tippen frei, 2 alles frei;
    gesprochen: bisher gesagter Text; davor: ausgeführte Zeilen des Auftrags; suchfeld: Fokus liegt in einem
    Such-/Adress-/Startfeld (UIA, nur gelesen); karte: guard.py stuft das Ziel als unumkehrbar/kartenpflichtig ein.
    Gilt in allen Schutzstufen, auch YOLO."""
    if stufe >= 2:
        return None
    if karte:                                  # zuerst: auch eine einzelne Taste kann „Senden“ auslösen (Leertaste
        return "karte", "unumkehrbare Aktion erst nach dem Ende der Sprache und kurzer Ruhe"    # auf dem Knopf)
    folge = startfolge(davor)
    if kind == "type":
        text = str(cmd or "")[5:]
        # Erlaubt: Programmname ins Startmenü, Suchbegriff ins Suchfeld (kurz, nur schon gesprochene Wörter).
        if stufe < 1 and not (kurz_gesprochen(text, gesprochen) and (suchfeld or folge)):
            return "tippen", "Tippen erst, wenn der Nutzer fertig gesprochen hat"
    if kind in ("press", "hotkey"):
        art = tasten_art(keys)
        if art == "tippen":
            return None if stufe >= 1 else ("tippen", "Einfügen erst, wenn der Nutzer fertig gesprochen hat")
        if art == "taste":
            # Einzelne Kürzel (Leertaste, „f“) laufen; eine Folge wäre getippter Text.
            if stufe >= 1 or sum(1 for l in davor if einzeltaste(l)) < EINZELTASTEN:
                return None
            return "tippen", "Text über einzelne Tasten erst, wenn der Nutzer fertig gesprochen hat"
        if start_enter(kind, keys, davor, suchfeld) or (art == "loeschen" and (suchfeld or folge)):
            art = None                         # Enter im Startmenü/Suchfeld startet oder sucht nur
        if art == "senden":
            return "senden", "Enter/Senden erst nach dem Ende der Sprache und kurzer Ruhe"
        if art == "loeschen":
            return "loeschen", "Löschen erst nach dem Ende der Sprache und kurzer Ruhe"
    return None


class Rede:
    """Eine Äußerung des Nutzers (vom ersten Laut bis zur Ruhe danach) und was davon beim Modell ist."""

    def __init__(self, t0):
        self.t0 = t0                # monotonic des ersten Lauts (voice.start)
        self.laut_ab = t0           # letzter Lautbeginn
        self.beleg = 0.0            # letzter neuer Text (Teiltext oder fertiges Stück)
        self.bekannt = ""           # zuletzt gehörter Text (gefaltet): Nur Wörter darüber hinaus sind „neuer Text“
        self.stimme = t0            # letzter Zeitpunkt, an dem der Nutzer sicher sprach
        self.teile = []             # fertige Stücke, die zum Auftrag gehören
        self.auftrag = None         # Text, mit dem der Auftrag startete (Teiltext oder erstes Stück); None: noch keiner
        self.gesendet = ""          # Text der Äußerung, den das Modell zuletzt bekommen hat
        self.fertig = False         # Ruhe >= RUHE_TIPPEN: „Nutzer ist fertig“
        self.gemeldet = False       # … und das Modell weiß es
        self.verworfen = False      # Stopp: Reste dieser Äußerung zählen nicht mehr
        self.geweckt = 0            # so oft hat neuer Text einen wartenden Auftrag geweckt (WECK_MAX)
        self.aufrufe = 0            # Modellaufrufe in dieser Äußerung (Log)
        self.gehalten = 0           # zurückgehaltene Befehle in diesem Auftrag
        self.weiter = 0             # so oft wurde „fertig“ in einen neuen Modellschritt verwandelt (WECK_MAX)
        self.getippt = []           # in diesem Auftrag getippter Text (gegen doppeltes Tippen)
        self.erster_text = False    # asr.first_partial protokolliert
        self.worte = 0              # Wörter mit Inhalt im Text bisher (Log asr.worte: wann war welches Wort da?)
        self.sichtbar = False       # cmd.first_visible protokolliert
        self.korr = 0               # Korrekturen im Text bisher (korrekturen): nur ein Anstieg unterbricht
        self.alt_offen = 0          # Stücke einer verworfenen Äußerung davor, deren Text noch aussteht (zählen nicht)
        self.enter_korr = ""        # Begriff, dessen Enter wegen einer Korrektur schon einmal unterbrochen wurde

    def ganzer_text(self):
        return " ".join(self.teile)
