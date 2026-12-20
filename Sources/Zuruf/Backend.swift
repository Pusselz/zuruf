import WinSDK
import Foundation

/// Result of one command, sent back to the model with the next picture
/// (Skydive: "command results" together with the next frame).
struct CommandResult {
    let id: Int
    let text: String
    /// ok, stale, blocked, declined, error, cancelled, info
    let status: String
    let detail: String
    var line: String { "#\(id) \(status): \(text)" + (detail.isEmpty ? "" : " – \(detail)") }
}

/// Extra image, e.g. the zoomed view after "inspect".
struct ExtraImage {
    let label: String
    let jpeg: [UInt8]
    let width: Int
    let height: Int
}

/// What the model gets for one turn.
struct TurnRequest {
    let task: String
    let turn: Int
    let imageJPEG: [UInt8]
    let imageWidth: Int
    let imageHeight: Int
    let frameId: UInt64
    /// Short text of what happened in earlier turns (executed, skipped, errors).
    let history: [String]
    /// Results of the previous turn's commands, in order.
    let results: [CommandResult]
    let extraImages: [ExtraImage]
    /// Saved tasks and notes from the task store (sent at session start).
    let memory: String
    /// New instructions from the user since the last turn (typed while the task runs).
    let instructions: [String]
    /// 1-based number of the monitor in the main picture, and how many there are.
    let activeMonitor: Int
    let monitorCount: Int
    /// Small pictures of the other monitors (Skydive: further monitors as previews).
    let previews: [ExtraImage]
    /// Screen point (physical px) -> image point. For the mock backend.
    let screenToImage: (Int, Int) -> (Int, Int)
    /// Areas of all monitors (index 0 = monitor 1), for the live client's layout text.
    var monitorRects: [ScreenRect] = []
}

/// A model backend streams plain text. Each line is one command.
/// onText returns false when the agent wants the stream to stop early.
protocol ModelBackend {
    var name: String { get }
    /// Time to set up the connection (offer -> answer), if the backend has one.
    var connectMs: Double? { get }
    func streamTurn(_ req: TurnRequest, onText: (String) -> Bool) throws
}

/// The connection to the model failed (before or during an answer).
struct ModelConnectionError: Error, CustomStringConvertible { let description: String }

/// Error handling for the model connection (model: Skydive tries again, "Trying a regular offer").
/// Rule: a turn is sent again only while no text of the answer has arrived. Then no
/// command of this turn has run. After the first text a new try could run actions twice,
/// so the error goes up and the task stops.
enum ModelRetry {
    static func stream(_ backend: ModelBackend, _ req: TurnRequest, delaysMs: [Int], shouldStop: () -> Bool,
                       onRetry: (Int, Error) -> Void, onText: (String) -> Bool) throws {
        var attempt = 0
        while true {
            var gotText = false
            do {
                try backend.streamTurn(req) { gotText = true; return onText($0) }
                return
            } catch let e as ModelConnectionError {
                if gotText { throw ModelConnectionError(description: "\(e) – kein neuer Versuch, die Antwort hatte schon begonnen") }
                guard attempt < delaysMs.count else { throw ModelConnectionError(description: "\(e) – \(attempt + 1) Versuche") }
                attempt += 1
                onRetry(attempt, e)
                let t0 = Clock.now()
                while Clock.since(t0) < Double(delaysMs[attempt - 1]) {
                    if shouldStop() { throw e }   // Esc Esc also stops the waiting
                    Sleep(20)
                }
            }
        }
    }
}

/// Own system prompt for real models (not used by the mock).
enum Prompt {
    static func system(imageWidth: Int, imageHeight: Int) -> String {
        """
        You control a Windows PC. You see a screenshot of one monitor (\(imageWidth)x\(imageHeight) px); other monitors come as small previews.
        Answer ONLY with commands, one per line, no other text. Coordinates are pixels in the screenshot.
        Commands:
          move X,Y            move the mouse
          click [X,Y] [right|middle]   click (at X,Y or at the current position)
          double [X,Y]        double click
          drag X1,Y1 X2,Y2    drag with the left button
          scroll DY[,DX]      wheel notches, DY>0 = down
          type TEXT           type the rest of the line as text
          press KEY [N]       enter, tab, esc, backspace, delete, up, down, left, right, home, end, pageup, pagedown, f1-f12, space
          hotkey A+B[+C]      e.g. ctrl+l, alt+tab, win+r
          sleep MS            pause
          settle MS           wait until the screen or the focus changes (at least 120 ms, at most MS, 1-3000)
          wait                stop here, wait for a new screenshot
          confirm TEXT        ask the user before a risky or irreversible step
          say TEXT            short status for the user
          inspect X,Y [R]     get a zoomed view around X,Y (radius R px) in the next turn
          note TEXT           remember something for later tasks
          monitor N           show monitor N in full from the next screenshot (other monitors come as small previews)
          task.finish TEXT    the task is done (TEXT = short result)
        Rules: Send several commands per answer when you are sure of the result.
        End with "wait" when you need to see the effect. Never guess passwords.
        Use confirm before sending, deleting, buying or anything that cannot be undone.
        """
    }
}

