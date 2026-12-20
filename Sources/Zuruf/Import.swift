import Foundation

/// Task import in Zuruf's own format (model: Skydive's table `task_imports`).
/// File: UTF-8 JSON
///   { "format": "zuruf-tasks", "version": 1,
///     "tasks": [ { "prompt": "…", "status": "finished", "created_at": "2026-12-01T10:00:00Z",
///                  "result": "…", "notes": ["…"] } ] }
/// Rules: the whole file is checked first; one bad entry = nothing is written.
/// The same file (same bytes) is imported only once.
struct ImportedTask: Equatable {
    let prompt: String
    let status: String
    let createdAt: String
    let result: String
    let notes: [String]
}

enum TaskImport {
    static let allowedStatus: Set<String> = ["finished", "aborted", "declined", "blocked", "max_turns", "failed", "interrupted"]
    static let maxBytes = 5 * 1024 * 1024
    static let maxTasks = 1000
    static let maxText = 10_000
    static let maxNotes = 20

    private struct File: Decodable {
        let format: String
        let version: Int
        let tasks: [Entry]
    }
    private struct Entry: Decodable {
        let prompt: String
        let status: String
        let created_at: String?
        let result: String?
        let notes: [String]?
    }

    static func parse(_ data: [UInt8], now: String) -> Result<[ImportedTask], InputError> {
        func bad(_ s: String) -> Result<[ImportedTask], InputError> { .failure(InputError(description: s)) }
        if data.count > maxBytes { return bad("Datei zu groß (max. \(maxBytes / 1024 / 1024) MB)") }
        let f: File
        do { f = try JSONDecoder().decode(File.self, from: Data(data)) }
        catch { return bad("kein gültiges Import-JSON (\(shortReason(error)))") }
        guard f.format == "zuruf-tasks" else { return bad("format muss \"zuruf-tasks\" sein") }
        guard f.version == 1 else { return bad("version \(f.version) unbekannt (nur 1)") }
        guard !f.tasks.isEmpty else { return bad("keine Aufgaben in der Datei") }
        guard f.tasks.count <= maxTasks else { return bad("zu viele Aufgaben (max. \(maxTasks))") }
        let iso = ISO8601DateFormatter()
        var out: [ImportedTask] = []
        for (i, e) in f.tasks.enumerated() {
            let n = "Aufgabe \(i + 1)"
            let prompt = e.prompt.trimmingCharacters(in: .whitespacesAndNewlines)
            if prompt.isEmpty { return bad("\(n): prompt ist leer") }
            if prompt.count > maxText || (e.result ?? "").count > maxText { return bad("\(n): Text zu lang (max. \(maxText) Zeichen)") }
            if !allowedStatus.contains(e.status) {
                return bad("\(n): status \"\(e.status)\" nicht erlaubt (erlaubt: \(allowedStatus.sorted().joined(separator: ", ")))")
            }
            if let c = e.created_at, iso.date(from: c) == nil { return bad("\(n): created_at \"\(c)\" ist kein ISO-8601-Zeitpunkt") }
            let notes = (e.notes ?? []).map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            if notes.count > maxNotes { return bad("\(n): zu viele Notizen (max. \(maxNotes))") }
            if notes.contains(where: { $0.isEmpty || $0.count > maxText }) { return bad("\(n): Notiz leer oder zu lang") }
            out.append(ImportedTask(prompt: prompt, status: e.status, createdAt: e.created_at ?? now, result: e.result ?? "", notes: notes))
        }
        return .success(out)
    }

    /// FNV-1a 64 of the file bytes: finds a second import of the same file (not a security check).
    static func fingerprint(_ data: [UInt8]) -> String {
        var h: UInt64 = 0xcbf29ce484222325
        for b in data { h = (h ^ UInt64(b)) &* 0x100000001b3 }
        return String(format: "%016llx", h)
    }

    private static func shortReason(_ e: Error) -> String {
        switch e {
        case DecodingError.keyNotFound(let k, let c): return "Feld \"\(k.stringValue)\" fehlt" + path(c)
        case DecodingError.typeMismatch(_, let c), DecodingError.valueNotFound(_, let c): return "falscher Typ" + path(c)
        case DecodingError.dataCorrupted: return "JSON kaputt"
        default: return "\(e)"
        }
    }
    private static func path(_ c: DecodingError.Context) -> String {
        let p = c.codingPath.map { $0.intValue.map { "[\($0)]" } ?? $0.stringValue }.joined(separator: ".")
        return p.isEmpty ? "" : " bei \(p)"
    }
}
