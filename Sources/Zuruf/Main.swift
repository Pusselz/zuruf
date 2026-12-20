import WinSDK
import Foundation
import CZurufNative

let usage = """
Zuruf – eigener Computer-Use-Agent für Windows

  Zuruf app     [Modell-Optionen]          Tastenkürzel (Standard Strg+Alt+Leertaste) öffnet das Eingabefeld
  Zuruf run     --task TEXT [Modell-Optionen]   eine Aufgabe sofort ausführen (ohne Eingabefeld)
  Zuruf host    --task TEXT [Modell-Optionen]   wie run, aber Agent in eigenem Prozess über Named Pipe
                   (--stop-after-ms N sendet nach N ms "stop")
  Zuruf capture [--n 20] [--width 1280] [--out bild.jpg]   Aufnahme messen
  Zuruf video   [--seconds 5] [--fps 30] [--width 1280] [--kbps 4000] [--out datei.h264]
                   GPU-Umwandlung + Hardware-H.264 messen (nur lokal)

Modell-Optionen:
  --backend openai    Zuruf Live: über Zuruf.cmd starten (Bildschirmübertragung an Modellanbieter)
  --backend mock --script DATEI [--var NAME=WERT ...]
  --mock-first-token-ms 300   simulierte Wartezeit bis zum ersten Token
  --mock-cps 400              simulierte Ausgabegeschwindigkeit (Zeichen/s)
  --mock-crlf                 Windows-Zeilenenden (CRLF) streamen
  --mock-fail-connect N       (Test) die ersten N Anfragen scheitern vor dem ersten Text
  --mock-fail-midstream N     (Test) danach N Anfragen brechen nach der ersten Zeile ab
Weitere Optionen:
  --monitor 0          0 = Hauptmonitor; die anderen gehen als Vorschaubilder mit, das Modell wechselt mit "monitor N"
  --preview-width 320  Breite der Vorschaubilder (0 = keine)
  --fake-screens 1920x1080,1280x1024   (Test) erzeugte Bilder statt Bildschirm, nichts wird aufgenommen
  --fake-change MS:X,Y,W,H  (Test) nach MS ms erscheint ein weißer Block im erzeugten Bild
  --dry-input          (Test) alle Prüfungen laufen, aber keine Eingabe geht an Windows
  --agent-cursor       meldet Mausziele vorab (ZURUF_POINTER) und wartet, bis der Agenten-Cursor dort ist
  --no-indicator       keine eigene Statusleiste (Zuruf Live zeigt sie selbst)
  --live-guard         vor Klicks/Tasten und lokalen Rückfragen Zuruf Live fragen (ZURUF_GUARD, Freigabe-Karte)
  --guard-type         mit --live-guard: auch vor dem Tippen fragen (Sprach-Sperre, solange der Nutzer spricht)
  --ui-pids 123,456    Prozesse der eigenen Fenster von Zuruf Live (Insel, Overlay): Eingaben dort unterbrechen nie
  --width 1280         Bildbreite für das Modell
  --auto-confirm yes|no  Bestätigungen automatisch beantworten (nur für Tests)
  --no-user-interrupt  eigene Maus/Tastatur unterbricht nicht (nur doppeltes Esc)
  --only-window TITEL  Eingaben nur in das Fenster mit genau diesem Titel
  --mouse smooth|fast  Maus gleitet (Standard, --mouse-ms 80) oder springt (überschreibt die Einstellung)
  --settings DATEI     Einstellungen (Tastenkürzel, Maus) aus dieser Datei (Standard: %LOCALAPPDATA%/Zuruf/settings.json)
  --review-delay-ms N  simuliert eine langsamere Prüfung vor jeder Aktion
  --store-dir ORDNER   Aufgaben-Speicher in diesem Ordner (Standard: %LOCALAPPDATA%/Zuruf/tasks/account-…)
  --no-store           ohne Aufgaben-Speicher
  --overlay-shot DATEI (Test) beim Öffnen ein Bild nur vom Eingabefeld speichern (BMP)
  Zuruf tasks [--store-dir ORDNER]   gespeicherte Aufgaben und Notizen anzeigen
  Zuruf import --file DATEI [--store-dir ORDNER]   Aufgaben aus eigener JSON-Datei übernehmen

Test-Helfer:
  Zuruf target --log DATEI [--move-after MS]   Testfenster mit Textfeld und Knopf
  Zuruf sendkeys [--delay MS] TASTE ...         Tasten wie ein fremdes Programm senden
  Zuruf selftest                                Offline-Tests (Parser, Zeilenenden, Freigaben)
"""

