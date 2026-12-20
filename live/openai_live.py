"""Live-only OpenAI adapters. No model fallbacks or keys in logs, bounded calls."""
import asyncio
import base64
import ctypes
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from contextlib import asynccontextmanager

import aiohttp

ROOT = Path(__file__).resolve().parent
RUNS = Path(os.environ.get("ZURUF_RESULTS", ROOT.parent / "build" / "live"))
BASE = "https://api.openai.com/v1"
WS = "wss://api.openai.com/v1"
CLOCK = time.perf_counter
# Keine Kostengrenze. Der Verbrauch wird nur protokolliert:
# python live/openai_live.py zeigt die Summen. Grenzen setzt man im OpenAI-Konto (Limits).
# USD/1M tokens for short requests ignoring cached-token discounts (upper estimate).
MODELS = {
    "terra": ("gpt-6.1-terra", "fast", "none", 2, 10),
    "terra-low": ("gpt-6.1-terra", "fast", "low", 2, 10),
    "terra-standard": ("gpt-6.1-terra", "default", "none", 1, 5),
    "sol": ("gpt-6.2-sol", "ultrafast", "low", 6, 30),
    "luna": ("gpt-6-luna", "default", "low", .10, .50),
    "decisions": ("gpt-6-luna", None, None, .10, 0),
}


def ms(start):
    return round(1000 * (CLOCK() - start), 1)


def key(source=None):
    source=source or os.environ.get("ZURUF_KEY_SOURCE") or "environment"
    if source=="windows":
        from credentials import read
        value=read()
        if not value:
            raise RuntimeError("No valid OpenAI API key in Windows Credential Manager")
        return value
    if source=="clipboard":
        w = ctypes.WinDLL("user32")
        k = ctypes.WinDLL("kernel32")
        w.GetClipboardData.restype = ctypes.c_void_p
        k.GlobalLock.argtypes = [ctypes.c_void_p]
        k.GlobalLock.restype = ctypes.c_void_p
        k.GlobalUnlock.argtypes = [ctypes.c_void_p]
        if not w.OpenClipboard(None):
            raise RuntimeError("Clipboard busy")
        try:
            h = w.GetClipboardData(13)
            ptr = k.GlobalLock(h) if h else None
            if not ptr:
                raise RuntimeError("No OpenAI key in clipboard")
            try:
                value = ctypes.wstring_at(ptr).strip()
            finally:
                k.GlobalUnlock(h)
        finally:
            w.CloseClipboard()
    elif source=="environment":
        value = os.environ.get("OPENAI_API_KEY", "").strip()
    else:
        raise ValueError("Unknown credential source")
    if not re.fullmatch(r"sk-[A-Za-z0-9_-]{20,}", value):
        raise RuntimeError("No valid OpenAI API key in selected source")
    return value


class ProviderError(Exception):
    pass


def check_error(data, status=200):
    err = data.get("error")
    if status < 400 and not err and data.get("type") != "error":
        return
    err = err if isinstance(err, dict) else {}
    # Never print provider bodies, headers, echoed input, keys, or IDs.
    def safe(x):
        return x if isinstance(x, str) and re.fullmatch(r"[a-zA-Z0-9_.\[\]-]{1,60}", x) and not x.startswith("sk-") else "-"
    raise ProviderError(f"HTTP {status} {safe(err.get('type'))}:{safe(err.get('code'))} field={safe(err.get('param'))}")


_LEDGER_LOCAL = threading.local()


def _init_ledger(path):
    path.parent.mkdir(exist_ok=True, parents=True)
    db = sqlite3.connect(path, isolation_level=None, timeout=8)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute("""CREATE TABLE IF NOT EXISTS calls
                  (id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP,
                   route TEXT, reserve REAL, estimate REAL, tin INTEGER, tout INTEGER)""")
    cols = {r[1] for r in db.execute("PRAGMA table_info(calls)")}
    if "tcache" not in cols:
        db.execute("ALTER TABLE calls ADD COLUMN tcache INTEGER")  # davon aus dem Prompt-Cache
    if "model" not in cols:
        db.execute("ALTER TABLE calls ADD COLUMN model TEXT")      # Modell-Schlüssel (z. B. terra-low)
    return db


def ledger():
    return _init_ledger(RUNS / "usage.sqlite")


def _is_temp_path(path):
    try:
        import tempfile
        return str(path).lower().startswith(str(Path(tempfile.gettempdir()).resolve()).lower())
    except Exception:
        return False


def _cached_ledger():
    path = (RUNS / "usage.sqlite").resolve()
    if _is_temp_path(path):
        return _init_ledger(path), True
    key = str(path)
    cache = getattr(_LEDGER_LOCAL, "conns", None)
    if cache is None:
        cache = {}
        _LEDGER_LOCAL.conns = cache
    db = cache.get(key)
    if db is not None:
        try:
            if path.exists():
                return db, False
        except OSError:
            pass
        try:
            db.close()
        except Exception:
            pass
        cache.pop(key, None)
    db = _init_ledger(path)
    cache[key] = db
    return db, False


