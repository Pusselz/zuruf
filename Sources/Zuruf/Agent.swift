import WinSDK
import Foundation

struct AgentConfig {
    var maxTurns = 25
    var imageMaxWidth = 1280
    var jpegQuality = 70
    /// Mean gray difference (0-255) around the target point that makes a command stale.
    var staleThreshold = 12.0
    /// nil = ask the user; true/false = answer automatically (tests).
    var autoConfirm: Bool? = nil
    /// Wait for a new screen frame after the last action (max ms).
    var settleMs = 400
    /// If set: input only into the window with exactly this title (tests, experiments).
    var onlyWindowTitle: String? = nil
    /// Waiting times before new tries after a model connection error (empty = no retry).
    var modelRetryDelaysMs = [300, 1000]
    /// Width of the preview pictures of the other monitors (0 = no previews).
    var previewMaxWidth = 320
    /// Test (--dry-input): all checks run, but no input is sent; the agent only logs it.
    var dryInput = false
    /// Desktop: each picture shows the monitor of the active window.
    var followForeground = false
    /// Zuruf Live draws an agent cursor: announce each pointer target and wait for its glide.
    var agentCursor = false
    /// Own status bar at the top (off when the live client draws its own).
    var indicator = true
    /// Zuruf Live entscheidet vor Klicks/Tasten und lokalen Rückfragen (ZURUF_GUARD, Freigabe-Karte).
    var liveGuard = false
    var guardType = false   // also ask the live client before `type` (speech lock while the user still talks)
}

/// Local memory of earlier tasks and notes (the task store implements it).
protocol TaskMemory: AnyObject {
    func memoryText(maxBytes: Int) -> String
    func addNote(_ text: String, taskId: Int64)
}

func windowTitle(_ h: HWND?) -> String {
    guard let h = h else { return "" }
    var buf = [WCHAR](repeating: 0, count: 512)
    let n = GetWindowTextW(h, &buf, Int32(buf.count))
    return String(decoding: buf[0..<Int(max(0, n))], as: UTF16.self)
}

/// Top-level window under a screen point.
func rootWindow(at p: (Int, Int)) -> HWND? {
    GetAncestor(WindowFromPoint(POINT(x: Int32(p.0), y: Int32(p.1))), UINT(GA_ROOT))
}

/// Keyboard layout of the thread that owns a window.
func keyboardLayout(of h: HWND?) -> UInt {
    guard let h = h else { return 0 }
    let tid = GetWindowThreadProcessId(h, nil)
    return UInt(bitPattern: Int(bitPattern: UnsafeRawPointer(GetKeyboardLayout(tid))))
}

enum Outcome: CustomStringConvertible {
    case finished(String)
    case aborted(InterruptReason)
    case declined(String)
    case blocked(String)
    case maxTurns
    case failed(String)

    var description: String {
        switch self {
        case let .finished(s): return "Fertig: \(s)"
        case let .aborted(r): return "Abgebrochen (\(r.rawValue))"
        case let .declined(s): return "Abgelehnt durch Nutzer: \(s)"
        case let .blocked(s): return "Blockiert: \(s)"
        case .maxTurns: return "Maximale Rundenzahl erreicht"
        case let .failed(s): return "Fehler: \(s)"
        }
    }

    var exitCode: Int32 {
        switch self {
        case .finished: return 0
        case .aborted: return 2
        case .declined: return 5
        case .blocked: return 6
        case .maxTurns: return 3
        case .failed: return 4
        }
    }

    var status: String {
        switch self {
        case .finished: return "finished"
        case .aborted: return "aborted"
        case .declined: return "declined"
        case .blocked: return "blocked"
        case .maxTurns: return "max_turns"
        case .failed: return "failed"
        }
    }
}

/// The loop: screen -> model -> line commands -> review -> checks -> SendInput -> next turn.
///
/// Phases of every command line (Skydive: begin / delta / ready / cancelled):
///   begin      first character of the line arrived
///   ready      line complete and parsed
///   done       input sent (or non-input command handled)
///   cancelled  not executed (unclear, stale, blocked, declined, interrupted, stream ended)
final class Agent {
    let backend: ModelBackend
    /// All monitors; `capture` is the one the model sees in full.
    let screens: ScreenSet
    private(set) var capture: ScreenSource
    private(set) var activeMonitor: Int
    /// Set when the last run ended because the model could not be reached (for "Erneut versuchen").
    private(set) var lastModelError: String? = nil
    let config: AgentConfig
    let log: RunLog
    let guardian: Guardian
    let monitor = InterruptMonitor.shared
    weak var memory: TaskMemory? = nil
    var taskId: Int64 = 0
    /// Receives per-turn metrics (name, ms), e.g. for the activity database.
    var activitySink: ((String, Double) -> Void)? = nil
    /// Metrics of the last run (for the task store).
    private(set) var lastStats: [String: Any] = [:]

    init(backend: ModelBackend, screens: ScreenSet, capture: ScreenSource, monitor: Int, config: AgentConfig, log: RunLog, guardian: Guardian) {
        self.backend = backend
        self.screens = screens
        self.capture = capture
        self.activeMonitor = monitor
        self.config = config
        self.log = log
        self.guardian = guardian
    }

    private enum TurnEnd { case next, outcome(Outcome) }

    private struct TurnCarry {
        var results: [CommandResult] = []
        var zoom: [ExtraImage] = []
        var checkLookahead: ((Thumb, Int) -> Bool)?
    }

    private var nextCommandId = 1
    /// Instructions the user typed while the task runs; taken by the next turn.
    private let instructions = Locked<[String]>([])
    func addInstruction(_ text: String) {
        instructions.update { $0.append(text) }
        log.event("instruction.added", ["text": text])
        say("Neue Anweisung: \(text)")
    }
    private var hasNewInstruction: Bool {
        // Auch eine Unterbrechungs-Zeile von Zuruf Live ({"interrupt": true}: der Nutzer spricht/korrigiert).
        !instructions.get().isEmpty || ((backend as? OpenAIBackend)?.pollInterrupt() ?? false)
    }
    private var turnsDone = 0
    private var actionsDone = 0
    /// Dieser Lauf hat SendInput aufgerufen (auch wenn es mittendrin scheiterte).
    private var inputSent = false
    /// Die letzte Runde endete mit settle: sie hat schon auf das neue Bild gewartet.
    private var turnEndedWithSettle = false
    /// Die letzte Runde hat mindestens eine echte Eingabe ausgeführt (kurze Mal-Wartezeit für Apps/Browser).
    private var lastTurnHadInput = false

    /// Modifikatoren am Laufende nur loslassen, wenn dieser Lauf selbst Eingaben gesendet hat. Ein Lauf ohne
    /// Eingabe (verworfener Vorlauf, nur Antwort) erzeugt keine Tastenereignisse – auch nicht für Tasten,
    /// die du gerade selbst hältst.
    static func releaseModifiersAtEnd(dryInput: Bool, inputSent: Bool) -> Bool { !dryInput && inputSent }