struct Args {
    var command = "app"
    var opts: [String: String] = [:]
    var vars: [String: String] = [:]
    var flags: Set<String> = []
    var rest: [String] = []

    init(_ argv: [String]) {
        var it = argv.dropFirst().makeIterator()
        var first = true
        while let a = it.next() {
            if a.hasPrefix("--") {
                let k = String(a.dropFirst(2))
                if ["no-user-interrupt", "help", "no-hooks", "dry-input", "mock-crlf", "no-store", "raw", "print-pipe", "test-bad-token", "agent-cursor", "no-indicator", "live-guard", "guard-type"].contains(k) { flags.insert(k); continue }
                guard let v = it.next() else { flags.insert(k); continue }
                if k == "var", let eq = v.firstIndex(of: "=") { vars[String(v[..<eq])] = String(v[v.index(after: eq)...]) }
                else { opts[k] = v }
            } else if first { command = a } else { rest.append(a) }
            first = false
        }
    }
    func int(_ k: String, _ d: Int) -> Int { opts[k].flatMap(Int.init) ?? d }
}

@main
struct ZurufMain {
    static func main() {
        SetConsoleOutputCP(65001)
        // Physical pixels everywhere: capture, cursor and SendInput use the same coordinates.
        SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT(bitPattern: -4))
        ff_timer_begin()
        defer { ff_timer_end() }
        let args = Args(CommandLine.arguments)
        if args.flags.contains("help") { say(usage); return }
        let code: Int32
        switch args.command {
        case "target": code = TestTarget.run(args)
        case "selftest": code = Selftest.run()
        case "tasks": code = listTasks(args)
        case "import": code = importTasks(args)
        case "checkacl":
            // Read-only: who besides you may write into this folder?
            guard let p = args.rest.first else { say("Pfad fehlt"); ff_timer_end(); exit(1) }
            do {
                if let f = try FolderSecurity.foreignWriters(path: p) { say("FREMD: \(f)"); code = 3 }
                else { say("OK: nur du, SYSTEM und Administratoren dürfen schreiben"); code = 0 }
            } catch { say("\(error)"); code = 4 }
        case "sendkeys": code = sendKeysAsOtherProgram(args)
        case "capture": code = captureBenchmark(args)
        case "video": code = videoBenchmark(args)
        case "run", "app": code = runAgent(args, interactive: args.command == "app")
        case "host": code = runHost(args)
        case "agent": code = runAgentProcess(args)
        default: say(usage); code = 1
        }
        ff_timer_end()
        exit(code)
    }
}

func makeBackend(_ args: Args) throws -> ModelBackend {
    switch args.opts["backend"] ?? "mock" {
    case "openai": return try OpenAIBackend(args)
    case "mock":
        guard let s = args.opts["script"] else { throw InputError(description: "--script fehlt für --backend mock") }
        let m = try MockBackend(scriptPath: s, vars: args.vars, firstTokenMs: args.int("mock-first-token-ms", 300),
                                charsPerSecond: args.int("mock-cps", 400))
        m.crlf = args.flags.contains("mock-crlf")
        m.failConnect = args.int("mock-fail-connect", 0)
        m.failMidstream = args.int("mock-fail-midstream", 0)
        return m
    case let other:
        throw InputError(description: "Backend '\(other)' ist noch nicht eingebaut")
    }
}

