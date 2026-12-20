import Foundation
import WinSDK

/// The local live client owns one warm OpenAI session and one explicitly chosen
/// target. The two processes communicate over inherited anonymous pipes only.
/// Never serialize a TurnRequest: its memory, frames, titles and previews stay local.
final class OpenAIBackend: ModelBackend {
    let name = "openai"
    let connectMs: Double? = nil
    private let window: HWND
    private let pid: DWORD
    let mode: String
    private let box: [Int]
    private let input: HANDLE
    private var sent = 0
    var lookaheadValid = false
    private(set) var lookaheadAt = 0
    private(set) var observeMs = 0
    private(set) var plannedClick = false

    init(_ args: Args) throws {
        let fail = InputError(description: "OpenAI benötigt den Zuruf-Live-Client. Bitte Zuruf.cmd verwenden.")
        // Skydive-like: the whole desktop, every app. The model decides where to click.
        if args.opts["target-profile"] == "desktop" {
            guard args.command == "run", args.flags.contains("no-store"),
                  args.flags.isDisjoint(with: ["no-hooks","no-user-interrupt"]),
                  args.opts["auto-confirm"] == nil,
                  // Generated test screens never with real input.
                  args.opts["fake-screens"] == nil || args.flags.contains("dry-input"),
                  let pipe = GetStdHandle(STD_INPUT_HANDLE),
                  GetFileType(pipe) == DWORD(FILE_TYPE_PIPE) else { throw fail }
            window = GetForegroundWindow() ?? HWND(bitPattern: 1)!
            pid = 0
            mode = "desktop"
            input = pipe
            box = []
            return
        }
        guard args.command == "run", args.flags.contains("no-store"),
              args.flags.isDisjoint(with: ["no-hooks","no-user-interrupt","dry-input"]),
              args.opts["auto-confirm"] == nil, args.opts["fake-screens"] == nil,
              let value = args.opts["target-hwnd"].flatMap(UInt.init), let h = HWND(bitPattern: value),
              let p = args.opts["target-pid"].flatMap(UInt32.init), p > 0,
              let profile = args.opts["target-profile"], ["paint","fullscreen","game","window"].contains(profile),
              let pipe = GetStdHandle(STD_INPUT_HANDLE),
              GetFileType(pipe) == DWORD(FILE_TYPE_PIPE) else { throw fail }
        window = h
        pid = p
        mode = profile
        input = pipe
        let parts = (args.opts["paint-box"] ?? "").split(separator: ",", omittingEmptySubsequences: false)
        box = parts.compactMap { Int($0) }
        if profile == "paint" {
            guard parts.count == 4, box.count == 4, box.allSatisfy({ (-100_000...100_000).contains($0) }),
                  box[2] > box[0], box[3] > box[1] else { throw fail }
        }
        guard matches() else { throw fail }
    }

    private func matches() -> Bool {
        if mode == "desktop" { return true }
        guard GetForegroundWindow() == window, IsWindowVisible(window), !IsIconic(window) else { return false }
        var actual: DWORD = 0
        GetWindowThreadProcessId(window, &actual)
        guard actual == pid else { return false }
        let kind = Safety.className(window)
        if mode == "window" { return !Safety.consoleClasses.contains(kind) && !Safety.isElevated(windowOf: window) }
        if mode == "paint" { return kind == "MSPaintApp" }
        return kind == "Chrome_WidgetWin_1" && windowTitle(window).lowercased().contains("password game")
    }

    func monitorIndex(_ screens: [ScreenRect]) -> Int? {
        var r = RECT()
        // Desktop: the monitor of the window the user worked in last, else the main monitor.
        if mode == "desktop" { return GetWindowRect(window, &r) ? monitorOf(r, screens) ?? 0 : 0 }
        guard GetWindowRect(window, &r) else { return nil }
        return monitorOf(r, screens)
    }

    private func monitorOf(_ r: RECT, _ screens: [ScreenRect]) -> Int? {
        let x = (Int(r.left) + Int(r.right)) / 2, y = (Int(r.top) + Int(r.bottom)) / 2
        return screens.firstIndex { x >= $0.x && y >= $0.y && x < $0.x + $0.w && y < $0.y + $0.h }
    }