    func run(task: String) -> Outcome {
        monitor.arm()
        inputSent = false; turnEndedWithSettle = false; lastTurnHadInput = false
        defer {
            monitor.disarm()
            if Agent.releaseModifiersAtEnd(dryInput: config.dryInput, inputSent: inputSent) { InputExecutor.releaseModifiers() }
        }
        let tTask = Clock.now()
        nextCommandId = 1; turnsDone = 0; actionsDone = 0
        lastModelError = nil
        instructions.set([])
        let mem = memory?.memoryText(maxBytes: 7 * 1024 * 1024) ?? ""
        log.event("task.start", ["task": task, "backend": backend.name, "memory_bytes": mem.utf8.count])
        say("Aufgabe: \(task)  [Modell: \(backend.name)]")
        cuePos = nil; hotkeyAtStepEnd = nil
        var history: [String] = []
        var carry = TurnCarry()
        var outcome: Outcome = .maxTurns
        for turn in 0..<config.maxTurns {
            if config.indicator { UI.shared.setStatus("Zuruf arbeitet – Runde \(turn + 1)   ·   Esc Esc = Abbruch") }
            let newInstructions = instructions.update { v -> [String] in defer { v = [] }; return v }
            for t in newInstructions {
                history.append("Neue Anweisung vom Nutzer: \(t)")
                log.event("instruction.sent", ["turn": turn, "text": t])
            }
            // The user worked during the last model wait: picture only after ~0.7 s without input.
            if idleBeforeNextFrame {
                idleBeforeNextFrame = false
                if !waitUserIdle() {
                    if monitor.reason.get() == nil { monitor.trigger(.userInput, "Nutzer arbeitet weiter (\(Int(Agent.idleLimitMs / 1000)) s ohne Pause)") }
                    if let r = monitor.reason.get() { outcome = .aborted(r); break }
                }
                if let r = monitor.reason.get() { outcome = .aborted(r); break }
            }
            let (end, summary, nextCarry) = runTurn(task: task, turn: turn, history: history, carry: carry,
                                                    memory: turn == 0 ? mem : "", instructions: newInstructions)
            turnsDone += 1
            history.append(summary)
            carry = nextCarry
            if case let .outcome(o) = end { outcome = o; break }
            if let r = monitor.reason.get() { outcome = .aborted(r); break }
            // settle am Rundenende hat schon auf eine Änderung gewartet: nicht noch einmal bis zu 400 ms.
            // Nach echten Eingaben mindestens 55 ms warten, damit 120-Hz-Capture kein unbemaltes Vor-Klick-Bild schickt.
            if !turnEndedWithSettle {
                waitForNewFrame(timeoutMs: config.settleMs,
                                minMs: (lastTurnHadInput && !config.dryInput) ? 55.0 : 0.0)
            }
        }
        if case let .aborted(r) = outcome { logAbort(r) }
        lastStats = ["turns": turnsDone, "actions": actionsDone, "duration_ms": Clock.since(tTask)]
        // Always with the trigger of an interrupt (also when it ended the model wait).
        log.event("task.end", ["outcome": outcome.description, "turns": turnsDone, "actions": actionsDone, "input_sent": inputSent,
                               "reason": monitor.reason.get()?.rawValue ?? "", "detail": monitor.detail.get()])
        return outcome
    }

    /// Note for the model when a step was dropped because you used mouse or keyboard during the model wait.
    static let userBusyNote = "Nutzer hat Maus/Tastatur benutzt; Aktion nicht ausgeführt; neues Bild"
    /// Desktop: after a dropped step the next picture waits until no input for this long ...
    static let idleQuietMs = 700.0
    /// ... but at most this long (then the task ends as interrupted).
    static let idleLimitMs = 30_000.0
    private var idleBeforeNextFrame = false

    /// Waits until the user has not touched mouse or keyboard for idleQuietMs. false = still active after idleLimitMs
    /// (or stopped / new instruction).
    private func waitUserIdle() -> Bool {
        let t0 = Clock.now()
        while Clock.since(t0) < Agent.idleLimitMs {
            if monitor.reason.get() != nil { return false }
            if hasNewInstruction { return true }
            let last = monitor.activity.get().last
            if last == 0 || Clock.since(last) >= Agent.idleQuietMs {
                log.event("user.idle", ["wait_ms": Clock.since(t0)])
                return true
            }
            Sleep(20)
        }
        return false
    }

    /// Navigation/game keys and pure pointer moves stay protected by foreground/window/focus/title checks,
    /// but do not abort on pixel changes inside the same window (e.g. falling blocks in Tetris).
    static let dynamicNavKeys: Set<String> = ["left", "right", "up", "down", "pageup", "pagedown", "home", "end", "esc"]
    static func needsPixelFence(_ cmd: Command) -> Bool {
        switch cmd {
        case .move, .scroll: return false
        case let .press(k, _): return !dynamicNavKeys.contains(KeyMap.canonical(k) ?? k.lowercased())
        default: return true
        }
    }

    /// Hotkeys that open UI (Start, Run, search, Explorer, task switch, address bar, new tab/window, Task Manager):
    /// the next key waits until the foreground window or the focus has changed.
    static let uiOpeningCombos: Set<String> = Set(["win", "win+r", "win+s", "win+e", "alt+tab", "ctrl+l", "ctrl+t",
                                                    "ctrl+n", "ctrl+shift+esc"].compactMap(Safety.canonicalCombo))
    static func opensUI(_ cmd: Command) -> Bool {
        switch cmd {
        case let .press(k, 1): return uiOpeningCombos.contains(KeyMap.canonical(k) ?? k)
        case let .hotkey(keys): return uiOpeningCombos.contains(KeyMap.comboText(keys))
        default: return false
        }
    }
    /// Longest wait after such a hotkey.
    static let uiSettleMs = 800.0
    /// UI-opening hotkey that was the last key of a step: the next turn logs the foreground after it.
    private var hotkeyAtStepEnd: (fg: HWND?, sig: String, t: Int64, combo: String)? = nil

    /// Foreground window, focus/caret and title: changes when a hotkey opened something.
    private static func focusSignature(_ fg: HWND?) -> String {
        guard let fg else { return "" }
        var gti = GUITHREADINFO()
        gti.cbSize = DWORD(MemoryLayout<GUITHREADINFO>.size)
        let tid = GetWindowThreadProcessId(fg, nil)
        var sig = "\(UInt(bitPattern: fg))|\(windowTitle(fg))"
        if GetGUIThreadInfo(tid, &gti) {
            let r = gti.rcCaret
            sig += "|\(gti.hwndFocus.map { UInt(bitPattern: $0) } ?? 0)|\(gti.hwndCaret.map { UInt(bitPattern: $0) } ?? 0)|\(r.left),\(r.top)"
        }
        return sig
    }

    /// Fensterrechteck (physische px); nil = kein Fenster.
    static func windowRect(_ h: HWND?) -> ScreenRect? {
        guard let h else { return nil }
        var r = RECT()
        guard GetWindowRect(h, &r) else { return nil }
        return ScreenRect(x: Int(r.left), y: Int(r.top), w: Int(r.right - r.left), h: Int(r.bottom - r.top))
    }

    /// Zaun: Vordergrundfenster, Eingabefeld und Titel (ohne Caret-Lage, die bewegt sich auch durch Ausgaben).
    static func fenceFocus(_ fg: HWND?) -> String {
        guard let fg else { return "" }
        var gti = GUITHREADINFO()
        gti.cbSize = DWORD(MemoryLayout<GUITHREADINFO>.size)
        let tid = GetWindowThreadProcessId(fg, nil)
        let focus = GetGUIThreadInfo(tid, &gti) ? gti.hwndFocus.map { UInt(bitPattern: $0) } ?? 0 : 0
        return "\(UInt(bitPattern: fg))|\(focus)|\(windowTitle(fg))"
    }

    /// settle: Vordergrundfenster, sein Rechteck und Fokus/Caret/Titel.
    static func settleFocus() -> String {
        let fg = GetForegroundWindow()
        let r = windowRect(fg).map { "\($0.x),\($0.y),\($0.w),\($0.h)" } ?? ""
        return r + "|" + focusSignature(fg)
    }

    /// Class and process of a window, for the log.
    private static func windowInfo(_ h: HWND?) -> [String: Any] {
        guard let h else { return ["class": "", "pid": 0] }
        var pid: DWORD = 0
        GetWindowThreadProcessId(h, &pid)
        return ["class": Safety.className(h), "pid": Int(pid)]
    }

    private func logAbort(_ r: InterruptReason) {
        let d = monitor.detail.get()
        log.event("interrupt", ["reason": r.rawValue, "detail": d])
        say("  Unterbrechung: \(r.rawValue) – \(d)")
    }

