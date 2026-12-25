"""Offline: python -B tests/live_latenz.py (nach dem Build).

Echte Engine, Prozessstart, generiertes Bild und Zuruf.exe im Trockenlauf.
Kein Mikrofon, kein Netz, keine Windows-Eingabe. Fertiger Text direkt beim
synthetischen Sprachstart, geskriptete Modellantworten ohne Wartezeit.
Die erste Bestätigung ist KEIN sichtbarer Klick auf dem Desktop.
"""
import importlib
import json
import statistics
import time

import live_frueh as lf


class Messung(lf.Echt):
    async def fokus_zurueck(self):
        pass  # Kein Wechsel des Arbeitsfensters, auch wenn Zuruf offen ist.

    def erste_bewegung(self, raw):
        self.bestaetigt.append((time.monotonic(), json.loads(raw)))
        super().erste_bewegung(raw)


def lauf():
    e = Messung()
    try:
        e.bestaetigt = []
        e.delay = 0
        e.script = [lf.comp(lf.click()), (None, "OK", [])]
        e.sag("Klick auf das Feld.", more=False)
        e.ruhe()
        if not lf.wait_for(lambda: e.kinds("agent"), 20) or not e.idle():
            raise RuntimeError("Kein Abschluss innerhalb der Frist")
        if (len(e.spawns) != 1 or len(e.calls) != 2 or e.kinds("agent") != ["OK"]
                or len(e.bestaetigt) != 1 or e.bestaetigt[0][1].get("dry") is not True
                or e.bestaetigt[0][1].get("kind") != "click"):
            raise RuntimeError("Kein eindeutiger Trockenlauf mit genau einem Klick")
        ende = next(t for t, k, v in e.log if k == "agent")
        return tuple(round((t - e.first_voice) * 1000) for t in (e.bestaetigt[0][0], ende))
    finally:
        e.close()


if __name__ == "__main__":
    importlib.reload(lf.frueh)  # Originalfristen statt Kurzfristen der Sprachtests
    print("Ab simuliertem Sprachstart (ms): erste Trockenlauf-Bestätigung / Abschluss")
    werte = []
    for i in range(5):
        werte.append(lauf())
        print(i + 1, *werte[-1], flush=True)
    print("Median", *map(statistics.median, zip(*werte)))