    func permitsPoint(_ p: (Int, Int)) -> Bool {
        if mode == "desktop" { return true }
        guard (-100_000...100_000).contains(p.0), (-100_000...100_000).contains(p.1),
              matches(), rootWindow(at: p) == window else { return false }
        if mode == "window" { return true }
        return mode == "paint" && p.0 >= box[0] && p.0 < box[2] && p.1 >= box[1] && p.1 < box[3]
    }

    func permits(_ command: Command, points: [(Int, Int)]) -> Bool {
        // Desktop: no window lock and no key list. The agent's own local checks
        // (Esc Esc, user input, admin windows, freshness, confirm) still apply.
        if mode == "desktop" { return true }
        guard matches() else { return false }
        if mode == "window" {
            switch command {
            case .stroke, .move, .click: return !points.isEmpty && points.allSatisfy(permitsPoint)
            case .scroll:
                var p = POINT()
                return GetCursorPos(&p) && permitsPoint((Int(p.x),Int(p.y)))
            default: return Self.allowedKey(command)
            }
        }
        switch command {
        case .stroke: return mode == "paint" && !points.isEmpty && points.allSatisfy(permitsPoint)
        case .press("f11", 1): return mode == "fullscreen"
        case .hotkey(["ctrl", "a"]): return mode == "game"
        case let .type(s): return mode == "game" && Self.safeGameText(s)
        default: return false
        }
    }

    static func allowedKey(_ cmd: Command) -> Bool {
        switch cmd {
        case let .press(k,n):
            return n <= 12 && !KeyMap.isModifier(k) && !["printscreen","insert","f12"].contains(k)
        case let .hotkey(keys):
            let combo = KeyMap.comboText(keys)
            return !keys.contains("win") && !keys.contains("insert") && !keys.contains("printscreen") &&
                !["alt+tab","alt+esc","alt+space","ctrl+esc","ctrl+v","ctrl+shift+v","ctrl+alt+v","ctrl+alt+delete"].contains(combo)
        case let .type(s):
            return s.utf8.count <= 2500 && s.unicodeScalars.allSatisfy {
                !CharacterSet.controlCharacters.contains($0) && !CharacterSet.newlines.contains($0)
            }
        default: return false
        }
    }

    static func safeGameText(_ s: String) -> Bool {
        (1...140).contains(s.utf8.count) && s.unicodeScalars.allSatisfy {
            !CharacterSet.controlCharacters.contains($0) && !CharacterSet.newlines.contains($0)
        }
    }

    private struct Reply: Decodable {
        let turn: Int
        let action: String
        let strokes: [[[Int]]]?
        let text: String?
        let commands: [String]?
        let lookahead: Bool?
        let observeMs: Int?
        let plannedClick: Bool?
        let bounds: [Int]?
        let size: [Int]?
    }

    /// Bytes after the last line break (the next line has begun already).
    private var pending = [UInt8]()

    /// One line from the live client, with its line break. Throws on stop, lost target,
    /// closed pipe, time over or a line longer than 64 KB.
    private func readLine(timeoutMs: Double) throws -> [UInt8] {
        var line = pending
        pending = []
        let t = Clock.now()
        while true {
            if let nl = line.firstIndex(of: 10) {
                pending = Array(line[(nl + 1)...])
                guard nl < 65536 else { break }
                return Array(line[...nl])
            }
            guard line.count < 65536, Clock.since(t) < timeoutMs else { break }
            if InterruptMonitor.shared.reason.get() != nil || !matches() {
                throw InputError(description: "Live-Ziel oder Freigabe verloren")
            }
            var available: DWORD = 0
            guard PeekNamedPipe(input, nil, 0, nil, &available, nil) else { break }
            if available == 0 { Sleep(1); continue }
            var data = [UInt8](repeating: 0, count: min(4096, Int(available)))
            var count: DWORD = 0
            let ok = data.withUnsafeMutableBytes { raw in
                ReadFile(input, raw.baseAddress, DWORD(raw.count), &count, nil)
            }
            guard ok && count > 0 else { break }
            line.append(contentsOf: data.prefix(Int(count)))
        }
        throw ModelConnectionError(description: "OpenAI-Client hat keine vollständige Antwort gesendet")
    }