    /// Desktop: the picture follows the active window. The model moves a window
    /// (Win+Shift+arrow) or activates one on another monitor; the next picture shows that monitor.
    /// Returns an error text when the capture is lost (the turn then ends as failed).
    private func followForegroundMonitor() -> String? {
        let rects = screens.monitors
        let same = { (a: ScreenRect, b: ScreenRect) in a.x == b.x && a.y == b.y && a.w == b.w && a.h == b.h }
        // Indices can change (other primary monitor, monitor added): find the captured one by its area.
        if let now = rects.firstIndex(where: { same($0, capture.rect) }) { activeMonitor = now }
        guard !monitor.overlayOpen.get(), let fg = GetForegroundWindow() else { return nil }
        // After "monitor N" the picture stays there until the foreground window changes.
        if let pin = pinnedForeground {
            if pin == fg { return nil }
            pinnedForeground = nil
            log.event("monitor.unpin", ["monitor": activeMonitor + 1])
        }
        var pid: DWORD = 0
        GetWindowThreadProcessId(fg, &pid)
        // Own windows, the desktop (Win+D) and the taskbar span no single monitor: keep the picture.
        if pid == GetCurrentProcessId() || ["Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"].contains(Safety.className(fg)) { return nil }
        var r = RECT()
        guard GetWindowRect(fg, &r), !IsIconic(fg) else { return nil }
        let x = (Int(r.left) + Int(r.right)) / 2, y = (Int(r.top) + Int(r.bottom)) / 2
        guard let i = rects.firstIndex(where: { x >= $0.x && y >= $0.y && x < $0.x + $0.w && y < $0.y + $0.h }),
              !same(rects[i], capture.rect) else { followFailed = nil; return nil }
        if followFailed == i { return nil }   // failed before: no new try until the window moves elsewhere
        let old = activeMonitor
        do {
            capture = try screens.open(i)
            activeMonitor = i
            followFailed = nil
            log.event("monitor.follow", ["from": old + 1, "to": i + 1])
        } catch {
            followFailed = i
            log.event("monitor.follow_error", ["to": i + 1, "error": "\(error)"])
            guard let back = try? screens.open(old) else { return "Aufnahme: \(error)" }
            capture = back
        }
        return nil
    }
    private var followFailed: Int? = nil
    /// Foreground window at the last explicit monitor switch (nil = follow the foreground window).
    private var pinnedForeground: HWND? = nil

    /// Last target of the agent cursor (physical px); nil = start at the real cursor.
    private var cuePos: (Int, Int)? = nil

    private func cueEvent(_ obj: [String: Any]) {
        guard config.agentCursor, let data = try? JSONSerialization.data(withJSONObject: obj) else { return }
        say("ZURUF_POINTER " + String(decoding: data, as: UTF8.self))
    }

    /// Agent cursor: tell the live client where the pointer goes, then wait while its cursor glides
    /// there, so the real input happens when the drawn cursor arrives. Short way = short glide.
    private func cue(_ kind: String, _ pts: [(Int, Int)], pathMs: Int = 0, inBatch: Bool = false) {
        guard config.agentCursor, let to = pts.first else { return }
        var from = cuePos
        if from == nil { var p = POINT(); GetCursorPos(&p); from = (Int(p.x), Int(p.y)) }
        let d = hypot(Double(to.0 - from!.0), Double(to.1 - from!.1))
        // First action of a turn: crisp 25–65 ms glide; follow-up actions in a batch: rapid 15–35 ms glide.
        let ms: Int
        if d < 3 { ms = 0 }
        else if inBatch { ms = Int(min(35, max(15, 10 + d * 0.02))) }
        else { ms = Int(min(65, max(25, 18 + d * 0.03))) }
        var obj: [String: Any] = ["kind": kind, "x": to.0, "y": to.1, "ms": ms]
        if pts.count > 1 {
            let step = max(1, pts.count / 64)
            obj["path"] = stride(from: 0, to: pts.count, by: step).map { [pts[$0].0, pts[$0].1] } + [[pts.last!.0, pts.last!.1]]
            obj["pathMs"] = pathMs
        }
        cueEvent(obj)
        cuePos = pts.last
        if ms > 0 {
            let t0 = Clock.now()
            while Clock.since(t0) < Double(ms) {
                if monitor.reason.get() != nil || hasNewInstruction { return }
                Sleep(1)
            }
        }
    }

    /// Live guard: commands the live client checks before they run (nil = no question unless a local rule asks).
    static func guardKind(_ cmd: Command, type: Bool = false) -> String? {
        switch cmd {
        case .type where type: return "type"
        case let .click(_, _, b, n): return b == .right ? "rightclick" : (n > 1 ? "double" : "click")
        case .drag, .stroke: return "drag"   // start/end may sit on a button: a press-and-release is a click
        case .press: return "press"
        case .hotkey: return "hotkey"
        default: return nil
        }
    }

    /// Number of the last ZURUF_GUARD question (per process, from 1).
    private var guardCount = 0

    /// Waits for the live client's answer. Meanwhile your keys do not interrupt (you press the
    /// approval key); Esc Esc and mouse clicks still stop. After a yes on a card: wait until you
    /// let go of the keys, held Ctrl/Alt would change our input.
    private func awaitGuard(_ live: OpenAIBackend, id: Int) -> (ok: Bool, why: String, card: Bool) {
        monitor.keysHeld.set(true)
        defer { monitor.keysHeld.set(false) }
        let t0 = Clock.now()
        var r = live.guardReply(id: id)
        if r.ok && r.card {
            let held: [Int32] = [0x10, 0x11, 0x12, 0x5B, 0x5C, 0x0D, 0x1B]
            let t1 = Clock.now()
            while held.contains(where: { GetAsyncKeyState($0) < 0 }) {
                if Clock.since(t1) > 3000 {
                    r = (false, "Freigabe-Tasten noch gedrückt", true)
                    reportDropped(id, r.why)
                    break
                }
                Sleep(10)
            }
        }
        log.event("guard.answer", ["id": id, "ok": r.ok, "why": r.why, "card": r.card, "wait_ms": Clock.since(t0)])
        say("  Freigabe #\(id): \(r.ok ? "ja" : "nein")\(r.why.isEmpty ? "" : " – \(r.why)")")
        return r
    }

    /// Live guard: why the exe drops an action after a yes on a card (nil = it runs, or there was
    /// no yes on a card). Checked after the wait for released keys.
    static func guardDrop(ok: Bool, card: Bool, interrupt: String?, sameWindow: Bool) -> String? {
        guard ok && card else { return nil }
        if let r = interrupt { return r }
        return sameWindow ? nil : "anderes Fenster im Vordergrund als bei der Freigabe"
    }

    static let adminKeysNote = "Vordergrundfenster läuft mit Admin-Rechten – Tasten kommen nicht an; hole zuerst ein normales Fenster nach vorne (activate_window oder Klick auf ein anderes Fenster oder die Taskleiste)"
    static let adminPointerNote = "Ziel liegt in einem Fenster mit Admin-Rechten – dorthin gehen keine Eingaben; nimm ein normales Fenster oder die Taskleiste"

    /// Pure rule (self-test): Grund, warum eine Eingabe wegen eines Fensters mit höheren Rechten nicht gesendet wird.
    /// Tasten zählen gegen den Vordergrund, Zeiger-Eingaben gegen das Fenster unter dem Punkt. nil = erlaubt.
    static func adminBarrier(keyboard: Bool, pointer: Bool, foregroundAbove: Bool, targetAbove: Bool) -> String? {
        if keyboard && foregroundAbove { return adminKeysNote }
        if pointer && targetAbove { return adminPointerNote }
        return nil
    }

    static let ownUINote = "Zuruf selbst ist im Vordergrund – Tasten gingen an Zuruf, nicht an das Ziel; hole zuerst das Zielfenster nach vorne (activate_window oder Klick in das Fenster)"

    /// Pure rule (self-test): Tasten gehen an den Vordergrund. Ist das Zurufs eigene Oberfläche (--ui-pids:
    /// Insel, Overlay), wird nichts gesendet. Zeiger-Eingaben bleiben frei (ein Klick holt das Ziel nach vorne).
    static func ownUIBarrier(keyboard: Bool, foregroundOwn: Bool) -> String? {
        keyboard && foregroundOwn ? ownUINote : nil
    }

    /// Line for Zuruf Live: ZURUF_DONE {"id": n, "kind": Befehlsart, "ms": Zeit, "dry": bool} nach jeder
    /// ausgeführten Eingabe. ms = QPC in Millisekunden (dieselbe Uhr wie time.monotonic in Zuruf Live).
    /// Nur die Befehlsart, nie getippter Text.
    static func doneLine(id: Int, cmd: Command, dry: Bool) -> String {
        let kind = String(cmd.text.prefix { $0 != " " })
        let ms = (Double(Clock.now()) * 1000 / Double(Clock.freq) * 10).rounded() / 10
        let data = (try? JSONSerialization.data(withJSONObject: ["id": id, "kind": kind, "ms": ms, "dry": dry], options: [.sortedKeys])) ?? Data()
        return "ZURUF_DONE " + String(decoding: data, as: UTF8.self)
    }

