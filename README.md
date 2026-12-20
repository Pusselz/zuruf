[![Zuruf — Change your mind. Mid-sentence.](media/cover.png)](https://github.com/Pusselz/zuruf/raw/refs/heads/main/media/launch.mp4)

# Zuruf

**A voice-controlled Windows desktop agent.** An independent, open-source alternative to [OpenAI Skydive](https://openai.com/index/meet-skydive/). Experimental, German-first, MIT-licensed. Bring your own API keys.

[**Watch the 16-second trailer**](https://github.com/Pusselz/zuruf/raw/refs/heads/main/media/launch.mp4) · [Run offline tests](#build-and-test) · [Pick a first contribution](CONTRIBUTING.md) · [Deutsch](DE.md)

> “Öffne den Kalender … ach nein, zeig mir erst die Aufgaben.”
>
> *Open the calendar … actually, show me my tasks first.*

Zuruf can begin navigating from a partial transcript. When you change your mind, new words steer the next step of the running task. You don't have to cancel, wait for a reply and start over. A correction **cannot undo** a click the computer already made.

The tricky part is deciding **when to act and when to wait**. Starting early makes sense for finding a window. It doesn't make sense for typing half a dictation. [Follow that decision in the code](live/frueh.py) or [try a correction test](tests/live_frueh.py).

The trailer is an [animation made with code](media/render.py), not a screen recording or latency benchmark. The captions are in English; the current interface and speech logic are built around German. Desktop models receive still frames, not a continuous video feed. This is not an OpenAI product or a claim of feature or speed parity.

<details>
<summary>See the actual Windows panel (German UI, simulated conversation)</summary>

<img src="media/panel.png" width="420" alt="Zuruf conversation at the right screen edge. The user changes the recipient and Zuruf asks before sending.">

</details>

## Build and test

Windows x64, PowerShell 7, Git, Python 3.10–3.12, [Swift for Windows](https://www.swift.org/install/windows/) with its runtime and SDK, Visual Studio 2022 with Desktop development with C++ and a Windows SDK. Make sure `swiftc` is on PATH and `SDKROOT` points to the Swift Windows SDK. Use a normal, non-admin shell.

```powershell
git clone https://github.com/Pusselz/zuruf.git
cd zuruf
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\build.ps1
.\build\Zuruf.exe selftest
```

**No API key or microphone needed** for the self-test. To test partial speech, corrections and approval gates with scripted inputs:

```powershell
.\.venv\Scripts\python.exe -B tests/live_frueh.py regeln korrektur sperre
```

## Use it on a test desktop

**The agent controls your real mouse and keyboard.** Use an isolated Windows account or VM with dummy data. Close sensitive windows. Keep **Sicher** (the default protection mode) on. Guardrails are fallible, not a sandbox. Read the [data and safety notes](SECURITY.md) before connecting a provider.

1. Run `.\Zuruf.cmd`. Hover over the black panel at the screen edge.
2. Copy an OpenAI API key, click the key icon, then clear your clipboard and clipboard history. The key is stored in Windows Credential Manager as `Zuruf/OpenAI`.
3. Type a request or tap **Ctrl + left Alt** together to start listening. Try *„Zeig mir, wo ich die Schriftgröße ändern kann.“* in a blank editor. Tap again to stop listening. **Turning off the microphone does not stop a running task.**
4. **Esc twice** stops the task. For a pending approval, **Esc** rejects it; **Ctrl + Alt + Enter** approves. Check the target first.

In **Settings → Modell**, switch between **Terra** (default), other OpenAI options and **Gemini 4 Live** (experimental). Changes apply to the next task. For Gemini, add a Windows **Generic Credential** named `Zuruf/Google` with a non-sensitive username and your Google API key as the password. The panel still needs the OpenAI key, and voice transcription still uses OpenAI.

Model availability depends on your account. The client is open source; the hosted models are not included. API use can cost money, including while listening. **There is no built-in spending cap.**

## Where to hack

| If you care about… | Start here |
| --- | --- |
| Reaction time and mid-sentence corrections | [Audio stream](live/listen.py) → [early start](live/frueh.py) → [task loop](live/desktop.py) |
| Getting a click right, or refusing one | [Approval rules](live/guard.py) · [Swift input checks](Sources/Zuruf/Guardian.swift) |
| The panel and cursor | [Island](live/ui/Island.qml) · [Overlay](live/ui/Overlay.qml) |
| Native capture and input | [Swift](Sources/Zuruf) · [C++](native/ZurufNative.cpp) |
| Model backends | [OpenAI](live/openai_live.py) · [Gemini Live](live/gemini_live.py) |

**Help us find the pauses that fool it.** A short, invented sentence that starts too early, splits in the wrong place or misses a correction is a useful contribution. [Here's how to turn one into a test.](CONTRIBUTING.md)

[MIT](LICENSE) applies to this project's code. Dependencies and API services have their own licenses and terms.