    private func readReply() throws -> Reply {
        // Desktop: an approval card may be open during a model step. Meanwhile the live client
        // sends {"hold": true|false}: your keys do not interrupt while the card is open.
        let monitor = InterruptMonitor.shared
        defer { if mode == "desktop" { monitor.keysHeld.set(false) } }
        while true {
            let line = try readLine(timeoutMs: mode == "desktop" ? 300_000 : 35_000)
            if mode == "desktop", let hold = Self.parseHold(line) {
                monitor.keysHeld.set(hold)
                say("  Live-Karte \(hold ? "offen: Tasten unterbrechen nicht" : "zu")")
                continue
            }
            // Verspätete Unterbrechung (die Runde ist schon vorbei): ohne Wirkung.
            if mode == "desktop", Self.parseInterrupt(line) { continue }
            guard let reply = try? JSONDecoder().decode(Reply.self, from: Data(line)) else {
                throw InputError(description: "Ungültige Live-Antwort")
            }
            return reply
        }
    }

    /// Pure check of an intermediate line {"hold": true|false} (self-test). nil = not a hold line
    /// (also when it carries turn/action: that is a model answer).
    static func parseHold(_ line: [UInt8]) -> Bool? {
        struct Hold: Decodable { let hold: Bool; let turn: Int?; let action: String? }
        guard let h = try? JSONDecoder().decode(Hold.self, from: Data(line)), h.turn == nil, h.action == nil else { return nil }
        return h.hold
    }

    /// Live guard: the answer to ZURUF_GUARD number `id`. Everything unclear is a "no".
    func guardReply(id: Int, timeoutMs: Double = 180_000) -> (ok: Bool, why: String, card: Bool) {
        lastGuardRetry = false
        do {
            while true {
                let line = try readLine(timeoutMs: timeoutMs)
                // Unterbrechung während der Frage: merken; die eigentliche Antwort folgt noch.
                if Self.parseInterrupt(line) { interruptSeen = true; continue }
                lastGuardRetry = Self.parseGuardRetry(line, id: id)
                return Self.parseGuard(line, id: id)
            }
        } catch { return (false, "keine Freigabe: \(error)", false) }
    }

    /// Die letzte Antwort war ein Nein mit "retry": true. Die Eingabe ist nur zurückgehalten (der Nutzer spricht
    /// noch oder hat korrigiert): die Runde endet, der Lauf geht mit einem neuen Bild weiter.
    private(set) var lastGuardRetry = false

    /// Pure check (self-test): {"guard": id, "ok": false, "retry": true}. Ein Ja ist nie "retry".
    static func parseGuardRetry(_ line: [UInt8], id: Int) -> Bool {
        struct R: Decodable { let `guard`: Int; let ok: Bool; let retry: Bool? }
        guard let r = try? JSONDecoder().decode(R.self, from: Data(line)) else { return false }
        return r.guard == id && !r.ok && r.retry == true
    }

    /// Zuruf Live hat {"interrupt": true} geschickt: der Rest dieser Runde ist überholt.
    private var interruptSeen = false

    /// Pure check of an interrupt line {"interrupt": true} (self-test). Zeilen mit turn/action/guard/hold sind keine.
    static func parseInterrupt(_ line: [UInt8]) -> Bool {
        struct I: Decodable { let interrupt: Bool; let turn: Int?; let action: String?; let `guard`: Int?; let hold: Bool? }
        guard let i = try? JSONDecoder().decode(I.self, from: Data(line)),
              i.turn == nil, i.action == nil, i.guard == nil, i.hold == nil else { return false }
        return i.interrupt
    }

    /// Pure (self-test): nimmt vollständige Unterbrechungs-Zeilen aus dem Puffer; alle anderen Zeilen und ein
    /// angefangener Rest bleiben in ihrer Reihenfolge liegen. true = mindestens eine Unterbrechung.
    static func takeInterrupts(_ buffer: inout [UInt8]) -> Bool {
        var found = false
        var rest = [UInt8]()
        var start = 0
        while let nl = buffer[start...].firstIndex(of: 10) {
            let line = Array(buffer[start...nl])
            if parseInterrupt(line) { found = true } else { rest.append(contentsOf: line) }
            start = nl + 1
        }
        rest.append(contentsOf: buffer[start...])
        buffer = rest
        return found
    }

