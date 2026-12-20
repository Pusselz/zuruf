import Foundation

struct StrokePoint: Equatable {
    let x: Int
    let y: Int
}

/// One command = one line of model output. Coordinates are in image space
/// (pixels of the screenshot the model saw).
enum Command: Equatable {
    case move(x: Int, y: Int)
    case click(x: Int?, y: Int?, button: MouseButton, count: Int)
    case drag(x1: Int, y1: Int, x2: Int, y2: Int)
    case stroke([StrokePoint])
    case scroll(dy: Int, dx: Int)
    case type(String)
    case press(key: String, repeatCount: Int)   // key = canonical name
    case hotkey([String])                       // canonical names, as written (order kept)
    case sleep(ms: Int)
    case settle(maxMs: Int)                     // wait for a visible change or a new focus (120 ms … maxMs)
    case wait
    case inspect(x: Int, y: Int, radius: Int)   // ask for a zoomed view (next turn)
    case confirm(String)
    case say(String)
    case note(String)                           // stored in the task store, sent back next time
    case monitor(Int)                           // 1-based: show this monitor in full from the next picture
    case finish(String)

    /// Commands that send input to Windows.
    var sendsInput: Bool {
        switch self {
        case .move, .click, .drag, .stroke, .scroll, .type, .press, .hotkey: return true
        default: return false
        }
    }

    /// All points in image space (for bounds and freshness checks).
    var points: [(Int, Int)] {
        switch self {
        case let .move(x, y): return [(x, y)]
        case let .click(x?, y?, _, _): return [(x, y)]
        case let .drag(x1, y1, x2, y2): return [(x1, y1), (x2, y2)]
        case let .stroke(pts): return pts.map { ($0.x, $0.y) }
        case let .inspect(x, y, _): return [(x, y)]
        default: return []
        }
    }

    /// Target point in image space, if the command has one.
    var point: (Int, Int)? { points.first }

    var text: String {
        switch self {
        case let .move(x, y): return "move \(x),\(y)"
        case let .click(x, y, b, c):
            var s = c == 2 ? "double" : "click"
            if let x = x, let y = y { s += " \(x),\(y)" }
            if b != .left { s += " \(b.rawValue)" }
            return s
        case let .drag(a, b, c, d): return "drag \(a),\(b) \(c),\(d)"
        case let .stroke(pts): return "stroke " + pts.map { "\($0.x),\($0.y)" }.joined(separator: " ")
        case let .scroll(dy, dx): return dx == 0 ? "scroll \(dy)" : "scroll \(dy),\(dx)"
        case let .type(t): return "type \(t)"
        case let .press(k, n): return n == 1 ? "press \(k)" : "press \(k) \(n)"
        case let .hotkey(keys): return "hotkey \(keys.joined(separator: "+"))"
        case let .sleep(ms): return "sleep \(ms)"
        case let .settle(ms): return "settle \(ms)"
        case .wait: return "wait"
        case let .inspect(x, y, r): return "inspect \(x),\(y) \(r)"
        case let .confirm(t): return "confirm \(t)"
        case let .say(t): return "say \(t)"
        case let .note(t): return "note \(t)"
        case let .monitor(n): return "monitor \(n)"
        case let .finish(t): return "task.finish \(t)"
        }
    }
}

enum MouseButton: String { case left, right, middle }

struct ParseError: Error, Equatable { let line: String; let reason: String }

/// Strict parser: anything unclear is an error, nothing is guessed or clamped
/// silently. The error text goes back to the model in the next turn.
enum CommandParser {
    static let maxRepeat = 50
    static let maxSleepMs = 10_000
    static let maxScroll = 50