func runAgent(_ args: Args, interactive: Bool, control: AgentControl? = nil) -> Int32 {
    let log = RunLog(prefix: control != nil ? "agent" : interactive ? "app" : "run",
                     privateRun: args.opts["backend"] == "openai" && args.opts["target-profile"] == "window")
    let backend: ModelBackend
    let screens: ScreenSet
    let capture: ScreenSource
    var startMonitor = args.int("monitor", 0)
    do {
        backend = try makeBackend(args)
        // --fake-screens 1920x1080,1280x1024: generated pictures, nothing is read from the screen (tests).
        screens = try args.opts["fake-screens"].map { try FakeScreens(spec: $0, change: args.opts["fake-change"]) } ?? WindowsScreens()
        if let live = backend as? OpenAIBackend {
            guard let index = live.monitorIndex(screens.monitors) else { throw InputError(description: "Zielfenster außerhalb der Monitore") }
            startMonitor = index
        }
        capture = try screens.open(startMonitor)
    } catch {
        say("Start fehlgeschlagen: \(error)")
        return 4
    }
    var cfg = AgentConfig()
    cfg.imageMaxWidth = args.int("width", 1280)
    if let a = args.opts["auto-confirm"] { cfg.autoConfirm = (a == "yes") }
    cfg.onlyWindowTitle = args.opts["only-window"]
    InterruptMonitor.shared.interruptOnUserInput = !args.flags.contains("no-user-interrupt")
    let settingsPath = args.opts["settings"] ?? Settings.defaultPath()
    var settings = Settings.load(settingsPath)
    guard case .success(var hotkey) = Hotkey.parse(settings.hotkey) else { say("Tastenkürzel ungültig"); return 4 }
    InterruptMonitor.shared.hotkey.set(hotkey)
    Safety.setReservedHotkey(hotkey.combo)

    let ui = UI.shared
    ui.create()
    if !args.flags.contains("no-hooks") { InterruptMonitor.shared.install() }  // --no-hooks: only for measurements
    let guardian = Guardian(log: log)
    guardian.simulatedDelayMs = args.int("review-delay-ms", 0)
    // Mouse like Skydive: animated by default, "fast" jumps. --mouse overrides the settings file.
    func applyMouse(_ mode: String) { InputExecutor.smoothMs = mode == "fast" ? 0 : args.int("mouse-ms", 80) }
    applyMouse(args.opts["mouse"] ?? settings.mouse)
    cfg.previewMaxWidth = args.int("preview-width", 320)
    cfg.dryInput = args.flags.contains("dry-input")
    cfg.agentCursor = args.flags.contains("agent-cursor")
    cfg.indicator = !args.flags.contains("no-indicator")
    cfg.liveGuard = args.flags.contains("live-guard")
    cfg.guardType = cfg.liveGuard && args.flags.contains("guard-type")
    // The approval answer comes over the live client's pipe: only Zuruf Live desktop.
    if cfg.liveGuard && (backend as? OpenAIBackend)?.mode != "desktop" {
        say("Start fehlgeschlagen: --live-guard nur mit --backend openai --target-profile desktop")
        return 4
    }
    if cfg.agentCursor { InputExecutor.smoothMs = 0 }   // der Agenten-Cursor gleitet, der echte springt
    if backend is OpenAIBackend {
        cfg.previewMaxWidth = 0
        cfg.modelRetryDelaysMs = [] // The live client owns retries and verifies their effects.
        // Desktop work goes on until the model is done (Skydive keeps trying).
        cfg.maxTurns = args.opts["target-profile"] == "desktop" ? 120 : 18
        cfg.followForeground = args.opts["target-profile"] == "desktop" && args.opts["fake-screens"] == nil
        // Desktop: your input interrupts only while input runs; during the model wait it only makes the step stale.
        InterruptMonitor.shared.softIdle = args.opts["target-profile"] == "desktop"
    }
    // --ui-pids 123,456: Zuruf Live's own windows (island, overlay); input there never interrupts.
    let uiPids = (args.opts["ui-pids"] ?? "").split(separator: ",").compactMap { DWORD($0.trimmingCharacters(in: .whitespaces)) }
    InterruptMonitor.shared.uiPids.set(Set(uiPids.filter { $0 != 0 && $0 != GetCurrentProcessId() }))
    let agent = Agent(backend: backend, screens: screens, capture: capture, monitor: startMonitor, config: cfg, log: log, guardian: guardian)
    let storeOff = args.flags.contains("no-store")
    let storeBox = Locked<TaskStore?>(nil)
    /// Opens the task store if it is not open yet (again on "F5" in the overlay).
    func openStoreOnce() throws -> TaskStore {
        if storeOff { throw InputError(description: "Speicher ist ausgeschaltet (--no-store)") }
        if let s = storeBox.get() { return s }
        let s = try openStore(args)
        storeBox.set(s)
        agent.memory = s
        say("Aufgaben-Speicher: \(s.folder.path)")
        return s
    }
    if !storeOff {
        do { _ = try openStoreOnce() } catch { say("\(error) – Zuruf läuft ohne Speicher.") }
    }
    let busy = Locked(false)
    let runningText = Locked<String?>(nil)
    let lastOutcome = Locked<Outcome?>(nil)
    ui.loadHistory = { try openStoreOnce().history() }
    ui.runningTask = { runningText.get() }
    ui.onCancel = { InterruptMonitor.shared.requestStop(.userStop) }
    let modelFailure = Locked<ModelFailure?>(nil)
    ui.modelFailure = { modelFailure.get() }
    ui.overlayShotPath = args.opts["overlay-shot"]   // test option: picture of the overlay only

    func start(_ task: String) {
        guard !busy.get() else { say("Läuft schon – erst abbrechen (Esc Esc)."); control?.send(["event": "error", "text": "läuft schon"]); return }
        busy.set(true)
        modelFailure.set(nil)
        runningText.set(task)
        control?.send(["event": "started"])
        Thread {
            if let st = storeBox.get() {
                agent.taskId = st.beginTask(prompt: task, backend: backend.name)
                let id = agent.taskId
                agent.activitySink = { st.recordActivity(taskId: id, kind: $0, value: $1) }
            }
            let o = agent.run(task: task)
            if let st = storeBox.get() {
                st.finishTask(agent.taskId, outcome: o, stats: agent.lastStats)
                st.setMeta(agent.taskId, "log", log.url.path)
            }
            lastOutcome.set(o)
            // Model not reachable: the input field offers "Erneut versuchen" for this task.
            if let e = agent.lastModelError {
                modelFailure.set(ModelFailure(task: task, message: e))
                say("Modell nicht erreichbar – im Eingabefeld: Enter = erneut versuchen")
            }
            runningText.set(nil)
            PostMessageW(UI.shared.overlay, WM_APP_REFRESH, 0, 0)
            control?.send(["event": "done", "exit": Int(o.exitCode), "result": "\(o)"])
            say("Ergebnis: \(o)")
            if !log.privateRun { say("Protokoll: \(log.url.path)") }
            let status = o.exitCode == 0 ? "" : "Zuruf: \(o)"
            UI.shared.setStatus(status)
            // Free at once, so "Erneut versuchen" works right away; the error text stays 2.5 s.
            busy.set(false)
            PostMessageW(UI.shared.indicator, WM_APP_DONE, 0, 0)
            if o.exitCode != 0 && !UI.shared.quitWhenDone {
                Sleep(2500)
                if UI.shared.statusText.get() == status { UI.shared.setStatus("") }
            }
        }.start()
    }

    if interactive {
        if !hotkey.register(id: HOTKEY_ID) {
            say("Tastenkürzel \(hotkey.display) ist belegt (\(lastErrorText())).")
            return 4
        }
        // While a task runs, Enter in the overlay sends a new instruction to that task.
        ui.onSubmit = { busy.get() ? agent.addInstruction($0) : start($0) }
        ui.onRetry = { start($0) }
        ui.currentSettings = { settings }
        // Runs on the main thread (hotkeys belong to this thread's message queue).
        ui.onSaveSettings = { raw, fast in
            let new: Hotkey
            switch Hotkey.parse(raw) {
            case .failure(let e): return (false, "\(e)")
            case .success(let h): new = h
            }
            if new.combo != hotkey.combo {
                // Test first with a second id, so the old shortcut stays if the new one is in use.
                guard new.register(id: HOTKEY_ID + 1) else { return (false, "\(new.display) ist belegt") }
                UnregisterHotKey(nil, HOTKEY_ID + 1)
                UnregisterHotKey(nil, HOTKEY_ID)
                if !new.register(id: HOTKEY_ID) {
                    _ = hotkey.register(id: HOTKEY_ID)
                    return (false, "\(new.display) ist belegt")
                }
                hotkey = new
                InterruptMonitor.shared.hotkey.set(new)
                Safety.setReservedHotkey(new.combo)
            }
            settings = Settings(hotkey: new.combo, mouse: fast ? "fast" : "smooth")
            applyMouse(settings.mouse)
            do { try settings.save(settingsPath) } catch { return (false, "Speichern fehlgeschlagen: \(error)") }
            return (true, "\(new.display), Maus \(fast ? "schnell" : "animiert")")
        }
        say("Einstellungen: \(settingsPath)")
        say("Zuruf bereit. \(hotkey.display) = Eingabefeld, Esc Esc = Abbruch, Strg+C hier = Beenden. Maus: \(InputExecutor.smoothMs == 0 ? "schnell" : "animiert")")
    } else if let control {
        // Tasks come from the host process over the pipe.
        control.startReader(mainThread: GetCurrentThreadId(), isBusy: { busy.get() }, onTask: { start($0) })
        control.send(["event": "ready"])
    } else {
        guard let task = args.opts["task"] else { say("--task fehlt"); return 1 }
        ui.quitWhenDone = true
        start(task)
    }

    var msg = MSG()
    while GetMessageW(&msg, nil, 0, 0) {
        if ui.preTranslate(&msg) { continue }
        TranslateMessage(&msg)
        DispatchMessageW(&msg)
    }
    return lastOutcome.get()?.exitCode ?? 0
}

