import WinSDK
import Foundation

/// UTF-16 string with trailing 0 for Win32 "W" functions.
func wide(_ s: String) -> [WCHAR] { Array(s.utf16) + [0] }

func withWide<R>(_ s: String, _ body: (UnsafePointer<WCHAR>) -> R) -> R {
    let w = wide(s)
    return w.withUnsafeBufferPointer { body($0.baseAddress!) }
}

/// High-resolution clock (QueryPerformanceCounter). Same time base as the
/// native DLL and as other processes on this PC.
enum Clock {
    static let freq: Double = {
        var f = LARGE_INTEGER()
        QueryPerformanceFrequency(&f)
        return Double(f.QuadPart)
    }()
    static func now() -> Int64 {
        var t = LARGE_INTEGER()
        QueryPerformanceCounter(&t)
        return t.QuadPart
    }
    static func ms(_ a: Int64, _ b: Int64) -> Double { Double(b - a) * 1000.0 / freq }
    static func since(_ a: Int64) -> Double { ms(a, now()) }
}

func fmt(_ v: Double, _ digits: Int = 1) -> String { String(format: "%.\(digits)f", v) }

/// Thread-safe box.
final class Locked<T> {
    private var value: T
    private let lock = NSLock()
    init(_ v: T) { value = v }
    func get() -> T { lock.lock(); defer { lock.unlock() }; return value }
    func set(_ v: T) { lock.lock(); value = v; lock.unlock() }
    func update<R>(_ f: (inout T) -> R) -> R { lock.lock(); defer { lock.unlock() }; return f(&value) }
}

/// Simple log: console + JSONL file per run.
final class RunLog {
    let url: URL
    private let handle: FileHandle?
    private let lock = NSLock()

    let privateRun: Bool
    init(prefix: String, privateRun: Bool = false) {
        self.privateRun = privateRun
        if privateRun {
            url = URL(fileURLWithPath: "NUL")
            handle = nil
            return
        }
        // ZURUF_LOG_DIR: own folder (tests keep their logs out of %LOCALAPPDATA%).
        let env = ProcessInfo.processInfo.environment
        let dir = env["ZURUF_LOG_DIR"].map { URL(fileURLWithPath: $0) }
            ?? URL(fileURLWithPath: env["LOCALAPPDATA"] ?? ".").appendingPathComponent("Zuruf").appendingPathComponent("logs")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let df = DateFormatter()
        df.dateFormat = "yyyyMMdd-HHmmss"
        // Zwei Läufe in derselben Sekunde (z. B. verworfener Vorlauf und echter Auftrag) dürfen sich nicht
        // überschreiben: Datei nur neu anlegen (CREATE_NEW), sonst -2, -3 … anhängen.
        let stamp = "\(prefix)-\(df.string(from: Date()))"
        var u = dir.appendingPathComponent("\(stamp).jsonl")
        var n = 1
        while true {
            let h = withWide(u.path) { CreateFileW($0, DWORD(GENERIC_WRITE), DWORD(FILE_SHARE_READ), nil, DWORD(CREATE_NEW),
                                                   DWORD(FILE_ATTRIBUTE_NORMAL), nil) }
            if let h, h != INVALID_HANDLE_VALUE {
                CloseHandle(h)
                break
            }
            if GetLastError() != DWORD(ERROR_FILE_EXISTS) || n >= 100 {
                FileManager.default.createFile(atPath: u.path, contents: nil)   // wie bisher (Ordner fehlt o. Ä.)
                break
            }
            n += 1
            u = dir.appendingPathComponent("\(stamp)-\(n).jsonl")
        }
        url = u
        handle = try? FileHandle(forWritingTo: url)
    }

    func event(_ type: String, _ fields: [String: Any] = [:]) {
        var f = fields
        f["event"] = type
        f["t_ms"] = Double(Int(Clock.since(RunLog.start) * 10)) / 10
        guard let data = try? JSONSerialization.data(withJSONObject: f, options: [.sortedKeys]) else { return }
        lock.lock()
        handle?.write(data)
        handle?.write("\n".data(using: .utf8)!)
        lock.unlock()
    }

    static let start = Clock.now()
}

func say(_ s: String) {
    print(s)
    fflush(stdout)
}

func lastErrorText() -> String { "Win32-Fehler \(GetLastError())" }
