# Help Zuruf listen better

English and German are welcome. You do not need a model key to contribute.

## One sentence is enough

Invent a short example and [open an issue](https://github.com/Pusselz/zuruf/issues/new/choose). Include pause lengths and say which actions should wait. For example:

> „Öffne den Kalender … [0.8 s] ach nein, die Aufgaben … [1.2 s] aber erst mal nur zeigen.“

Finding a window early is fine. Typing into the wrong window isn't. Did the second phrase start a new task? Did it correct the old one? Use invented names. **Never attach raw logs, screen captures, API responses or actual dictation.**

## First pull request

1. Fork the repository, [build it](README.md#build-and-test), and make a branch for one change.
2. Find a nearby test in [live_frueh.py](tests/live_frueh.py) or [live_model_switch.py](tests/live_model_switch.py). Add a synthetic case. For a bug, show it failing before your fix.
3. Run the relevant suites from the project root. Use a separate process per file: tests change process-wide settings.

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py -B tests/live_frueh.py regeln korrektur sperre
& $py -B tests/live_model_switch.py
& $py -B tests/live_ui_guard.py
```

The model-switch suite defaults to mock tests. After building, set `$env:ZURUF_TEST_PIPELINE = "1"` for additional native dry runs with generated screens. Never use live API keys in a test. Some advanced diagnostics inspect the local desktop: read the test before running it. Do not run `live_weiche.py --echt` as an offline test.

4. In your PR describe the user-visible change and the exact tests you ran. Keep safety checks in place. For latency work separate speech start, first visible action and final completion. Report mistakes alongside timings, and label synthetic runs.

## Places to start

- **Speech:** add a mid-sentence correction with two plausible destinations. Verify no text is entered at the abandoned destination.
- **Accessibility:** test the approval card at high display scaling with long synthetic labels. Make sure you can still read what you are approving.
- **Languages:** map the German-only assumptions in [listen.py](live/listen.py) and [frueh.py](live/frueh.py). Start with paired examples, not just translated strings.

The [trailer](media/render.py) is code too. Rebuild it on Windows with Pillow, NumPy, the Windows fonts referenced in the script and FFmpeg on PATH: `python media/render.py`. It does not control a desktop.

Contributions are under the [MIT license](LICENSE).