func openStore(_ args: Args) throws -> TaskStore {
    if let d = args.opts["store-dir"] { return try TaskStore(folder: URL(fileURLWithPath: d)) }
    return try TaskStore()
}

func listTasks(_ args: Args) -> Int32 {
    do {
        let st = try openStore(args)
        say("Speicher: \(st.folder.path)")
        for l in st.listing() { say(l) }
        if args.flags.contains("raw") || args.opts["raw"] != nil, let b = st.rawPromptBytes(1) {
            say("Rohdaten Aufgabe #1 (verschlüsselt, erste 32 Bytes): " + b.prefix(32).map { String(format: "%02x", $0) }.joined())
        }
        return 0
    } catch {
        say("\(error)")
        return 4
    }
}

/// Checks the whole file first, then writes in one transaction.
func importTasks(_ args: Args) -> Int32 {
    guard let file = args.opts["file"] else { say("--file fehlt"); return 1 }
    guard let data = FileManager.default.contents(atPath: file) else { say("Import abgelehnt: Datei nicht lesbar: \(file)"); return 2 }
    let bytes = [UInt8](data)
    let tasks: [ImportedTask]
    switch TaskImport.parse(bytes, now: ISO8601DateFormatter().string(from: Date())) {
    case .failure(let e): say("Import abgelehnt: \(e)"); return 2
    case .success(let t): tasks = t
    }
    do {
        let st = try openStore(args)
        let (n, notes) = try st.importTasks(tasks, fingerprint: TaskImport.fingerprint(bytes),
                                            source: URL(fileURLWithPath: file).lastPathComponent)
        say("Importiert: \(n) Aufgaben, \(notes) Notizen → \(st.folder.path)")
        return 0
    } catch {
        say("Import abgelehnt: \(error)")
        return 2
    }
}