    /// Ohne zu warten: hat Zuruf Live diese Runde unterbrochen? Gilt bis zum nächsten Bild.
    func pollInterrupt() -> Bool {
        guard mode == "desktop" else { return false }
        if interruptSeen { return true }
        var available: DWORD = 0
        while pending.count < 65536, PeekNamedPipe(input, nil, 0, nil, &available, nil), available > 0 {
            var data = [UInt8](repeating: 0, count: min(4096, Int(available)))
            var count: DWORD = 0
            let ok = data.withUnsafeMutableBytes { raw in ReadFile(input, raw.baseAddress, DWORD(raw.count), &count, nil) }
            guard ok && count > 0 else { break }
            pending.append(contentsOf: data.prefix(Int(count)))
        }
        if Self.takeInterrupts(&pending) { interruptSeen = true }
        return interruptSeen
    }

    /// Pure check of one answer line {"guard": id, "ok": bool, "why": text, "card": bool} (self-test).
    /// card = a card was shown and approved with the key (missing = false).
    static func parseGuard(_ line: [UInt8], id: Int) -> (ok: Bool, why: String, card: Bool) {
        struct GuardReply: Decodable { let `guard`: Int; let ok: Bool; let why: String?; let card: Bool? }
        guard let r = try? JSONDecoder().decode(GuardReply.self, from: Data(line)) else { return (false, "ungültige Freigabe-Antwort", false) }
        guard r.guard == id else { return (false, "Freigabe-Antwort gehört zu #\(r.guard), erwartet #\(id)", false) }
        return (r.ok, r.why ?? "", r.card ?? false)
    }

    /// Desktop: send the picture the agent just took (same frame id as the
    /// freshness check) to the live client; it answers with command lines in
    /// picture pixels, or with "done" and the answer text.
    private func desktopTurn(_ req: TurnRequest, onText: (String) -> Bool) throws {
        let report: [String: Any] = [
            "turn": req.turn, "profile": mode, "task": req.task,
            "results": req.results.map { $0.status },
            "details": req.results.map { $0.line },
            "image": Data(req.imageJPEG).base64EncodedString(),
            "lookaheadValid": lookaheadValid,
            "width": req.imageWidth, "height": req.imageHeight,
            "monitor": req.activeMonitor, "monitors": req.monitorCount,
            "layout": req.monitorRects.map { [$0.x, $0.y, $0.w, $0.h] },
            // Vordergrundfenster mit höheren Rechten: Zuruf Live sagt es dem Modell (erst ein normales Fenster holen).
            "admin": GetForegroundWindow().map(Safety.aboveOwnIntegrity(windowOf:)) ?? false,
        ]
        let data = try JSONSerialization.data(withJSONObject: report)
        interruptSeen = false   // neues Bild: eine Unterbrechung galt der Runde davor
        say("ZURUF_OPENAI " + String(decoding: data, as: UTF8.self))
        let reply = try readReply()
        let invalid = InputError(description: "Live-Antwort ungültig")
        guard reply.turn == req.turn else { throw invalid }
        var lines: [String] = []
        switch reply.action {
        case "done":
            lines = ["finish " + (reply.text ?? "").replacingOccurrences(of: "\n", with: " ")]
        case "view":
            guard let cmds = reply.commands, cmds.count <= 40 else { throw invalid }
            for line in cmds {
                guard !line.contains(where: { $0.isNewline }), line.utf8.count < 4000,
                      case .success? = CommandParser.parse(line) else { throw invalid }
                lines.append(line)
            }
        default: throw invalid
        }
        let arrows = ["press up", "press down", "press left", "press right"]
        let clicks = !lines.isEmpty && lines.allSatisfy {
            guard case .success(.click(.some, .some, .left, 1))? = CommandParser.parse($0) else { return false }
            return true
        }
        if reply.lookahead == true {
            if clicks && lines.count >= 2 { lookaheadAt = lines.count - 1 }
            else if lines.count >= 3 && lines.allSatisfy(arrows.contains) { lookaheadAt = lines.count / 2 }
        }
        if reply.plannedClick == true {
            guard lookaheadValid, clicks, lines.count == 1 else { throw invalid }
            plannedClick = true
        }
        if lines.isEmpty { observeMs = min(1500, max(0, reply.observeMs ?? 0)) }
        defer { lookaheadAt = 0; observeMs = 0; plannedClick = false }
        for line in lines {
            if !onText(line + "\n") { return }
        }
        if reply.action == "view" { _ = onText("wait\n") }
    }