def reserve(route, amount, model=None):
    db, close = _cached_ledger()
    try:
        db.execute("BEGIN IMMEDIATE")
        cid = db.execute("INSERT INTO calls(route,reserve,model) VALUES (?,?,?)", (route, amount, model)).lastrowid
        db.commit()
        return cid
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        raise
    finally:
        if close:
            db.close()


def price(usage, pi, po, tier_used=None, tier_asked=None):
    """Kosten in USD aus dem usage-Objekt (Doku developers.openai.com, Stand 19.12.2026):
    Cache-Lesen 5 % des Eingabepreises, Cache-Schreiben (30 min) 125 %. Wird eine Fast-Anfrage
    auf Standard herabgestuft, gilt der halbe Preis."""
    tin, tout = usage.get("input_tokens") or 0, usage.get("output_tokens") or 0
    d = usage.get("input_tokens_details") or {}
    cached, write = d.get("cached_tokens") or 0, d.get("cache_write_tokens") or 0
    plain = max(0, tin - cached - write)
    usd = (plain * pi + cached * pi * .05 + write * pi * 1.25 + tout * po) / 1e6
    if tier_asked == "fast" and tier_used == "default":
        usd /= 2
    return usd, tin, tout, cached


def settle(cid, total, tin=0, tout=0, cached=None):
    db, close = _cached_ledger()
    try:
        db.execute("UPDATE calls SET estimate=?, tin=?, tout=?, tcache=? WHERE id=?", (total, tin, tout, cached, cid))
    finally:
        if close:
            db.close()


def totals():
    db = ledger()
    try:
        return db.execute("""SELECT route,COUNT(*),COUNT(estimate),ROUND(sum(estimate),6),
                             ROUND(sum(reserve),6) FROM calls GROUP BY route""").fetchall()
    finally:
        db.close()