    /// Parses one line (without line break). Returns nil for empty lines,
    /// comments (#) and Markdown fences (```).
    static func parse(_ raw: String) -> Result<Command, ParseError>? {
        // Only leading blanks go; trailing blanks can be part of a "type" text.
        let line = String(raw.drop(while: { $0 == " " || $0 == "\t" }))
        if line.trimmingCharacters(in: .whitespaces).isEmpty || line.hasPrefix("#") || line.hasPrefix("```") { return nil }
        // Verb = up to the first space or tab. The rest is kept exactly (for type).
        let sepIdx = line.firstIndex(where: { $0 == " " || $0 == "\t" })
        let verb = String(sepIdx.map { line[..<$0] } ?? Substring(line)).lowercased()
        var rest = sepIdx.map { String(line[line.index(after: $0)...]) } ?? ""
        let fail = { (r: String) in Result<Command, ParseError>.failure(ParseError(line: line, reason: r)) }
        let args = rest.split(whereSeparator: { $0 == " " || $0 == "\t" }).map(String.init)

        switch verb {
        case "move":
            guard let p = singlePoint(rest) else { return fail("move braucht genau einen Punkt X,Y") }
            return .success(.move(x: p.0, y: p.1))

        case "click", "double", "rightclick":
            var p: (Int, Int)? = nil
            var button: MouseButton? = verb == "rightclick" ? .right : nil
            var count = verb == "double" ? 2 : 1
            for a in mergePointTokens(args) {
                if let q = point(a) {
                    if p != nil { return fail("mehr als ein Punkt") }
                    p = q
                } else if let b = MouseButton(rawValue: a.lowercased()) {
                    if button != nil { return fail("mehr als eine Maustaste") }
                    button = b
                } else if a.lowercased() == "double" {
                    if count == 2 { return fail("'double' doppelt") }
                    count = 2
                } else if a.contains(",") || Int(a) != nil {
                    return fail("Punkt muss X,Y aus zwei ganzen Zahlen sein ('\(a)')")
                } else {
                    return fail("unbekanntes Argument '\(a)'")
                }
            }
            return .success(.click(x: p?.0, y: p?.1, button: button ?? .left, count: count))

        case "drag":
            let pts = mergePointTokens(args)
            guard pts.count == 2, let a = point(pts[0]), let b = point(pts[1]) else {
                return fail("drag braucht genau zwei Punkte X1,Y1 X2,Y2")
            }
            return .success(.drag(x1: a.0, y1: a.1, x2: b.0, y2: b.1))

        case "stroke":
            guard (2...256).contains(args.count) else { return fail("stroke braucht 2 bis 256 Punkte") }
            var points: [StrokePoint] = []
            for token in args {
                guard let p = point(token), p.0 >= 0, p.1 >= 0 else { return fail("stroke: Punkt X,Y erwartet") }
                points.append(StrokePoint(x: p.0, y: p.1))
            }
            return .success(.stroke(points))

        case "scroll":
            let parts = rest.split(separator: ",", omittingEmptySubsequences: false)
                .map { $0.trimmingCharacters(in: .whitespaces) }
            guard (1...2).contains(parts.count), let dy = Int(parts[0]) else {
                return fail("scroll braucht DY oder DY,DX (ganze Zahlen)")
            }
            var dx = 0
            if parts.count == 2 {
                guard let v = Int(parts[1]) else { return fail("scroll: DX ist keine ganze Zahl") }
                dx = v
            }
            if dy == 0 && dx == 0 { return fail("scroll 0 bewirkt nichts") }
            if abs(dy) > maxScroll || abs(dx) > maxScroll { return fail("scroll höchstens \(maxScroll) Raster") }
            return .success(.scroll(dy: dy, dx: dx))

        case "type":
            // Keep the text exactly, only the one separator is gone.
            if rest.isEmpty { return fail("type braucht Text") }
            if rest.unicodeScalars.contains(where: { $0 == "\r" || $0 == "\n" }) { return fail("type-Text darf keinen Zeilenumbruch enthalten, Enter mit 'press enter'") }
            return .success(.type(rest))

        case "press":
            guard (1...2).contains(args.count) else { return fail("press braucht TASTE oder TASTE ANZAHL") }
            if args[0].contains("+") { return fail("Tastenkombination mit 'hotkey', nicht mit 'press'") }
            guard let k = KeyMap.canonical(args[0]) else { return fail("unbekannte Taste '\(args[0])'") }
            var n = 1
            if args.count == 2 {
                guard let v = Int(args[1]), (1...maxRepeat).contains(v) else {
                    return fail("Anzahl muss eine ganze Zahl von 1 bis \(maxRepeat) sein ('\(args[1])')")
                }
                n = v
            }
            return .success(.press(key: k, repeatCount: n))

        case "hotkey":
            let names = rest.split(separator: "+", omittingEmptySubsequences: false)
                .map { $0.trimmingCharacters(in: .whitespaces) }
            if names.contains(where: { $0.isEmpty }) { return fail("hotkey: leere Taste (Tasten mit + verbinden, z. B. ctrl+l)") }
            if names.contains(where: { $0.contains(" ") || $0.contains("\t") }) { return fail("hotkey: Tasten mit + verbinden, nicht mit Leerzeichen") }
            var keys: [String] = []
            for n in names {
                guard let c = KeyMap.canonical(n) else { return fail("unbekannte Taste '\(n)'") }
                if keys.contains(c) { return fail("Taste '\(c)' doppelt") }
                keys.append(c)
            }
            let main = keys.filter { !KeyMap.isModifier($0) }
            if main.count > 1 { return fail("hotkey: höchstens eine Taste außer Strg/Alt/Shift/Win") }
            if let m = main.first, keys.last != m { return fail("hotkey: die Haupttaste muss am Ende stehen") }
            return .success(.hotkey(keys))

        case "sleep":
            guard args.count == 1, let ms = Int(args[0]) else { return fail("sleep braucht genau eine Zahl (ms)") }
            guard (0...maxSleepMs).contains(ms) else { return fail("sleep: 0 bis \(maxSleepMs) ms") }
            return .success(.sleep(ms: ms))

        case "settle":
            guard args.count == 1, let ms = Int(args[0]) else { return fail("settle braucht genau eine Zahl (ms)") }
            guard (1...Settle.maxMs).contains(ms) else { return fail("settle: 1 bis \(Settle.maxMs) ms") }
            return .success(.settle(maxMs: ms))

        case "wait":
            if !args.isEmpty { return fail("wait hat keine Argumente (Pause: sleep MS)") }
            return .success(.wait)

        case "inspect":
            let toks = mergePointTokens(args)
            guard (1...2).contains(toks.count), let p = point(toks[0]) else { return fail("inspect braucht X,Y [RADIUS]") }
            var r = 200
            if toks.count == 2 {
                guard let v = Int(toks[1]), (20...1000).contains(v) else { return fail("inspect: Radius 20 bis 1000") }
                r = v
            }
            return .success(.inspect(x: p.0, y: p.1, radius: r))

        case "confirm":
            if rest.trimmingCharacters(in: .whitespaces).isEmpty { return fail("confirm braucht eine Frage") }
            return .success(.confirm(rest))

        case "monitor":
            guard args.count == 1, let n = Int(args[0]), (1...8).contains(n) else { return fail("monitor braucht eine Nummer 1 bis 8") }
            return .success(.monitor(n))

        case "say":
            if rest.trimmingCharacters(in: .whitespaces).isEmpty { return fail("say braucht Text") }
            return .success(.say(rest))

        case "note":
            if rest.trimmingCharacters(in: .whitespaces).isEmpty { return fail("note braucht Text") }
            if rest.count > 2000 { return fail("note höchstens 2000 Zeichen") }
            return .success(.note(rest))

        case "task.finish", "finish", "done":
            rest = rest.trimmingCharacters(in: .whitespaces)
            return .success(.finish(rest))

        default:
            return fail("unbekannter Befehl '\(verb)'")
        }
    }