    func streamTurn(_ req: TurnRequest, onText: (String) -> Bool) throws {
        if mode == "desktop" { return try desktopTurn(req, onText: onText) }
        guard matches() else { throw InputError(description: "Live-Fenster nicht mehr im Vordergrund") }
        let report: [String: Any] = [
            "turn": req.turn, "profile": mode, "task": req.task, "results": req.results.map { $0.status }
        ]
        let data = try JSONSerialization.data(withJSONObject: report)
        say("ZURUF_OPENAI " + String(decoding: data, as: UTF8.self))
        let reply = try readReply()
        let invalid = InputError(description: "Live-Schritt ungültig oder Ergebnis nicht bestätigt")
        guard reply.turn == req.turn else { throw invalid }
        var commands: [Command] = []
        switch (mode, reply.action) {
        case ("window", "observed") where sent == 0:
            commands = [.finish("Fensterzustand geprüft – keine Eingabe nötig")]
        case (_, "verified"):
            guard sent > 0, req.turn > 0,
                  req.results.allSatisfy({ ["ok", "info"].contains($0.status) }) else { throw invalid }
            commands = [.finish("Live-Zielzustand im Fenster bestätigt")]
        case ("window", "view"):
            guard let lines = reply.commands, (1...6).contains(lines.count),
                  let s = reply.size, s.count == 2, s.allSatisfy({ (1...4096).contains($0) }) else { throw invalid }
            var r = RECT()
            guard GetWindowRect(window, &r), reply.bounds == [Int(r.left),Int(r.top),Int(r.right),Int(r.bottom)] else { throw invalid }
            func map(_ x: Int,_ y: Int) throws -> (Int,Int) {
                guard (0..<s[0]).contains(x), (0..<s[1]).contains(y) else { throw invalid }
                let px = Int(r.left) + (2*x+1) * Int(r.right-r.left) / (2*s[0])
                let py = Int(r.top) + (2*y+1) * Int(r.bottom-r.top) / (2*s[1])
                guard permitsPoint((px,py)) else { throw invalid }
                let p = req.screenToImage(px,py)
                guard (0..<req.imageWidth).contains(p.0), (0..<req.imageHeight).contains(p.1) else { throw invalid }
                return p
            }
            for line in lines {
                guard !line.contains(where: { $0.isNewline }), line.utf8.count < 2700,
                      case let .success(cmd)? = CommandParser.parse(line) else { throw invalid }
                switch cmd {
                case let .move(x,y):
                    let p = try map(x,y)
                    commands.append(.move(x:p.0,y:p.1))
                case let .click(x?,y?,button,count):
                    let p = try map(x,y)
                    commands.append(.click(x:p.0,y:p.1,button:button,count:count))
                case let .drag(x1,y1,x2,y2):
                    var points: [StrokePoint] = []
                    let a = try map(x1,y1), b = try map(x2,y2)
                    for i in 0...24 {
                        points.append(StrokePoint(x:a.0+(b.0-a.0)*i/24,y:a.1+(b.1-a.1)*i/24))
                    }
                    commands.append(.stroke(points))
                case .scroll: commands.append(cmd)
                case let .sleep(t) where t <= 1200: commands.append(cmd)
                case let .settle(t) where t <= 1200: commands.append(cmd)
                default:
                    guard Self.allowedKey(cmd) else { throw invalid }
                    commands.append(cmd)
                }
            }
        case ("fullscreen", "fullscreen") where sent == 0:
            commands = [.press(key: "f11", repeatCount: 1)]
        case ("game", "replace"):
            guard let text = reply.text, Self.safeGameText(text) else { throw invalid }
            commands = [.hotkey(["ctrl", "a"]), .type(text)]
        case ("paint", "draw") where sent == 0:
            guard let strokes = reply.strokes, (1...60).contains(strokes.count),
                  strokes.reduce(0, { $0 + $1.count }) <= 2200 else { throw invalid }
            for stroke in strokes {
                guard (2...256).contains(stroke.count) else { throw invalid }
                let points = try stroke.map { point -> StrokePoint in
                    guard point.count == 2, permitsPoint((point[0], point[1])) else { throw invalid }
                    let (x,y) = req.screenToImage(point[0],point[1])
                    guard (0..<req.imageWidth).contains(x), (0..<req.imageHeight).contains(y) else { throw invalid }
                    return StrokePoint(x: x, y: y)
                }
                commands.append(.stroke(points))
            }
        default: throw invalid
        }
        for cmd in commands {
            if !onText(cmd.text + "\n") { return }
            if cmd.sendsInput { sent += 1 }
        }
        _ = onText("wait\n")
    }
}
