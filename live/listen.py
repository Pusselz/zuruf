"""Dauerhaft zuhören: Mikrofon an, jeder gesprochene Satz geht als Nachricht in die Sitzung.

gpt-live-transcribe hat keine Sprechpausen-Erkennung auf dem Server (Doku), deshalb erkennt
Zuruf Anfang und Ende eines Satzes lokal. Gesendet wird nur Sprache (mit kurzem Vorlauf),
keine Stille. Nach einem Satz: input_audio_buffer.commit -> fertiger Text -> Engine.on_speech.
Die 30-s-Grenze schneidet nur das Audio: das Stück geht mit more=True an die Engine, die Eingabe
läuft weiter. Die Engine verbindet die Stücke und schickt sie erst nach einer Pause als Aufgabe ab.
Vorlauf: Sprachbeginn (engine.speech_start, mit der Zahl der Stücke ohne fertigen Text) und Ende
mit dem Zeitpunkt des letzten lauten Blocks
(engine.speech_end, time.monotonic) gehen sofort an die Engine, wenn sie die Methoden hat.

ZURUF_SPRACHE=neu (Standard, engine.sprache == "neu"): Ein Stück geht FRÜH ab, nicht erst nach 1,2 s Stille
(Hoerer): nach einem Satzzeichen im Teiltext und einer Mikropause, spätestens nach etwa 4 s an der nächsten
Mikropause, hart nach 8 s. Die 1,2-s-Pause beendet weiterhin die Äußerung. Der Pegel wird gegen einen
mitlaufenden Rauschboden gemessen (Pegel), damit Dauergeräusch nicht als Sprache zählt.
"""
import asyncio
import audioop
import base64
import collections
import re
import time

import aiohttp

from openai_live import WS, CLOCK, reserve, settle, check_error, ProviderError

RATE = 24000
BLOCK = 960          # 40 ms
PREROLL = 8          # 320 ms Vorlauf vor dem ersten lauten Block
MAX_BLOCKS = 750     # 30 s Audio pro Stück (danach neues Stück, die Eingabe läuft weiter)


def _tell(engine, name, *args, **kwargs):
    """Optionaler Vorlauf-Hinweis an die Engine (ältere Engines und Test-Doubles haben ihn nicht).
    Ein Fehler dort darf das Zuhören nie stören."""
    fn = getattr(engine, name, None)
    if fn is not None:
        try:
            fn(*args, **kwargs)
        except Exception:
            pass


def pause_blocks(partial):
    """Pausenlänge (Blöcke à 40 ms) bis "Satz fertig". Nach „und“, „dann“ … länger warten."""
    if not partial.strip():
        return 36
    if re.search(r"(?i)\b(?:und|oder|aber|weil|dann|also|ähm?)\s*[,.;…]*$", partial):
        return 52
    return 30


async def listen_forever(engine):
    import sounddevice as sd
    loop = asyncio.get_running_loop()
    q = asyncio.Queue()
    stopped = asyncio.Event()

    def capture(data, frames, when, status):
        if engine.listening:
            loop.call_soon_threadsafe(q.put_nowait, bytes(data))

    def finish_capture():
        # Gerät jetzt stoppen, bereits aufgenommene Blöcke aber bis zur Endmarke abarbeiten.
        stopped.set()
        try:
            mic.abort()
        finally:
            loop.call_soon(q.put_nowait, None)

    http = aiohttp.ClientSession(headers={"Authorization": "Bearer " + engine.key},
                                 timeout=aiohttp.ClientTimeout(total=None, sock_connect=10), trust_env=False)
    try:
        mic = sd.RawInputStream(channels=1, samplerate=RATE, dtype="int16", blocksize=BLOCK, callback=capture)
        with mic:
            engine.finish_capture = finish_capture
            engine.report("msg", "Ich höre zu. Sprich einfach – auch während ich arbeite.")
            backoff = 1.0
            while engine.listening:
                started = CLOCK()
                try:
                    await session(engine, http, q)
                except (ProviderError, aiohttp.ClientError, ConnectionError, asyncio.TimeoutError) as exc:
                    if not engine.listening:
                        raise
                    # Kurzer Netz- oder Serverfehler: neu verbinden statt das Zuhören zu beenden.
                    if CLOCK() - started > 60:
                        backoff = 1.0
                    engine.report("msg", "Spracherkennung wird neu verbunden …" if backoff < 8 else
                                  f"Spracherkennung gestört ({type(exc).__name__}), neuer Versuch …")
                    try:
                        await asyncio.wait_for(stopped.wait(), backoff)
                        break
                    except asyncio.TimeoutError:
                        pass
                    backoff = min(backoff * 2, 15)
                    while not q.empty():
                        q.get_nowait()
    finally:
        engine.finish_capture = None
        await http.close()