    /// Line for Zuruf Live: ZURUF_GUARD_DROPPED {"id": n, "why": text}.
    static func guardDroppedLine(id: Int, why: String) -> String {
        let data = (try? JSONSerialization.data(withJSONObject: ["id": id, "why": why], options: [.sortedKeys])) ?? Data()
        return "ZURUF_GUARD_DROPPED " + String(decoding: data, as: UTF8.self)
    }

    /// Zuruf Live has already noted "Freigegeben" for this card: tell it the action did not run.
    private func reportDropped(_ id: Int, _ why: String) {
        log.event("guard.dropped", ["id": id, "why": why])
        say(Agent.guardDroppedLine(id: id, why: why))
    }

    private func waitForNewFrame(timeoutMs: Int, minMs: Double = 0) {
        let startId = capture.frameId
        let t0 = Clock.now()
        let limit = Double(timeoutMs)
        while (Clock.since(t0) < minMs || capture.frameId == startId) && Clock.since(t0) < limit {
            if monitor.reason.get() != nil || hasNewInstruction { return }
            Sleep(minMs > 0 ? 2 : 1)
        }
    }

    private func runTurn(task: String, turn: Int, history: [String], carry: TurnCarry, memory mem: String,
                         instructions newInstructions: [String]) -> (TurnEnd, String, TurnCarry) {
        let tTurn = Clock.now()
        // A UI-opening hotkey ended the last step (no key after it): log the foreground now, before the picture.
        if let s = hotkeyAtStepEnd {
            hotkeyAtStepEnd = nil
            let f = GetForegroundWindow()
            log.event("hotkey.after", ["after_combo": s.combo, "changed": f != s.fg || Agent.focusSignature(f) != s.sig,
                                       "ms": Clock.since(s.t), "before": Agent.windowInfo(s.fg), "after": Agent.windowInfo(f)])
        }
        if config.followForeground, let lost = followForegroundMonitor() {
            return (.outcome(.failed(lost)), "Aufnahme fehlgeschlagen", TurnCarry())
        }
        // Real input since this picture (desktop): clicks/keys drop the step, moves only delay it.
        // Read before the picture: input during the capture counts too (the picture may not show it).
        let activityAtFrame = monitor.activity.get()
        let frame: CapturedFrame
        let frameThumb: Thumb
        do {
            // Picture and freshness thumbnail from one frame (same id and time).
            (frame, frameThumb) = try capture.snapshot(maxWidth: config.imageMaxWidth, quality: config.jpegQuality)
        } catch {
            return (.outcome(.failed("\(error)")), "Aufnahme fehlgeschlagen", TurnCarry())
        }
        // Input context at picture time ("frame fence"): picture time, foreground
        // window and its keyboard layout.
        let fgAtFrame = GetForegroundWindow()
        let layoutAtFrame = keyboardLayout(of: fgAtFrame)
        // Für den Zaun vor der ersten Eingabe: Fensterrechteck, Eingabefeld/Titel und Mauszeiger zur Bildzeit.
        let rectAtFrame = Agent.windowRect(fgAtFrame)
        let focusAtFrame = Agent.fenceFocus(fgAtFrame)
        let pointerAtFrame = TileDiff.cursorPos()
        let monitorAtFrame = activeMonitor + 1
        let liveDesktop = backend as? OpenAIBackend
        liveDesktop?.lookaheadValid = carry.checkLookahead?(frameThumb, monitorAtFrame) ?? false
        defer { monitor.executing.set(false) }
        let frameAgeMs = Clock.ms(frame.frameQpc, Clock.now())
        // Other monitors go along as small previews (the model can switch with "monitor N").
        let rects = screens.monitors
        var previews: [ExtraImage] = []
        if config.previewMaxWidth > 0 && rects.count > 1 {
            let tp = Clock.now()
            for i in rects.indices where i != activeMonitor {
                do { previews.append(try screens.preview(i, maxWidth: config.previewMaxWidth)) }
                catch { log.event("monitor.preview_error", ["monitor": i + 1, "error": "\(error)"]) }
            }
            log.event("monitor.previews", ["active": activeMonitor + 1, "count": previews.count, "ms": Clock.since(tp),
                                           "bytes": previews.reduce(0) { $0 + $1.jpeg.count },
                                           "sizes": previews.map { "\($0.width)x\($0.height)" }.joined(separator: " ")])
        }

        let req = TurnRequest(task: task, turn: turn, imageJPEG: frame.jpeg, imageWidth: frame.width,
                              imageHeight: frame.height, frameId: frame.frameId, history: history,
                              results: carry.results, extraImages: carry.zoom, memory: mem, instructions: newInstructions,
                              activeMonitor: activeMonitor + 1, monitorCount: max(1, rects.count), previews: previews,
                              screenToImage: { [capture] x, y in capture.toImage(x, y, imageW: frame.width, imageH: frame.height) },
                              monitorRects: rects)
        if !carry.zoom.isEmpty { log.event("inspect.sent", ["images": carry.zoom.count, "bytes": carry.zoom.reduce(0) { $0 + $1.jpeg.count }]) }

        let splitter = StreamingLineSplitter()
        var firstToken: Int64? = nil
        var firstReady: Int64? = nil
        var inputMs = 0.0
        var actions = 0
        var acceptedToAction: [Double] = []
        var results: [CommandResult] = []
        var zoom: [ExtraImage] = []
        var end: TurnEnd = .next
        var stop = false
        /// Foreground window expected for the next keyboard command (nil = unknown
        /// after our own mouse action or a key that may change focus).
        var expectedFg: HWND? = fgAtFrame
        var openLine: (id: Int, begin: Int64)? = nil
        /// After a hotkey that opens UI: foreground/focus before it (the next key waits for a change).
        var uiSettle: (fg: HWND?, sig: String, t: Int64, combo: String)? = nil
        /// Letzter ausgeführter Befehl vor dem abschließenden wait war settle.
        var endsWithSettle = false
        turnEndedWithSettle = false
        let tRequest = Clock.now()

        // Nur reine Pfeil- oder Linksklickfolgen. Die Vorschau gibt selbst keine Eingabe frei.
        var checkLookahead: ((Thumb, Int) -> Bool)?
        func previewIfNeeded() {
            guard actions > 0, liveDesktop?.lookaheadAt == actions, config.liveGuard,
                  let fg = fgAtFrame, GetForegroundWindow() == fg,
                  !Safety.aboveOwnIntegrity(windowOf: fg), monitor.reason.get() == nil,
                  !hasNewInstruction, monitor.activity.get().acts == activityAtFrame.acts,
                  let (mid, thumb) = try? capture.snapshot(maxWidth: config.imageMaxWidth, quality: config.jpegQuality),
                  mid.width == frame.width, mid.height == frame.height else { return }
            let threshold = config.staleThreshold
            let valid: (Thumb, Int) -> Bool = { [monitor] current, screen in
                guard screen == monitorAtFrame, GetForegroundWindow() == fg,
                      keyboardLayout(of: fg) == layoutAtFrame, monitor.reason.get() == nil,
                      monitor.activity.get().acts == activityAtFrame.acts,
                      ScreenFence.contextChange(keyboard: true, rectAtFrame: rectAtFrame, rectNow: Agent.windowRect(fg),
                                                focusAtFrame: focusAtFrame, focusNow: Agent.fenceFocus(fg)) == nil
                else { return false }
                return !ScreenFence.verdict(reference: thumb, samples: [current], region: nil,
                                            skip: [], threshold: threshold).stale
            }
            guard valid(thumb, monitorAtFrame) else { return }
            let report: [String: Any] = ["turn": turn, "count": actions, "image": Data(mid.jpeg).base64EncodedString()]
            if let data = try? JSONSerialization.data(withJSONObject: report) {
                checkLookahead = valid
                say("ZURUF_LOOKAHEAD " + String(decoding: data, as: UTF8.self))
            }
        }

        func newId() -> Int { defer { nextCommandId += 1 }; return nextCommandId }

        func cancel(_ id: Int, _ text: String, _ status: String, _ why: String, stopTurn: Bool = true) {
            results.append(CommandResult(id: id, text: text, status: status, detail: why))
            log.event("command.cancelled", ["id": id, "cmd": text, "status": status, "why": why])
            say("  #\(id) \(status): \(text) – \(why)")
            if stopTurn { stop = true }
        }

        func handle(_ line: String, id: Int, begin: Int64) {
            guard let parsed = CommandParser.parse(line) else { return }
            let tReady = Clock.now()
            if firstReady == nil { firstReady = tReady }
            let cmd: Command
            switch parsed {
            case let .failure(e):
                // Unclear command: nothing is guessed. Stop this turn, the model
                // gets the reason and a fresh picture.
                cancel(id, e.line, "error", e.reason + " – Runde gestoppt"); return
            case let .success(c): cmd = c
            }
            if cmd != .wait { endsWithSettle = false }
            log.event("command.ready", ["id": id, "cmd": cmd.text, "begin_to_ready_ms": Clock.ms(begin, tReady),
                                        "picture_to_ready_ms": Clock.ms(frame.frameQpc, tReady)])
            if let bad = cmd.points.first(where: { $0.0 < 0 || $0.1 < 0 || $0.0 >= frame.width || $0.1 >= frame.height }) {
                cancel(id, cmd.text, "error", "Punkt \(bad.0),\(bad.1) liegt außerhalb des Bildes (\(frame.width)x\(frame.height))"); return
            }
            if let r = monitor.reason.get() { cancel(id, cmd.text, "cancelled", r.rawValue); end = .outcome(.aborted(r)); return }
            // The user's input field is open: wait, the user may add an instruction.
            if monitor.overlayOpen.get() {
                let tHold = Clock.now()
                while monitor.overlayOpen.get() && monitor.reason.get() == nil { Sleep(20) }
                log.event("command.hold", ["id": id, "hold_ms": Clock.since(tHold)])
                if let r = monitor.reason.get() { cancel(id, cmd.text, "cancelled", r.rawValue); end = .outcome(.aborted(r)); return }
            }
            // A new instruction makes the rest of this answer obsolete: new turn, new picture.
            if hasNewInstruction { cancel(id, cmd.text, "cancelled", "neue Anweisung vom Nutzer"); return }

            func done(_ status: String = "ok", _ detail: String = "") {
                results.append(CommandResult(id: id, text: cmd.text, status: status, detail: detail))
                log.event("command.done", ["id": id, "cmd": cmd.text, "accepted_to_action_ms": Clock.since(tReady), "turn": turn,
                                           "ready_qpc": tReady, "done_qpc": Clock.now()])
            }

            switch cmd {
            case .wait:
                if let ms = liveDesktop?.observeMs, ms > 0, actions == 0, results.isEmpty {
                    let region = rectAtFrame.flatMap {
                        TileDiff.thumbRect($0, screen: capture.rect, width: frameThumb.width, height: frameThumb.height)
                    }
                    let r = Settle.run(maxMs: ms, source: capture, threshold: min(config.staleThreshold, 5),
                                       focus: Agent.settleFocus, pointer: TileDiff.cursorPos, stop: {
                        monitor.reason.get() != nil || hasNewInstruction || GetForegroundWindow() != fgAtFrame
                            || monitor.activity.get().acts != activityAtFrame.acts
                            || Agent.fenceFocus(fgAtFrame) != focusAtFrame
                    }, pollMs: 16, reference: frameThumb, region: region)
                    log.event("observe", ["reason": r.reason, "ms": r.ms, "max_ms": ms, "turn": turn])
                    endsWithSettle = true
                    if let reason = monitor.reason.get() {
                        end = .outcome(.aborted(reason)); stop = true; return
                    }
                }
                done("info", "warte auf neues Bild"); stop = true; return
            case let .finish(s):
                done(); end = .outcome(.finished(s)); stop = true; return
            case let .say(s):
                UI.shared.setStatus("Zuruf: \(s)   ·   Esc Esc = Abbruch"); say("  Modell: \(s)"); done(); return
            case let .note(t):
                memory?.addNote(t, taskId: taskId); say("  Notiz gespeichert: \(t)"); done(); return
            case let .monitor(n):
                let count = screens.monitors.count
                guard n <= count else { cancel(id, cmd.text, "error", "Monitor \(n) gibt es nicht (1 bis \(count))", stopTurn: false); return }
                if n - 1 == activeMonitor { pinnedForeground = GetForegroundWindow(); done("info", "Monitor \(n) ist schon aktiv"); return }
                let old = activeMonitor
                do {
                    capture = try screens.open(n - 1)
                    activeMonitor = n - 1
                    // Do not follow the foreground window back until it changes.
                    pinnedForeground = GetForegroundWindow()
                    followFailed = nil
                    log.event("monitor.switch", ["from": old + 1, "to": n])
                    say("  Monitor \(n) aktiv")
                    done("info", "Monitor \(n) aktiv, das nächste Bild kommt von dort")
                } catch {
                    // The native layer has one capture: open the old monitor again.
                    if let back = try? screens.open(old) { capture = back } else { end = .outcome(.failed("Aufnahme: \(error)")) }
                    cancel(id, cmd.text, "error", "\(error)", stopTurn: false)
                }
                // Later commands of this answer refer to the old picture.
                stop = true; return
            case let .sleep(ms):
                let t0 = Clock.now()
                while Clock.since(t0) < Double(ms) {
                    if let r = monitor.reason.get() { cancel(id, cmd.text, "cancelled", r.rawValue); end = .outcome(.aborted(r)); return }
                    if hasNewInstruction { cancel(id, cmd.text, "cancelled", "neue Anweisung vom Nutzer"); return }
                    Sleep(20)
                }
                done(); return
            case let .settle(maxMs):
                // Wie sleep, aber nur bis sich etwas tut (Bildschirm sichtbar, Vordergrund, Rechteck, Fokus).
                // Empfindlichere Schwelle (max. 5.0) fängt feine UI-Änderungen (Text, Hover, Menü) statt 1 s Timeout.
                let r = Settle.run(maxMs: maxMs, source: capture, threshold: min(config.staleThreshold, 5.0),
                                   focus: Agent.settleFocus, pointer: TileDiff.cursorPos,
                                   stop: { monitor.reason.get() != nil || hasNewInstruction }, pollMs: 5)
                log.event("settle", ["id": id, "reason": r.reason, "ms": r.ms, "max_ms": maxMs, "diff": r.diff, "turn": turn])
                if let x = monitor.reason.get() { cancel(id, cmd.text, "cancelled", x.rawValue); end = .outcome(.aborted(x)); return }
                if hasNewInstruction { cancel(id, cmd.text, "cancelled", "neue Anweisung vom Nutzer"); return }
                let info: [String: Any] = ["id": id, "reason": r.reason, "ms": Int(r.ms.rounded()), "max_ms": maxMs]
                if let data = try? JSONSerialization.data(withJSONObject: info, options: [.sortedKeys]) {
                    say("ZURUF_SETTLE " + String(decoding: data, as: UTF8.self))
                }
                say("  #\(id) \(cmd.text): \(r.reason) nach \(Int(r.ms.rounded())) ms")
                endsWithSettle = true
                done("info", "\(r.reason) nach \(Int(r.ms.rounded())) ms"); return
            case let .inspect(x, y, r):
                // Zoomed view for the next turn, cut from the full-resolution frame.
                let s = capture.toScreen(x, y, imageW: frame.width, imageH: frame.height)
                let rs = r * capture.rect.w / frame.width
                do {
                    let z = try capture.jpegRegion(x: s.0 - capture.rect.x - rs, y: s.1 - capture.rect.y - rs, w: 2 * rs, h: 2 * rs,
                                                   maxWidth: 800, quality: 80)
                    zoom.append(ExtraImage(label: "inspect \(x),\(y) r=\(r)", jpeg: z.jpeg, width: z.width, height: z.height))
                    done("info", "Ausschnitt \(z.width)x\(z.height) kommt mit dem nächsten Bild")
                } catch { cancel(id, cmd.text, "error", "\(error)", stopTurn: false) }
                stop = true; return
            case let .confirm(q):
                if confirm(q) { done() } else { cancel(id, cmd.text, "declined", "Nutzer hat abgelehnt"); end = .outcome(.declined(q)) }
                return
            default: break
            }

            // --- input commands: review, freshness, context, guard, execution ---
            let isKeyboard: Bool
            switch cmd { case .type, .press, .hotkey: isKeyboard = true; default: isKeyboard = false }
            // Desktop: you used mouse or keyboard while the model was thinking. Clicks/keys: the picture is old,
            // drop the step (new picture after ~0.7 s quiet). Only moves: wait until quiet, then go on.
            if monitor.softIdle && actions == 0 {
                let a = monitor.activity.get()
                if a.acts != activityAtFrame.acts {
                    log.event("step.dropped", ["id": id, "why": a.what])
                    idleBeforeNextFrame = true
                    cancel(id, cmd.text, "stale", Agent.userBusyNote); return
                }
                if a.moves != activityAtFrame.moves && Clock.since(a.last) < Agent.idleQuietMs {
                    let tw = Clock.now()
                    while Clock.since(monitor.activity.get().last) < Agent.idleQuietMs && Clock.since(tw) < 3000 {
                        if monitor.reason.get() != nil || hasNewInstruction { break }
                        Sleep(20)
                    }
                    log.event("step.idle_wait", ["id": id, "wait_ms": Clock.since(tw)])
                    if let r = monitor.reason.get() { cancel(id, cmd.text, "cancelled", r.rawValue); end = .outcome(.aborted(r)); return }
                    if monitor.activity.get().acts != activityAtFrame.acts || Clock.since(monitor.activity.get().last) < Agent.idleQuietMs {
                        idleBeforeNextFrame = true
                        cancel(id, cmd.text, "stale", Agent.userBusyNote); return
                    }
                }
            }
            // After Win, Win+R, Alt+Tab …: the next key only when the new window or field has the focus.
            if isKeyboard, let s = uiSettle {
                uiSettle = nil
                let tw = Clock.now()
                var changed = false
                while Clock.ms(s.t, Clock.now()) < Agent.uiSettleMs {
                    let f = GetForegroundWindow()
                    if f != s.fg || Agent.focusSignature(f) != s.sig { changed = true; break }
                    if monitor.reason.get() != nil { break }
                    Sleep(10)
                }
                let after = GetForegroundWindow()
                log.event("hotkey.settle", ["id": id, "after_combo": s.combo, "changed": changed, "wait_ms": Clock.since(tw),
                                            "before": Agent.windowInfo(s.fg), "after": Agent.windowInfo(after)])
            }
            let fg = GetForegroundWindow()
            // Fenster mit höheren Rechten (UIPI): nie Eingaben dorthin. Tasten gehen an den Vordergrund, der Zeiger
            // an das Fenster unter dem Punkt. Ein normales Fenster (auch die Taskleiste) darf angeklickt und so nach
            // vorne geholt werden, auch wenn gerade ein Admin-Fenster vorne ist. Der Lauf endet dabei nicht.
            var pointerTargets: [HWND?] = []
            if cmd.sendsInput && !isKeyboard {
                pointerTargets = cmd.points.map { rootWindow(at: capture.toScreen($0.0, $0.1, imageW: frame.width, imageH: frame.height)) }
                if pointerTargets.isEmpty { var c = POINT(); GetCursorPos(&c); pointerTargets = [rootWindow(at: (Int(c.x), Int(c.y)))] }
            }
            let fgAbove = fg.map(Safety.aboveOwnIntegrity(windowOf:)) ?? false
            let targetAbove = pointerTargets.contains { $0.map(Safety.aboveOwnIntegrity(windowOf:)) ?? false }
            if let why = Agent.adminBarrier(keyboard: isKeyboard, pointer: cmd.sendsInput && !isKeyboard,
                                            foregroundAbove: fgAbove, targetAbove: targetAbove) {
                log.event("keys.uipi", ["id": id, "window": Agent.windowInfo(fg), "dry": config.dryInput, "keyboard": isKeyboard])
                // --dry-input sends no input, so UIPI cannot drop it: only log (tests must not depend on your foreground window).
                if !config.dryInput { cancel(id, cmd.text, "blocked", why); return }
            }
            // Zurufs eigene Oberfläche vorne (z. B. Insel angeklickt, während der Stapel läuft): keine Tasten dorthin.
            if let why = Agent.ownUIBarrier(keyboard: isKeyboard, foregroundOwn: monitor.isOwnUI(fg)) {
                log.event("keys.own_ui", ["id": id, "window": Agent.windowInfo(fg), "dry": config.dryInput])
                // --dry-input sendet nichts: nur protokollieren (Tests hängen nicht vom Vordergrund ab), wie bei Admin.
                if !config.dryInput { cancel(id, cmd.text, "blocked", why); return }
            }
            let review = guardian.review(cmd, id: id, foreground: fg, pointerTargets: pointerTargets)
            /// Live guard: the local rule's question goes to the live client after all checks (below).
            var localQuestion: String? = nil
            switch review.verdict {
            case let .block(why):
                cancel(id, cmd.text, "blocked", why); end = .outcome(.blocked(why)); return
            case let .confirm(why):
                if config.liveGuard { localQuestion = why }
                else if !confirm(why) { cancel(id, cmd.text, "declined", why); end = .outcome(.declined(why)); return }
            case .allow: break
            }

            let screenPoints = cmd.points.map { capture.toScreen($0.0, $0.1, imageW: frame.width, imageH: frame.height) }
            let screenPoint = screenPoints.first
            if actions == 0 {
                // Freshness: does the screen still match the picture the model saw?
                // Only before the first action of a turn: later changes are the
                // expected results of our own actions.
                if fg != fgAtFrame { cancel(id, cmd.text, "stale", "anderes Fenster im Vordergrund als im Bild"); return }
                if let p = screenPoint, Agent.needsPixelFence(cmd) {
                    let now = try? capture.thumb()
                    let f = Freshness.check(pictureFrameId: frame.frameId, reference: frameThumb, now: now, screen: capture.rect,
                                            point: p, threshold: config.staleThreshold)
                    log.event("freshness", ["id": id, "diff": f.diff, "frame_id": frame.frameId, "thumb_id": frameThumb.frameId,
                                            "now_id": now.map { Int($0.frameId) } ?? -1, "fresh": f.verdict.isFresh])
                    if case let .stale(why) = f.verdict { cancel(id, cmd.text, "stale", why); return }
                }
                // Zaun (jede Runde): Zwischen Bild und Befehl können Sekunden liegen (Modell denkt, Live-Client hält
                // Befehle zurück). Fenster verschoben, anderes Eingabefeld/Titel (Tasten) oder Bildschirm im
                // Vordergrundfenster geändert (Tasten, Scrollen, Klick ohne Punkt) -> Runde verwerfen, neues Bild.
                if let why = ScreenFence.contextChange(keyboard: isKeyboard, rectAtFrame: rectAtFrame, rectNow: Agent.windowRect(fg),
                                                       focusAtFrame: focusAtFrame, focusNow: Agent.fenceFocus(fg)) {
                    log.event("fence", ["id": id, "fresh": false, "why": why, "turn": turn])
                    cancel(id, cmd.text, "stale", why); return
                }
                if screenPoint == nil && Agent.needsPixelFence(cmd) {
                    let tf = Clock.now()
                    let tw = frameThumb.width, th = frameThumb.height
                    let region = rectAtFrame.flatMap { TileDiff.thumbRect($0, screen: capture.rect, width: tw, height: th) }
                    func verdict(_ s: [Thumb]) -> ScreenFence.Verdict {
                        let skip = [pointerAtFrame, TileDiff.cursorPos()].compactMap {
                            TileDiff.thumbRect(TileDiff.pointerBox($0), screen: capture.rect, width: tw, height: th)
                        }
                        return ScreenFence.verdict(reference: frameThumb, samples: s, region: region, skip: skip, threshold: config.staleThreshold)
                    }
                    var samples: [Thumb] = []
                    var v = ScreenFence.Verdict(stale: true, persistent: -1, moving: 0, maxDiff: -1)   // unlesbar = veraltet
                    if let first = try? capture.thumb() {
                        samples.append(first)
                        v = first.frameId == frameThumb.frameId ? ScreenFence.Verdict(stale: false, persistent: 0, moving: 0, maxDiff: 0)
                                                                 : verdict(samples)
                        // Etwas weicht ab: steht es still (echte Änderung) oder bewegt es sich noch (Video, Animation)?
                        if v.stale {
                            repeat {
                                Sleep(ScreenFence.sampleMs)
                                if monitor.reason.get() != nil { break }
                                guard let t = try? capture.thumb() else { v = ScreenFence.Verdict(stale: true, persistent: -1, moving: 0, maxDiff: -1); break }
                                samples.append(t)
                                v = verdict(samples)
                            } while !v.stale && v.moving > 0 && Clock.since(tf) < ScreenFence.settleBudgetMs
                        }
                    }
                    log.event("fence", ["id": id, "fresh": !v.stale, "persistent": v.persistent, "moving": v.moving,
                                        "max_diff": v.maxDiff, "samples": samples.count, "wait_ms": Clock.since(tf), "turn": turn])
                    if let r = monitor.reason.get() { cancel(id, cmd.text, "cancelled", r.rawValue); end = .outcome(.aborted(r)); return }
                    if v.stale {
                        let why = v.persistent < 0 ? "aktuelles Bild nicht lesbar"
                            : "Bildschirm im Vordergrundfenster hat sich seit der Aufnahme geändert (Abweichung \(fmt(v.maxDiff)))"
                        cancel(id, cmd.text, "stale", why); return
                    }
                }
            }
            if isKeyboard {
                // Keys go to the focused window: it must be the one we expect.
                if let e = expectedFg, fg != e {
                    cancel(id, cmd.text, "stale", "Fokus hat gewechselt (jetzt „\(windowTitle(fg))“)"); return
                }
                // Key codes depend on the layout; text (Unicode) does not.
                if case .type = cmd {} else if fg == fgAtFrame && keyboardLayout(of: fg) != layoutAtFrame {
                    let why = "Tastaturlayout hat sich geändert"
                    cancel(id, cmd.text, "blocked", why); end = .outcome(.blocked(why)); return
                }
            }
            if let only = config.onlyWindowTitle {
                // Mouse: window under every target point. Keyboard: foreground window.
                let targets = screenPoints.isEmpty ? [fg] : screenPoints.map(rootWindow(at:))
                if let bad = targets.first(where: { windowTitle($0) != only }) {
                    let why = "Ziel ist „\(windowTitle(bad))“, erlaubt ist nur „\(only)“"
                    cancel(id, cmd.text, "blocked", why); end = .outcome(.blocked(why)); return
                }
            }

            var tExec = Clock.now()
            let live = backend as? OpenAIBackend
            if let live, !live.permits(cmd, points: screenPoints) {
                let why = "OpenAI: Ziel oder Aktion nicht mehr freigegeben"
                cancel(id, cmd.text, "blocked", why); end = .outcome(.blocked(why)); return
            }
            // Live guard: ask the live client (mode, irreversible target, approval card) before the action.
            let kind = Agent.guardKind(cmd, type: config.guardType)
            let guarded = config.liveGuard && (kind != nil || localQuestion != nil)
            var guardId = 0
            var cardApproved = false   // the live client noted "Freigegeben" for this action
            if guarded {
                guardCount += 1; guardId = guardCount
                var q: [String: Any] = ["id": guardId, "cmd": cmd.text, "kind": kind ?? String(cmd.text.prefix { $0 != " " }),
                                        "local": localQuestion ?? NSNull(), "window": windowTitle(fg)]
                switch cmd {
                case .click, .drag, .stroke:
                    var p = screenPoint ?? cuePos
                    if p == nil { var c = POINT(); GetCursorPos(&c); p = (Int(c.x), Int(c.y)) }
                    q["x"] = p!.0; q["y"] = p!.1
                    // drag/stroke: x/y = start, x2/y2 = end (physical).
                    if case .click = cmd {} else if let e = screenPoints.last { q["x2"] = e.0; q["y2"] = e.1 }
                case let .press(k, _): q["keys"] = k
                case let .hotkey(keys): q["keys"] = KeyMap.comboText(keys)
                default: break
                }
                guard live != nil, let data = try? JSONSerialization.data(withJSONObject: q) else {
                    let why = "Freigabe nur mit dem Live-Client möglich"
                    cancel(id, cmd.text, "blocked", why); end = .outcome(.blocked(why)); return
                }
                log.event("guard.ask", ["id": guardId, "cmd": cmd.text, "kind": q["kind"]!, "local": localQuestion ?? ""])
                say("ZURUF_GUARD " + String(decoding: data, as: UTF8.self))
            }
            // Pointer goes to the target first (in parallel to the live client's check) ...
            let batchStep = actions > 0
            switch cmd {
            case .move: cue("move", screenPoints, inBatch: batchStep)
            case .click: if !screenPoints.isEmpty { cue("move", screenPoints, inBatch: batchStep) }
            case .drag where guarded, .stroke where guarded && !screenPoints.isEmpty: cue("move", [screenPoints[0]], inBatch: batchStep)
            default: break
            }
            if guarded, let live {
                let answer = awaitGuard(live, id: guardId)
                let reason = monitor.reason.get()
                let sameWindow = GetForegroundWindow() == fg
                if let why = Agent.guardDrop(ok: answer.ok, card: answer.card, interrupt: reason?.rawValue, sameWindow: sameWindow) {
                    reportDropped(guardId, why)
                }
                if let r = reason { cancel(id, cmd.text, "cancelled", r.rawValue); end = .outcome(.aborted(r)); return }
                if !answer.ok {
                    let why = answer.why.isEmpty ? "nicht freigegeben" : answer.why
                    // Nur zurückgehalten (Nutzer spricht noch oder hat korrigiert): Runde endet, der Lauf nicht.
                    if live.lastGuardRetry { cancel(id, cmd.text, "held", why); return }
                    cancel(id, cmd.text, "declined", why); end = .outcome(.declined(why)); return
                }
                // The yes on a card is for the window shown there: another window in front -> not executed.
                // Without a card (allowed automatically) window changes are the expected results of earlier input.
                if answer.card && !sameWindow {
                    cancel(id, cmd.text, "stale", "anderes Fenster im Vordergrund als bei der Freigabe"); return
                }
                cardApproved = answer.card
                tExec = Clock.now()   // input time without your approval time
            }
            // ... then acts.
            switch cmd {
            case .click: cueEvent(["kind": kind!])
            case .drag: cue("drag", screenPoints, pathMs: 60)
            case .stroke: cue("drag", screenPoints, pathMs: screenPoints.count * 4)
            case .scroll: cueEvent(["kind": "scroll"])
            default: break
            }
            if monitor.softIdle && actions == 0 {
                // From here your input interrupts (first SendInput of the step). Input before that drops the step.
                monitor.executing.set(true)
                let a = monitor.activity.get()
                if a.acts != activityAtFrame.acts {
                    monitor.executing.set(false)
                    if cardApproved { reportDropped(guardId, Agent.userBusyNote) }
                    log.event("step.dropped", ["id": id, "why": a.what])
                    idleBeforeNextFrame = true
                    cancel(id, cmd.text, "stale", Agent.userBusyNote); return
                }
            }
            if liveDesktop?.plannedClick == true {
                // Noch einmal NACH Zielprüfung und Cursorfahrt, unmittelbar vor der Eingabe.
                guard guarded, !cardApproved, !hasNewInstruction, let p = screenPoint,
                      let current = try? capture.thumb(), carry.checkLookahead?(current, monitorAtFrame) == true,
                      Freshness.check(pictureFrameId: frame.frameId, reference: frameThumb, now: current,
                                      screen: capture.rect, point: p, threshold: min(config.staleThreshold, 4)).verdict.isFresh
                else {
                    cancel(id, cmd.text, "stale", "Vorgeplanter Klick nicht mehr aktuell"); return
                }
            }
            if let valid = checkLookahead {
                guard let now = try? capture.thumb(), valid(now, activeMonitor + 1) else {
                    checkLookahead = nil
                    cancel(id, cmd.text, "stale", "Fenster, Fokus oder Bildschirm seit Zwischenbild verändert")
                    return
                }
            }
            if Agent.opensUI(cmd) {
                log.event("hotkey.ui", ["id": id, "cmd": cmd.text, "before": Agent.windowInfo(fg)])
                uiSettle = (fg, Agent.focusSignature(fg), Clock.now(), cmd.text)
            }
            if config.dryInput {
                // Test: everything above ran; nothing goes to Windows.
                let pts = screenPoints.map { "\($0.0),\($0.1)" }.joined(separator: " ")
                log.event("command.dry", ["id": id, "cmd": cmd.text, "screen": pts, "turn": turn])
                say("  #\(id) Trockenlauf (keine Eingabe): \(cmd.text) → Bildschirm \(pts)")
                actions += 1; actionsDone += 1
                say(Agent.doneLine(id: id, cmd: cmd, dry: true))
                previewIfNeeded()
                done("info", "Trockenlauf"); return
            }
            inputSent = true   // ab hier gehen Eingaben an Windows (auch ein Fehler mittendrin zählt)
            do {
                switch cmd {
                case .move: try InputExecutor.glideTo(screenPoint!.0, screenPoint!.1)
                case let .click(_, _, b, n):
                    if let p = screenPoint { try InputExecutor.glideTo(p.0, p.1) }
                    try InputExecutor.click(b, count: n)
                case .drag: try InputExecutor.drag(from: screenPoints[0], to: screenPoints[1])
                case .stroke:
                    guard let live else { throw InputError(description: "Stift erfordert ein festes Live-Ziel") }
                    try InputExecutor.stroke(screenPoints) { p in
                        monitor.reason.get() == nil && !monitor.overlayOpen.get() &&
                            !hasNewInstruction && live.permitsPoint(p)
                    }
                case let .scroll(dy, dx): try InputExecutor.scroll(dy: dy, dx: dx)
                case let .type(t): try InputExecutor.type(t)
                case let .press(k, n): try InputExecutor.press(k, times: n)
                case let .hotkey(keys): try InputExecutor.hotkey(keys)
                default: break
                }
            } catch {
                cancel(id, cmd.text, "error", "\(error)"); return
            }
            let execMs = Clock.since(tExec)
            inputMs += execMs
            actions += 1
            actionsDone += 1
            acceptedToAction.append(Clock.since(tReady))
            // Which window should get the next keys?
            switch cmd {
            case _ where Agent.opensUI(cmd): expectedFg = nil   // Win, Win+R …: the opened window gets the next keys
            case .type: expectedFg = GetForegroundWindow()
            case let .press(k, _) where !["enter", "esc", "tab"].contains(k): expectedFg = GetForegroundWindow()
            default: expectedFg = nil  // mouse or focus-changing key: accept the new focus once
            }
            done()
            say(Agent.doneLine(id: id, cmd: cmd, dry: false))
            previewIfNeeded()
            say("  #\(id) \(cmd.text)   (Eingabe \(fmt(execMs, 2)) ms, Prüfung \(fmt(review.ms, 2)) ms)")
            if let r = monitor.reason.get() { end = .outcome(.aborted(r)); stop = true }
        }

        func onLines(_ lines: [String]) {
            for l in lines {
                let open = openLine
                openLine = nil
                guard CommandParser.parse(l) != nil else { continue }  // empty line, comment, fence
                let id = open?.id ?? newId()
                let begin = open?.begin ?? Clock.now()
                if stop { cancel(id, l, "cancelled", "Runde bereits beendet", stopTurn: false); continue }
                handle(l, id: id, begin: begin)
            }
        }

        do {
            try ModelRetry.stream(backend, req, delaysMs: config.modelRetryDelaysMs,
                                  shouldStop: { monitor.reason.get() != nil },
                                  onRetry: { n, e in
                                      log.event("model.retry", ["attempt": n, "error": "\(e)"])
                                      say("  Modell-Verbindung: \(e) – neuer Versuch \(n)/\(config.modelRetryDelaysMs.count)")
                                  }) { chunk in
                if firstToken == nil { firstToken = Clock.now() }
                onLines(splitter.feed(chunk))
                if openLine == nil && splitter.partialLooksLikeCommand {
                    openLine = (newId(), Clock.now())
                    log.event("command.begin", ["id": openLine!.id])
                }
                return !stop
            }
            let rest = splitter.finish()
            if stop, let o = openLine, !rest.isEmpty {
                cancel(o.id, rest[0], "cancelled", "Stream beendet", stopTurn: false); openLine = nil
            } else { onLines(rest) }
        } catch {
            // Esc Esc, stop or your input during execution ended the wait for the model: an interrupt, not a model error.
            if let r = monitor.reason.get() { return (.outcome(.aborted(r)), "Abgebrochen", TurnCarry()) }
            if error is ModelConnectionError {
                lastModelError = "\(error)"
                log.event("model.unavailable", ["error": "\(error)"])
            }
            return (.outcome(.failed("Modell: \(error)")), "Modellfehler", TurnCarry())
        }

        func median(_ a: [Double]) -> Double { a.isEmpty ? -1 : a.sorted()[a.count / 2] }
        let toFirstToken = firstToken.map { Clock.ms(tRequest, $0) } ?? -1
        let toFirstReady = firstReady.map { Clock.ms(tRequest, $0) } ?? -1
        let captureToFirstToken = firstToken.map { Clock.ms(tTurn, $0) } ?? -1
        let pictureToReady = firstReady.map { Clock.ms(frame.frameQpc, $0) } ?? -1
        let total = Clock.since(tTurn)
        log.event("turn", [
            "turn": turn, "frame_id": frame.frameId, "capture_ms": frame.totalMs, "copy_ms": frame.copyMs,
            "scale_ms": frame.scaleMs, "encode_ms": frame.encodeMs, "jpeg_kb": frame.jpeg.count / 1024,
            "image": "\(frame.width)x\(frame.height)", "frame_age_ms": frameAgeMs, "monitor": monitorAtFrame,
            "offer_to_answer_ms": backend.connectMs ?? -1,
            "request_to_first_token_ms": toFirstToken, "request_to_first_ready_ms": toFirstReady,
            "capture_to_first_accepted_token_ms": captureToFirstToken, "picture_to_ready_ms": pictureToReady,
            "accepted_to_action_ms_median": median(acceptedToAction), "input_ms": inputMs, "actions": actions, "turn_ms": total,
        ])
        for (k, v) in [("capture_ms", frame.totalMs), ("capture_to_first_accepted_token_ms", captureToFirstToken),
                       ("picture_to_ready_ms", pictureToReady), ("accepted_to_action_ms", median(acceptedToAction))] where v >= 0 {
            activitySink?(k, v)
        }
        say("Runde \(turn + 1): Aufnahme \(fmt(frame.totalMs)) ms (\(frame.jpeg.count / 1024) KB) | Bild→1. Token \(fmt(captureToFirstToken)) ms"
            + " | Bild→1. Befehl bereit \(fmt(pictureToReady)) ms | bereit→Aktion (Median) \(fmt(median(acceptedToAction), 1)) ms"
            + " | Eingabe \(fmt(inputMs, 1)) ms | Runde \(fmt(total)) ms")
        hotkeyAtStepEnd = uiSettle
        turnEndedWithSettle = endsWithSettle
        lastTurnHadInput = actions > 0
        let summary = "Runde \(turn + 1): " + results.map { $0.line }.joined(separator: "; ")
        return (end, summary, TurnCarry(results: results, zoom: zoom, checkLookahead: checkLookahead))
    }

    private func confirm(_ question: String) -> Bool {
        let ok: Bool
        if let auto = config.autoConfirm { ok = auto }
        else {
            UI.shared.setStatus("Zuruf wartet auf deine Bestätigung")
            ok = askUser(question)
        }
        log.event("confirm", ["question": question, "answer": ok])
        say("  Bestätigung „\(question)“: \(ok ? "ja" : "nein")")
        return ok
    }
}