func captureBenchmark(_ args: Args) -> Int32 {
    do {
        let t0 = Clock.now()
        let cap = try ScreenCapture(monitor: args.int("monitor", 0))
        say("Aufnahme gestartet in \(fmt(Clock.since(t0))) ms, Monitor \(cap.rect)")
        let n = args.int("n", 20), w = args.int("width", 1280), q = args.int("quality", 70)
        var tot: [Double] = [], copy: [Double] = [], scale: [Double] = [], enc: [Double] = [], kb: [Int] = []
        var thumbs: [Double] = []
        for i in 0..<n {
            // Force a fresh CPU copy each time: wait for a new frame if the screen changes,
            // otherwise the cached frame is reused (copy 0 ms).
            let f = try cap.jpeg(maxWidth: w, quality: q)
            tot.append(f.totalMs); copy.append(f.copyMs); scale.append(f.scaleMs); enc.append(f.encodeMs); kb.append(f.jpeg.count / 1024)
            let tt = Clock.now(); _ = try cap.thumb(); thumbs.append(Clock.since(tt))
            if i == 0, let out = args.opts["out"] {
                try Data(f.jpeg).write(to: URL(fileURLWithPath: out))
                say("Bild gespeichert: \(out) (\(f.width)x\(f.height), Quelle \(f.frameId))")
            }
            Sleep(30)
        }
        func med(_ a: [Double]) -> String { fmt(a.sorted()[a.count / 2], 2) }
        say("Median über \(n) Bilder: gesamt \(med(tot)) ms | GPU->CPU \(med(copy)) | Skalierung \(med(scale)) | JPEG \(med(enc)) | Vorschaubild \(med(thumbs)) | Größe \(kb.sorted()[kb.count / 2]) KB")
        say("Bilder vom System seit Start: \(cap.frameId)")
        return 0
    } catch {
        say("Fehler: \(error)")
        return 4
    }
}