# ---------- neu: früh abschicken ----------
SATZ_PAUSE = 8       # 320 ms Mikropause nach einem Satzzeichen im Teiltext -> Stück abschicken
SATZ_MIN = 12        # … aber erst ab 0,5 s Stimme im Stück
TAKT_AB = 88         # 3,5 s seit Stückbeginn: an der nächsten Mikropause abschicken
TAKT_PAUSE = 5       # 200 ms echte Stille (unter der Laut-Grenze). Ein Pegel-Tal reicht hier nicht: Es liegt
                     # oft mitten im Wort (Verschlusslaut) und der Schnitt zerteilt das Wort.
TAKT_KURZ_AB = 113   # 4,5 s seit Stückbeginn: schon eine kürzere Stille reicht (flüssiges Sprechen)
TAKT_KURZ = 4        # 160 ms
TAL_AB = 150         # 6,0 s ohne jede Stille (Geräusch füllt die Pausen): am nächsten Pegel-Tal abschicken
TAL_PAUSE = 4        # 160 ms
MAX_TAL_AB = 175     # 7,0 s: schon ein kurzes Tal reicht
MAX_HART = 200       # 8,0 s: harte Obergrenze auch ohne Pause
BODEN_FENSTER = 100  # 4 s Pegel für den Rauschboden
BODEN_FAKTOR = 2.2   # „laut“ heißt: so viel über dem Rauschboden
TAL_ANTEIL = .3      # Pegel-Tal: unter diesem Anteil des laufenden Sprachpegels
SATZENDE = re.compile(r"[.!?…][\"'»“”)]*\s*$")