/// Free local test backend: plays a script with simulated model latency.
/// Script: turns separated by a line "---". Placeholders:
///   {{scr:X,Y}}  -> image coordinates of screen point X,Y
///   $NAME        -> value from --var NAME=VALUE
final class MockBackend: ModelBackend {
    let name = "mock"
    let connectMs: Double? = nil
    let turns: [String]
    let vars: [String: String]
    let firstTokenMs: Int
    let charsPerSecond: Int
    /// Stream Windows line ends (CRLF) instead of LF, to test the splitter end to end.
    var crlf = false
    /// Test: the first N requests fail before any text (connection error).
    var failConnect = 0
    /// Test: the next N requests fail after the first line of the answer.
    var failMidstream = 0
    private var requests = 0

    init(scriptPath: String, vars: [String: String], firstTokenMs: Int, charsPerSecond: Int) throws {
        let text = try String(contentsOfFile: scriptPath, encoding: .utf8).replacingOccurrences(of: "\r\n", with: "\n")
        var t: [String] = [], cur: [String] = []
        for line in text.split(separator: "\n", omittingEmptySubsequences: false) {
            if line.trimmingCharacters(in: .whitespaces) == "---" { t.append(cur.joined(separator: "\n")); cur = [] }
            else { cur.append(String(line)) }
        }
        t.append(cur.joined(separator: "\n"))
        turns = t
        self.vars = vars
        self.firstTokenMs = firstTokenMs
        self.charsPerSecond = max(1, charsPerSecond)
    }

    func streamTurn(_ req: TurnRequest, onText: (String) -> Bool) throws {
        var body = req.turn < turns.count ? turns[req.turn] : "task.finish Skript zu Ende"
        for (k, v) in vars { body = body.replacingOccurrences(of: "$" + k, with: v) }
        body = substituteScreenPoints(body, req)
        // A real model reads new instructions from the request; the mock confirms them.
        if !req.instructions.isEmpty { body = "say Anweisung erhalten: " + req.instructions.joined(separator: " | ") + "\n" + body }
        // ... and names the monitors it got (only with more than one monitor).
        if req.monitorCount > 1 {
            let p = req.previews.map { "\($0.label.split(separator: " ").prefix(2).joined(separator: " ")) \($0.width)x\($0.height)" }
            body = "say Monitor \(req.activeMonitor) von \(req.monitorCount), Vorschau: " + p.joined(separator: ", ") + "\n" + body
        }
        if crlf { body = body.replacingOccurrences(of: "\n", with: "\r\n") }
        requests += 1
        if requests <= failConnect {
            Sleep(DWORD(min(firstTokenMs, 50)))
            throw ModelConnectionError(description: "Verbindung zum Modell fehlgeschlagen (Test-Fehler \(requests)/\(failConnect))")
        }
        // Mid-answer failure: the answer stops after its first line.
        let cut = requests - failConnect <= failMidstream ? body.firstIndex(of: "\n").map { body.index(after: $0) } : nil
        if let cut { body = String(body[..<cut]) }
        Sleep(DWORD(firstTokenMs))
        let chunk = 6
        let perChunkMs = Double(chunk) * 1000.0 / Double(charsPerSecond)
        var idx = body.startIndex
        while idx < body.endIndex {
            let end = body.index(idx, offsetBy: chunk, limitedBy: body.endIndex) ?? body.endIndex
            if !onText(String(body[idx..<end])) { return }
            idx = end
            if perChunkMs >= 1 { Sleep(DWORD(perChunkMs)) }
        }
        if cut != nil { throw ModelConnectionError(description: "Verbindung mitten in der Antwort getrennt (Test-Fehler)") }
        _ = onText(crlf ? "\r\n" : "\n")
    }

    private func substituteScreenPoints(_ s: String, _ req: TurnRequest) -> String {
        var out = s
        while let r = out.range(of: "{{scr:") {
            guard let e = out.range(of: "}}", range: r.upperBound..<out.endIndex) else { break }
            let xy = out[r.upperBound..<e.lowerBound].split(separator: ",").compactMap { Int($0.trimmingCharacters(in: .whitespaces)) }
            var rep = "0,0"
            if xy.count == 2 { let p = req.screenToImage(xy[0], xy[1]); rep = "\(p.0),\(p.1)" }
            out.replaceSubrange(r.lowerBound..<e.upperBound, with: rep)
        }
        return out
    }
}