/// Video path measurement: GPU scale + NV12 + hardware H.264, local only.
func videoBenchmark(_ args: Args) -> Int32 {
    do {
        let cap = try ScreenCapture(monitor: args.int("monitor", 0))
        var st = ff_video_stats()
        let out = args.opts["out"]
        let r = ff_video_benchmark(Int32(args.int("width", 1280)), Int32(args.int("fps", 30)), Int32(args.int("seconds", 5)),
                                   Int32(args.int("kbps", 4000)), out, &st)
        let name = withUnsafeBytes(of: st.encoder_name) { String(decoding: $0.prefix { $0 != 0 }, as: UTF8.self) }
        guard r == 0 else { say("Video-Messung fehlgeschlagen: \(String(cString: ff_last_error())) (\(r))"); return 4 }
        _ = cap
        let secs = st.wall_ms / 1000
        say("Encoder: \(name)")
        say("Bild \(st.width)x\(st.height): \(st.frames_in) Bilder hinein, \(st.frames_out) heraus, \(st.frames_dropped) ausgelassen, \(st.keyframes) Schlüsselbilder")
        say("GPU-Umwandlung (Skalierung + NV12) Median \(fmt(st.convert_ms_median, 2)) ms | Encoder Median \(fmt(st.encode_ms_median, 2)) ms, max \(fmt(st.encode_ms_max, 2)) ms | erstes Paket nach \(fmt(st.first_output_ms)) ms")
        say("Datenrate \(fmt(Double(st.bytes) * 8 / 1000 / max(secs, 0.001))) kbit/s, \(st.bytes / 1024) KB in \(fmt(secs, 2)) s")
        if let out { say("H.264-Datei: \(out)") }
        return 0
    } catch {
        say("Fehler: \(error)")
        return 4
    }
}

/// Sends keys WITHOUT the Zuruf marker, like another program or a person would.
func sendKeysAsOtherProgram(_ args: Args) -> Int32 {
    func key(_ vk: Int32, up: Bool, unicode: UInt16 = 0) -> INPUT {
        var i = INPUT()
        i.type = DWORD(INPUT_KEYBOARD)
        i.ki.wVk = WORD(vk)
        i.ki.wScan = unicode
        i.ki.dwFlags = (up ? DWORD(KEYEVENTF_KEYUP) : 0) | (unicode != 0 ? DWORD(KEYEVENTF_UNICODE) : 0)
        return i  // dwExtraInfo = 0: looks like input from someone else
    }
    func send(_ a: [INPUT]) {
        var arr = a
        _ = arr.withUnsafeMutableBufferPointer { SendInput(UINT($0.count), $0.baseAddress, Int32(MemoryLayout<INPUT>.size)) }
    }
    Sleep(DWORD(args.int("delay", 0)))
    for k in args.rest {
        // "ctrl+alt+space" = chord, "esc" = single key
        let names = k.lowercased().split(separator: "+").map(String.init)
        let vks = names.compactMap(KeyMap.vk)
        guard vks.count == names.count else { say("unbekannte Taste \(k)"); return 1 }
        send(vks.map { key($0, up: false) } + vks.reversed().map { key($0, up: true) })
        Sleep(DWORD(args.int("gap", 120)))
    }
    if let t = args.opts["text"] {
        send(t.utf16.flatMap { [key(0, up: false, unicode: $0), key(0, up: true, unicode: $0)] })
    }
    return 0
}