    /// "X,Y" with optional spaces around the comma, nothing else.
    static func point(_ s: String) -> (Int, Int)? {
        let parts = s.split(separator: ",", omittingEmptySubsequences: false).map { $0.trimmingCharacters(in: .whitespaces) }
        guard parts.count == 2, let x = Int(parts[0]), let y = Int(parts[1]) else { return nil }
        return (x, y)
    }

    static func singlePoint(_ rest: String) -> (Int, Int)? {
        let toks = mergePointTokens(rest.split(whereSeparator: { $0 == " " || $0 == "\t" }).map(String.init))
        guard toks.count == 1 else { return nil }
        return point(toks[0])
    }

    /// Joins "10," "20" and "10" ",20" and "10" "," "20" back to "10,20".
    static func mergePointTokens(_ toks: [String]) -> [String] {
        var out: [String] = []
        var i = 0
        while i < toks.count {
            var t = toks[i]
            while (t.hasSuffix(",") || (i + 1 < toks.count && toks[i + 1].hasPrefix(","))) && i + 1 < toks.count {
                t += toks[i + 1]; i += 1
            }
            out.append(t)
            i += 1
        }
        return out
    }
}

/// Collects streamed text and emits each line as soon as it is complete.
/// This is what lets execution start before the model answer is finished.
/// Works on Unicode scalars: in Swift "\r\n" is ONE Character, so searching for
/// the Character "\n" would never find a Windows line end.
/// Line ends: LF, CRLF, lone CR, U+0085, U+2028, U+2029. CRLF split over two
/// chunks gives one line end, not two.
final class StreamingLineSplitter {
    private var current = String.UnicodeScalarView()
    private var pendingCR = false

    func feed(_ chunk: String) -> [String] {
        var lines: [String] = []
        for s in chunk.unicodeScalars {
            if pendingCR {
                pendingCR = false
                if s == "\n" { continue }  // second half of CRLF
            }
            switch s {
            case "\r":
                lines.append(String(current)); current = String.UnicodeScalarView(); pendingCR = true
            case "\n", "\u{85}", "\u{2028}", "\u{2029}":
                lines.append(String(current)); current = String.UnicodeScalarView()
            default:
                current.append(s)
            }
        }
        return lines
    }

    /// true when an unfinished line with command text is in the buffer
    /// (not blank, not a comment): used for the "begin" phase.
    var partialLooksLikeCommand: Bool {
        let t = String(current).drop(while: { $0 == " " || $0 == "\t" })
        return !t.isEmpty && !t.hasPrefix("#") && !t.hasPrefix("`")
    }

    /// End of stream: rest of the buffer as the last line.
    func finish() -> [String] {
        defer { current = String.UnicodeScalarView(); pendingCR = false }
        let rest = String(current)
        return rest.trimmingCharacters(in: .whitespaces).isEmpty ? [] : [rest]
    }
}