def image_input(jpeg):
    return {"type": "input_image", "detail": "high",
            "image_url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}


def question(choices, instructions):
    return {"name": "action", "type": "choice", "instructions": instructions,
            "choices": [{"value": a, "description": d} for a, d in choices.items()]}


def fn(name, props, description):
    return {"type": "function", "name": name, "description": description, "strict": True,
            "parameters": {"type": "object", "properties": props, "required": list(props),
                           "additionalProperties": False}}


def decision_choice(answer, options):
    a = answer["answers"][0]
    value = a["choice"]
    if a.get("type") != "choice" or value not in options:
        raise ProviderError("Invalid choice")
    confidence = next((p["probability"] for p in a.get("probabilities", []) if p["value"] == value), None)
    return value, confidence


class OpenAI:
    def __init__(self,credential=None):
        self.credential=credential

    async def __aenter__(self):
        if os.environ.get("ZURUF_LIVE") != "1":
            raise RuntimeError("Choose live mode explicitly: ZURUF_LIVE=1")
        self.http = aiohttp.ClientSession(
            headers={"Authorization": "Bearer " + (self.credential or key())}, trust_env=False,
            timeout=aiohttp.ClientTimeout(total=23, connect=8), raise_for_status=False)
        return self

    async def __aexit__(self, *_):
        await self.http.close()

    @asynccontextmanager
    async def socket(self, endpoint):
        if endpoint not in ("responses", "live/sessions", "realtime?intent=transcription"):
            raise ValueError("Endpoint not allowed")
        try:
            async with self.http.ws_connect(WS + "/" + endpoint, receive_timeout=16,
                                            max_msg_size=4_000_000, timeout=3) as sock:
                yield sock
        except aiohttp.WSServerHandshakeError as e:
            raise ProviderError("OpenAI WS handshake HTTP " + str(e.status)) from None

    async def decide(self, state, choices, instructions, jpeg=None):
        data = {"model": "gpt-6-luna", "input": state, "questions": [question(choices, instructions)]}
        if len(json.dumps(data).encode()) > 5700:
            raise ValueError("Decision input too long")
        if jpeg:
            data["input"] = [{"role": "user", "content": [
                {"type": "input_text", "text": state}, image_input(jpeg)]}]
        cid = reserve("decisions", .0015)
        t = CLOCK()
        async with self.http.post(BASE + "/decisions", json=data, allow_redirects=False) as resp:
            body = await resp.json(content_type=None)
            check_error(body, resp.status)
        label, confidence = decision_choice(body, choices)
        ready = ms(t)
        usage = body.get("usage") or {}
        tin = usage.get("input_tokens")
        if tin is not None:
            settle(cid, tin * .10 / 1e6, tin)
        return dict(model=body.get("model", data["model"]), tier="decisions",
                    name="select_action", arguments={"action": label}, confidence=confidence,
                    ready_ms=ready, total_ms=ready, input_tokens=tin, output_tokens=0)

    async def function(self, route, state, tools, instructions, jpeg=None, socket=None, limit=230,
                       continuation=None, pen_preview=None):
        model, tier, effort, pi, po = MODELS[route]
        if route == "decisions" or limit < 16 or limit > 2200:
            raise ValueError("Invalid tool request")
        data = {"model": model, "service_tier": tier, "reasoning": {"effort": effort},
                "store": False, "max_output_tokens": limit, "parallel_tool_calls": False,
                "tool_choice": "required", "tools": tools, "instructions": instructions,
                "input": state}
        native = tools == [{"type":"computer"}]
        if native:
            data.pop("parallel_tool_calls")
        nbytes = len(json.dumps(data,ensure_ascii=False).encode())
        if nbytes > 26000:
            raise ValueError("Function payload too large")
        if jpeg:
            data["input"] = [{"role": "user", "content": [
                {"type": "input_text", "text": state}, image_input(jpeg)]}]
        previous_tokens = 0
        if continuation:
            if not (native and socket is not None and jpeg):
                raise ValueError("A computer reply requires a new screenshot on the same connection")
            rid, call_id, previous_tokens = continuation
            data["previous_response_id"] = rid
            data["input"] = [{"type":"computer_call_output", "call_id":call_id,
                              "output":{"type":"computer_screenshot", "detail":"original",
                                        "image_url":image_input(jpeg)["image_url"]}},
                             {"role":"user","content":state}]
        # Reserve even when the network fails. Screens are capped to 960x600 at source.
        cid = reserve(route, ((nbytes + previous_tokens + (4300 if jpeg else 800)) * pi + po * limit) / 1e6)
        async def events():
            if socket is not None:
                await socket.send_json({"type": "response.create", **data})
                while True:
                    ev = await socket.receive_json()
                    yield ev
                    if ev.get("type") in ("response.completed", "response.failed", "response.incomplete", "error"):
                        break
            else:
                async with self.http.post(BASE + "/responses", json={**data, "stream": True},
                                          allow_redirects=False) as resp:
                    if resp.status != 200:
                        check_error(await resp.json(content_type=None), resp.status)
                    async for line in resp.content:
                        if line.startswith(b"data:") and b"[DONE]" not in line:
                            yield json.loads(line[5:])
        t = CLOCK()
        arg_start = first = call = final = None
        preview_id = None
        async for ev in events():
            check_error(ev)
            kind = ev.get("type")
            if kind == "response.output_item.added" and pen_preview:
                item = ev["item"]
                if item.get("type") == "function_call" and item.get("name") == "pen":
                    preview_id = item.get("id")
            if kind == "response.function_call_arguments.delta":
                if arg_start is None:
                    arg_start = ms(t)
                if preview_id and ev.get("item_id") == preview_id:
                    # The receiver may preview bounded strokes in disposable
                    # canvas memory only, never dispatch arbitrary tool calls.
                    pen_preview(ev["delta"])
            if kind == "response.output_item.done" and ev["item"].get("type") == ("computer_call" if native else "function_call"):
                if call is not None:
                    raise ProviderError("Multiple function calls")
                call = ev["item"]
                first = ms(t)
            if kind in ("response.completed", "response.failed", "response.incomplete"):
                final = ev["response"]
                check_error(final)
        if not final:
            raise ProviderError("No final event")
        ready = ms(t)
        usage = final.get("usage") or {}
        tin, tout = usage.get("input_tokens"), usage.get("output_tokens")
        if tin is not None and tout is not None:
            settle(cid, (tin * pi + tout * po) / 1e6, tin, tout)
        if final.get("status") != "completed" or not call:
            raise ProviderError("No complete function call: " + str(final.get("status")))
        if native:
            if call.get("pending_safety_checks") or call.get("status")!="completed":
                raise ProviderError("Computer action pending review")
            return dict(model=final.get("model"),tier=final.get("service_tier"),name="computer",
                        next_call=(final["id"],call["call_id"],(tin or 0)+(tout or 0)),
                        arguments={"actions":call["actions"]},ready_ms=first,total_ms=ready,
                        input_tokens=tin,output_tokens=tout)
        if call["name"] not in [f["name"] for f in tools]:
            raise ProviderError("Unknown tool")
        args = json.loads(call["arguments"])
        if not isinstance(args, dict):
            raise ProviderError("Invalid arguments")
        return dict(model=final.get("model"), tier=final.get("service_tier"), name=call["name"],
                    arguments=args, first_arg_ms=arg_start, ready_ms=first, total_ms=ready,
                    input_tokens=tin, output_tokens=tout)


async def select(api, route, state, choices, rules, socket=None):
    if route == "decisions":
        return await api.decide(state, choices, rules)
    tool = fn("select_action", {"action": {"type": "string", "enum": list(choices)}},
              "Choose exactly one current action.")
    prompt = rules + "\n" + "\n".join(f"{k}: {v}" for k, v in choices.items())
    data = await api.function(route, state, [tool], prompt, socket=socket)
    if set(data["arguments"]) != {"action"} or data["arguments"]["action"] not in choices:
        raise ProviderError("Invalid action")
    return data


def safe_error(err):
    if isinstance(err, ProviderError):
        return str(err)
    if isinstance(err, RuntimeError) and str(err).startswith(("No valid OpenAI", "Shared safety", "Choose live")):
        return str(err)
    return type(err).__name__


if __name__ == "__main__":
    print("Route | calls | with usage | estimate USD | reserved USD")
    for row in totals():
        print(*row)