class Pegel:
    """Laut oder leise je 40-ms-Block, gegen einen mitlaufenden Rauschboden statt einer festen Schwelle.
    Boden = 10. Perzentil der letzten 4 s (in Sprache gibt es immer leise Blöcke; Dauergeräusch hebt ihn an).
    Kurze laute Geräusche (Husten, Knall) heben die Grenze bewusst nicht für länger an: Sonst wäre Zuruf
    danach taub. Laut ohne Text hält nichts auf (frueh.STUMM in der Engine)."""

    def __init__(self):
        self.peak, self.laut = 0, 0.0
        self.hist = collections.deque(maxlen=BODEN_FENSTER)

    def boden(self):
        if len(self.hist) < 10:
            return 0
        return sorted(self.hist)[len(self.hist) // 10]

    def grenze(self):
        return max(110, self.peak * .07, self.boden() * BODEN_FAKTOR)

    def block(self, level):
        """-> (laut, tal). tal: leise oder deutlich unter dem laufenden Sprachpegel (Mikropause im Redefluss)."""
        self.peak = max(int(self.peak * .995), level)
        self.hist.append(level)
        laut = level > self.grenze()
        if laut:
            self.laut = level if not self.laut else self.laut * .9 + level * .1
        return laut, (not laut) or level < self.laut * TAL_ANTEIL


class Hoerer:
    """Reine Schnittlogik (ohne Netz und Uhr). block(level, teiltext) -> (Schritte, laut). Schritte:
      "start"   Äußerung beginnt (Vorlauf-Ring senden)      "weiter"  neues Stück derselben Äußerung beginnt
      "senden"  dieser Block gehört zum offenen Stück        ("commit", grund)  grund: satz | takt | max | pause
      "ende"    Äußerung vorbei (Pause wie bisher: 1,2 s; nach „und“, „dann“ … länger)
    Nach satz/takt ruht das Senden bis zum nächsten Laut (die Pause dazwischen kostet nichts)."""

    def __init__(self, pegel=None):
        self.pegel = pegel or Pegel()
        self.spricht = self.stueck = False
        self.voiced = self.quiet = self.tal = self.n = self.stimme = 0
        self.pause_soll = 30

    def _neu(self, voiced):
        self.stueck, self.n, self.stimme, self.quiet, self.tal = True, 0, voiced, 0, 0

    def block(self, level, teiltext=""):
        laut, tal = self.pegel.block(level)
        if not self.spricht:
            self.voiced = self.voiced + 1 if laut else 0
            if self.voiced >= 3:                    # 120 ms Sprache am Stück -> Äußerung beginnt
                self.spricht = True
                self._neu(self.voiced)
                return ["start"], laut
            return [], laut
        if not self.stueck:                         # Pause zwischen zwei Stücken derselben Äußerung
            self.voiced = self.voiced + 1 if laut else 0
            self.quiet = 0 if laut else self.quiet + 1
            if self.voiced >= 2:
                self._neu(self.voiced)
                return ["weiter"], laut
            if self.quiet >= self.pause_soll:
                self.spricht, self.voiced = False, 0
                return ["ende"], laut
            return [], laut
        self.n += 1
        out = ["senden"]
        if laut:
            self.quiet, self.stimme = 0, self.stimme + 1
        else:
            self.quiet += 1
        self.tal = self.tal + 1 if tal else 0
        soll = pause_blocks(teiltext)
        grund = None
        if self.quiet >= soll:
            grund = "pause"
        elif self.quiet >= SATZ_PAUSE and self.stimme >= SATZ_MIN and SATZENDE.search(teiltext or ""):
            grund = "satz"
        elif self.n >= TAKT_AB and self.quiet >= TAKT_PAUSE:
            grund = "takt"
        elif self.n >= TAKT_KURZ_AB and self.quiet >= TAKT_KURZ:
            grund = "takt"
        elif self.n >= TAL_AB and self.tal >= TAL_PAUSE:
            grund = "takt"
        elif self.n >= MAX_HART or (self.n >= MAX_TAL_AB and self.tal >= 2):
            grund = "max"
        if grund:
            out.append(("commit", grund))
            if grund == "pause":
                self.spricht = self.stueck = False
                self.voiced = 0
                out.append("ende")
            elif grund == "max":
                self._neu(0)                        # ohne Lücke weiter
            else:
                self.stueck, self.voiced, self.pause_soll = False, 0, soll
        return out, laut


async def session_neu(engine, http, q):
    """Wie session, aber Stücke gehen früh ab (Hoerer). on_speech(text, more): more=True, solange die
    Äußerung weiterläuft (satz/takt/max); die Pause am Ende liefert more=False oder nur speech_end."""
    started = CLOCK()
    async with http.ws_connect(WS + "/realtime?intent=transcription", receive_timeout=None,
                               heartbeat=20, max_msg_size=4_000_000) as ws:
        audio = {"format": {"type": "audio/pcm", "rate": RATE}, "turn_detection": None,
                 "transcription": {"model": "gpt-live-transcribe", "delay": "minimal", "languages": ["de"]}}
        await ws.send_json({"type": "session.update", "session": {"type": "transcription", "audio": {"input": audio}}})
        teile, folge = {}, []               # Teiltext je Stück (item_id) und ihre Reihenfolge
        # je ausstehendem Stück, in Sprechreihenfolge: [weiter?, Zeitpunkt, Grund, item_id, fertiger Text | None]
        cut = collections.deque()
        zahl = {"commit": 0, "fertig": 0}
        hoerer = Hoerer()

        def mark():
            engine.voice = hoerer.spricht                       # Ton: der Nutzer spricht (laut Pegel)
            engine.talking = hoerer.spricht or len(cut) > 0     # … oder Text steht noch aus

        def offen_text():
            """Teiltext des Stücks, das gerade aufgenommen wird (noch nicht abgeschickt)."""
            i = zahl["commit"] - zahl["fertig"]
            return teile.get(folge[i], "") if i < len(folge) else ""

        async def read():
            async for msg in ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                e = msg.json()
                check_error(e)
                kind = e.get("type", "")
                if kind.endswith("input_audio_transcription.delta"):
                    key = e.get("item_id") or f"#{zahl['fertig']}"
                    if key not in teile:
                        teile[key] = ""
                        folge.append(key)
                    teile[key] += e.get("delta", "")
                    text = " ".join(teile[k].strip() for k in folge if teile[k].strip())
                    engine.report("partial", text)
                    engine.on_partial(text)
                elif kind.endswith("input_audio_transcription.failed"):
                    raise ProviderError("Spracherkennung nicht vollständig")
                elif kind == "input_audio_buffer.committed":
                    # Die API meldet jedes abgeschickte Stück mit seiner item_id, in der Reihenfolge der commits.
                    for c in cut:
                        if c[3] is None and c[4] is None:
                            c[3] = e.get("item_id")
                            break
                elif kind.endswith("input_audio_transcription.completed"):
                    # Der fertige Text gehört zu SEINEM Stück (item_id), nicht zum ältesten: Die Texte können
                    # vertauscht ankommen (gemessen 1 von 93 Läufen). Ohne bekannte item_id wie bisher das älteste.
                    iid = e.get("item_id")
                    c = (next((x for x in cut if iid and x[3] == iid and x[4] is None), None)
                         or next((x for x in cut if x[4] is None), None))
                    if c is None:
                        continue
                    at, grund = c[1], c[2]
                    text = (e.get("transcript") or "").strip()
                    # Teiltext dieses Stücks: über seine item_id. Kennt das Stück keine Teiltexte (Geräusch), gehört
                    # ihm auch keiner – nie den Teiltext des NÄCHSTEN Stücks nehmen. Ohne item_id: das älteste.
                    key = iid if iid in teile else (folge[0] if folge and not iid else None)
                    hatte = teile.pop(key, "") if key is not None else ""
                    if key in folge:
                        folge.remove(key)
                    zahl["fertig"] += 1
                    _tell(engine, "speech_log", "final", chars=len(text), ms=round((CLOCK() - at) * 1000), reason=grund)
                    if not text and hatte.strip() and grund in ("pause", "mic_off"):
                        raise ProviderError("Spracherkennung nicht vollständig")
                    c[4] = text
                    # In Sprechreihenfolge an die Engine: Ein Text, der seinem Vorgänger zuvorkommt, wartet auf ihn
                    # (höchstens bis zur 8-s-Frist des Vorgängers unten).
                    while cut and cut[0][4] is not None:
                        fertig = cut.popleft()
                        mark()
                        engine.on_speech(fertig[4], more=fertig[0])
                    rest = " ".join(teile[k].strip() for k in folge if teile[k].strip())
                    if rest:                            # Teiltext der Stücke danach bleibt sichtbar (auch fürs Modell)
                        engine.on_partial(rest)

        reader = asyncio.ensure_future(read())
        ring = collections.deque(maxlen=PREROLL)
        sent, last_voice, first_voice, cid = 0, 0.0, 0.0, None

        async def send(part):
            nonlocal sent, cid
            if cid is None:
                cid = reserve("transcribe", .01)
            await ws.send_json({"type": "input_audio_buffer.append", "audio": base64.b64encode(part).decode()})
            sent += 1

        async def commit(reason, more):
            nonlocal sent, cid
            # Vor dem await registrieren: eine schnelle Antwort darf die Buchung nicht überholen.
            cut.append([more, CLOCK(), reason, None, None])
            zahl["commit"] += 1
            mark()
            _tell(engine, "speech_log", "commit", reason=reason, ms=sent * 40)
            await ws.send_json({"type": "input_audio_buffer.commit"})
            settle(cid, sent * .04 / 60 * .017)
            cid, sent = None, 0

        try:
            while engine.listening or getattr(engine, "finish_capture", None):
                if not hoerer.spricht and not cut and CLOCK() - started > 55 * 60:
                    break
                if cut and CLOCK() - cut[0][1] > 8:
                    raise ProviderError("Antwort der Spracherkennung fehlt")
                if reader.done():
                    reader.result()
                    raise ProviderError("Spracherkennung beendet")
                try:
                    part = await asyncio.wait_for(q.get(), 1.0)
                except asyncio.TimeoutError:
                    continue
                if part is None:
                    break
                level = audioop.rms(part, 2)
                war = hoerer.spricht
                schritte, laut = hoerer.block(level, offen_text())
                engine.report("level", min(1.0, level / max(500, hoerer.pegel.peak * .55)))
                if laut:
                    if not war and hoerer.voiced == 1:
                        first_voice = time.monotonic() - BLOCK / RATE
                    last_voice = time.monotonic()
                if "senden" not in schritte:
                    ring.append(part)
                for schritt in schritte:
                    if schritt == "start":
                        engine.first_voice = first_voice
                        mark()
                        _tell(engine, "speech_log", "start", pending=len(cut))
                        _tell(engine, "speech_start", len(cut))
                    if schritt in ("start", "weiter"):
                        for p in ring:
                            await send(p)
                        ring.clear()
                    elif schritt == "senden":
                        await send(part)
                    elif schritt == "ende":
                        mark()
                        _tell(engine, "speech_end", last_voice)
                    elif isinstance(schritt, tuple):
                        await commit(schritt[1], more=schritt[1] != "pause")
            if hoerer.stueck and sent:
                await commit("mic_off", more=False)
            hoerer.spricht = hoerer.stueck = False
            mark()
            # Vor dem Schließen den Text des letzten Satzes abwarten (höchstens 5 s).
            t = CLOCK()
            while cut and not reader.done() and CLOCK() - t < 5:
                await asyncio.sleep(.02)
            if reader.done():
                reader.result()
            if cut:
                raise ProviderError("Spracherkennung nicht vollständig")
        except Exception as exc:
            _tell(engine, "speech_log", "error", error=type(exc).__name__, pending=len(cut))
            if hoerer.spricht or cut or teile:
                _tell(engine, "speech_lost")
            raise
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            engine.talking = engine.voice = False


async def session(engine, http, q):
    if getattr(engine, "sprache", "alt") == "neu":
        return await session_neu(engine, http, q)
    started = CLOCK()
    async with http.ws_connect(WS + "/realtime?intent=transcription", receive_timeout=None,
                               heartbeat=20, max_msg_size=4_000_000) as ws:
        audio = {"format": {"type": "audio/pcm", "rate": RATE}, "turn_detection": None,
                 "transcription": {"model": "gpt-live-transcribe", "delay": "minimal", "languages": ["de"]}}
        await ws.send_json({"type": "session.update", "session": {"type": "transcription", "audio": {"input": audio}}})
        partial = {"text": "", "open": 0}   # open: abgeschickte Sätze ohne fertigen Text
        cut = collections.deque()           # (30-s-Schnitt?, Zeitpunkt) pro ausstehendem Stück
        state = {"speaking": False}

        def mark():
            # Engine wartet mit dem Abschicken, solange gesprochen wird oder Text noch aussteht.
            engine.talking = state["speaking"] or partial["open"] > 0

        async def read():
            async for msg in ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                e = msg.json()
                check_error(e)
                kind = e.get("type", "")
                if kind.endswith("input_audio_transcription.delta"):
                    partial["text"] += e.get("delta", "")
                    engine.report("partial", partial["text"])
                    engine.on_partial(partial["text"])
                elif kind.endswith("input_audio_transcription.failed"):
                    raise ProviderError("Spracherkennung nicht vollständig")
                elif kind.endswith("input_audio_transcription.completed"):
                    if not cut:
                        continue
                    more, at = cut.popleft()
                    text = (e.get("transcript") or "").strip()
                    _tell(engine, "speech_log", "final", chars=len(text), ms=round((CLOCK() - at) * 1000))
                    if not text and partial["text"].strip():
                        raise ProviderError("Spracherkennung nicht vollständig")
                    partial["text"] = ""
                    partial["open"] = max(0, partial["open"] - 1)
                    mark()
                    # Nicht warten: eine Aufgabe kann laufen, während weiter zugehört wird.
                    # Auch leerer Text geht weiter: er beendet eine an der 30-s-Grenze geschnittene Eingabe.
                    engine.on_speech(text, more=more)

        reader = asyncio.ensure_future(read())
        ring = collections.deque(maxlen=PREROLL)
        speaking, voiced, quiet, sent, peak = False, 0, 0, 0, 0
        last_voice = 0.0                    # monotonic des letzten lauten Blocks (gemeinsame Pausenuhr)
        cid = None

        async def commit(reason):
            nonlocal speaking, voiced, sent, cid
            more = reason == "chunk"
            # Vor dem await registrieren: eine schnelle Antwort darf die Buchung nicht überholen.
            cut.append((more, CLOCK()))
            partial["open"] += 1
            if not more:
                speaking, voiced = False, 0
                state["speaking"] = False
                _tell(engine, "speech_end", last_voice)
            mark()
            _tell(engine, "speech_log", "commit", reason=reason, ms=sent * 40)
            await ws.send_json({"type": "input_audio_buffer.commit"})
            settle(cid, sent * .04 / 60 * .017)
            cid, sent = None, 0

        try:
            # Verbindungen höchstens ~55 min, dann frisch aufbauen (nur zwischen zwei Sätzen).
            while engine.listening or getattr(engine, "finish_capture", None):
                if not speaking and not cut and CLOCK() - started > 55 * 60:
                    break
                if cut and CLOCK() - cut[0][1] > 8:
                    raise ProviderError("Antwort der Spracherkennung fehlt")
                if reader.done():
                    reader.result()
                    raise ProviderError("Spracherkennung beendet")
                try:
                    part = await asyncio.wait_for(q.get(), 1.0)
                except asyncio.TimeoutError:
                    continue
                if part is None:
                    break
                level = audioop.rms(part, 2)
                peak = max(int(peak * .995), level)
                engine.report("level", min(1.0, level / max(500, peak * .55)))
                active = level > max(110, peak * .07)
                if active:
                    last_voice = time.monotonic()
                if not speaking:
                    ring.append(part)
                    if active and not voiced:
                        first_voice = last_voice - BLOCK / RATE
                    voiced = voiced + 1 if active else 0
                    if voiced >= 3:   # 120 ms Sprache am Stück -> Satz beginnt
                        speaking, quiet, sent = True, 0, 0
                        state["speaking"] = True
                        mark()
                        engine.first_voice = first_voice
                        _tell(engine, "speech_log", "start", pending=partial["open"])
                        _tell(engine, "speech_start", partial["open"])   # offen > 0: Text davor steht noch aus
                        cid = reserve("transcribe", .01)
                        for p in ring:
                            await ws.send_json({"type": "input_audio_buffer.append", "audio": base64.b64encode(p).decode()})
                            sent += 1
                        ring.clear()
                    continue
                if cid is None:  # erstes Audio nach einem 30-s-Schnitt
                    cid = reserve("transcribe", .01)
                await ws.send_json({"type": "input_audio_buffer.append", "audio": base64.b64encode(part).decode()})
                sent += 1
                quiet = 0 if active else quiet + 1
                if quiet == 17 and not partial["open"]:
                    _tell(engine, "speech_quiet")  # 680 ms: nur Rechenzeit nutzen, noch kein Satzende
                pause = quiet >= pause_blocks(partial["text"])
                if pause or sent >= MAX_BLOCKS:
                    await commit("pause" if pause else "chunk")
            if speaking and sent:
                await commit("mic_off")
            # Vor dem Schließen den Text des letzten Satzes abwarten (höchstens 5 s).
            t = CLOCK()
            while partial["open"] and not reader.done() and CLOCK() - t < 5:
                await asyncio.sleep(.02)
            if reader.done():
                reader.result()
            if partial["open"]:
                raise ProviderError("Spracherkennung nicht vollständig")
        except Exception as exc:
            _tell(engine, "speech_log", "error", error=type(exc).__name__, pending=len(cut))
            if speaking or cut or partial["text"]:
                _tell(engine, "speech_lost")
            raise
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            engine.talking = False
