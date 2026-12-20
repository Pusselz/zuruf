"""Sitzungsgedächtnis: alles, was du sagst und was Zuruf tut, für den ganzen Tag.

Bei einer neuen Verbindung bekommt das Modell Kontext aus dem bisherigen Tagesverlauf.
Gespeichert wird nur Text (keine Bilder) unter %LOCALAPPDATA%\\Zuruf\\sitzungen.
"""
import json
import os
import threading
import time
from pathlib import Path

ROOT = Path(os.environ.get("ZURUF_SESSION_DIR") or
            Path(os.environ.get("LOCALAPPDATA", ".")) / "Zuruf" / "sitzungen")
WHO = {"user": "Nutzer", "agent": "Zuruf", "event": "Hinweis"}


class Memory:
    def __init__(self, root=ROOT, day=None):
        self.lock = threading.Lock()
        self.path = Path(root) / ((day or time.strftime("%Y-%m-%d")) + ".jsonl")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.entries = []
        if self.path.is_file():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and e.get("kind") in WHO and isinstance(e.get("text"), str):
                    self.entries.append(e)

    def add(self, kind, text):
        text = " ".join(str(text).split())[:2000]
        if kind not in WHO or not text:
            return
        e = {"t": time.strftime("%H:%M:%S"), "kind": kind, "text": text}
        with self.lock:
            self.entries.append(e)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")

    def context(self, max_chars=9000):
        """Newest entries that fit, oldest first."""
        lines, size = [], 0
        with self.lock:
            for e in reversed(self.entries):
                line = f"{e['t'][:5]} {WHO[e['kind']]}: {e['text']}"
                if size + len(line) > max_chars:
                    break
                lines.append(line)
                size += len(line) + 1
        return "\n".join(reversed(lines))
