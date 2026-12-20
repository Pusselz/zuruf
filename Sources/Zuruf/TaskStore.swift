import WinSDK
import CWinSQLite
import Foundation

/// Local task store, modeled on the Skydive analysis (chapter 7.2):
/// one folder per Windows account, a lock file, SQLite tables for tasks, notes,
/// counters, state, imports and a reserved connection, plus a separate activity
/// database. Own schema and code.
///
/// Protection:
/// - The folder must not be writable by any other account (lesson from the
///   "Couldn't load saved tasks" repair, chapter 6.4). Otherwise the store refuses to open.
/// - tasks.lock is held exclusively: only one Zuruf process uses the store.
/// - Task text, results and notes are encrypted with DPAPI (current user).
struct StoreError: Error, CustomStringConvertible { let description: String }

final class TaskStore: TaskMemory {
    let folder: URL
    private var db: OpaquePointer? = nil
    private var activity: OpaquePointer? = nil
    private var lockHandle: HANDLE? = nil
    private let lock = NSLock()

    static func defaultFolder() -> URL {
        let base = ProcessInfo.processInfo.environment["LOCALAPPDATA"] ?? "."
        return URL(fileURLWithPath: base).appendingPathComponent("Zuruf").appendingPathComponent("tasks")
            .appendingPathComponent("account-" + accountHash())
    }

    init(folder: URL = TaskStore.defaultFolder()) throws {
        self.folder = folder
        if !FileManager.default.fileExists(atPath: folder.path) {
            // New store folder: own protected access list, no inherited entries.
            // (Parent folders on this PC may grant write access to sandbox accounts.)
            try FileManager.default.createDirectory(at: folder.deletingLastPathComponent(), withIntermediateDirectories: true)
            try FolderSecurity.createPrivateFolder(path: folder.path)
        }
        if let foreign = try FolderSecurity.foreignWriters(path: folder.path) {
            throw StoreError(description: "Aufgaben-Speicher abgelehnt: fremdes Konto darf schreiben (\(foreign)). Ordner: \(folder.path)")
        }
        // Exclusive lock file (share mode 0), released when the process ends.
        let lockPath = folder.appendingPathComponent("tasks.lock").path
        let h = withWide(lockPath) { CreateFileW($0, DWORD(GENERIC_READ) | DWORD(GENERIC_WRITE), 0, nil, DWORD(OPEN_ALWAYS),
                                                 DWORD(FILE_ATTRIBUTE_NORMAL), nil) }
        if h == INVALID_HANDLE_VALUE {
            throw StoreError(description: "Aufgaben-Speicher wird gerade von einem anderen Zuruf-Prozess benutzt (tasks.lock)")
        }
        lockHandle = h
        db = try TaskStore.open(folder.appendingPathComponent("tasks.sqlite3").path)
        activity = try TaskStore.open(folder.appendingPathComponent("activity.sqlite3").path)
        try exec(db, """
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, prompt BLOB NOT NULL,
                status TEXT NOT NULL, outcome BLOB, backend TEXT, turns INTEGER, actions INTEGER, duration_ms REAL);
            CREATE TABLE IF NOT EXISTS note_files(id INTEGER PRIMARY KEY, task_id INTEGER, created_at TEXT NOT NULL, body BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS task_meta(task_id INTEGER NOT NULL, key TEXT NOT NULL, value TEXT, PRIMARY KEY(task_id, key));
            CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS task_imports(id INTEGER PRIMARY KEY, source TEXT, imported_at TEXT);
            CREATE TABLE IF NOT EXISTS rtc_reservation(id INTEGER PRIMARY KEY, created_at TEXT, expires_at TEXT, payload BLOB);
            """)
        // We hold the exclusive lock: a task still marked "running" belongs to a
        // Zuruf process that ended during the task.
        try exec(db, "UPDATE tasks SET status = 'interrupted' WHERE status = 'running';")
        try exec(activity, """
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS activity(ts TEXT NOT NULL, task_id INTEGER, kind TEXT NOT NULL, value REAL);
            """)
        try exec(db, "INSERT INTO state(key, value) VALUES('opened_count', '1') ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + 1;")
    }

    deinit {
        sqlite3_close(db)
        sqlite3_close(activity)
        if let h = lockHandle { CloseHandle(h) }
    }

    // MARK: tasks

    func beginTask(prompt: String, backend: String) -> Int64 {
        lock.lock(); defer { lock.unlock() }
        let sql = "INSERT INTO tasks(created_at, prompt, status, backend) VALUES(?, ?, 'running', ?)"
        _ = run(db, sql, [.text(Self.now()), .blob(DPAPI.protect(Array(prompt.utf8))), .text(backend)])
        return sqlite3_last_insert_rowid(db)
    }

    func finishTask(_ id: Int64, outcome: Outcome, stats: [String: Any]) {
        lock.lock(); defer { lock.unlock() }
        let sql = "UPDATE tasks SET status = ?, outcome = ?, turns = ?, actions = ?, duration_ms = ? WHERE id = ?"
        _ = run(db, sql, [.text(outcome.status), .blob(DPAPI.protect(Array(outcome.description.utf8))),
                          .int(Int64(stats["turns"] as? Int ?? 0)), .int(Int64(stats["actions"] as? Int ?? 0)),
                          .real(stats["duration_ms"] as? Double ?? 0), .int(id)])
    }

    func setMeta(_ id: Int64, _ key: String, _ value: String) {
        lock.lock(); defer { lock.unlock() }
        _ = run(db, "INSERT OR REPLACE INTO task_meta(task_id, key, value) VALUES(?, ?, ?)", [.int(id), .text(key), .text(value)])
    }

    func recordActivity(taskId: Int64, kind: String, value: Double) {
        lock.lock(); defer { lock.unlock() }
        _ = run(activity, "INSERT INTO activity(ts, task_id, kind, value) VALUES(?, ?, ?, ?)",
                [.text(Self.now()), .int(taskId), .text(kind), .real(value)])
    }

    /// Writes checked import entries in one transaction (all or nothing).
    /// Returns (tasks, notes); throws if the same file was imported before.
    func importTasks(_ tasks: [ImportedTask], fingerprint: String, source: String) throws -> (Int, Int) {
        lock.lock(); defer { lock.unlock() }
        let key = "fnv64:\(fingerprint) "
        if case let .int(n)? = query(db, "SELECT COUNT(*) FROM task_imports WHERE substr(source, 1, ?) = ?",
                                     [.int(Int64(key.utf8.count)), .text(key)]).first?.first, n > 0 {
            throw StoreError(description: "diese Datei wurde schon importiert")
        }
        try exec(db, "BEGIN IMMEDIATE;")
        var ok = run(db, "INSERT INTO task_imports(source, imported_at) VALUES(?, ?)", [.text(key + source), .text(Self.now())])
        let importId = sqlite3_last_insert_rowid(db)
        var notes = 0
        for t in tasks where ok {
            ok = run(db, "INSERT INTO tasks(created_at, prompt, status, outcome, backend) VALUES(?, ?, ?, ?, 'import')",
                     [.text(t.createdAt), .blob(DPAPI.protect(Array(t.prompt.utf8))), .text(t.status),
                      .blob(DPAPI.protect(Array(t.result.utf8)))])
            let id = sqlite3_last_insert_rowid(db)
            ok = ok && run(db, "INSERT INTO task_meta(task_id, key, value) VALUES(?, 'import_id', ?)", [.int(id), .text("\(importId)")])
            for n in t.notes where ok {
                ok = run(db, "INSERT INTO note_files(task_id, created_at, body) VALUES(?, ?, ?)",
                         [.int(id), .text(t.createdAt), .blob(DPAPI.protect(Array(n.utf8)))])
                notes += 1
            }
        }
        guard ok else {
            try? exec(db, "ROLLBACK;")
            throw StoreError(description: "Import abgebrochen, nichts gespeichert")
        }
        try exec(db, "COMMIT;")
        return (tasks.count, notes)
    }

    // MARK: TaskMemory

    func addNote(_ text: String, taskId: Int64) {
        lock.lock(); defer { lock.unlock() }
        _ = run(db, "INSERT INTO note_files(task_id, created_at, body) VALUES(?, ?, ?)",
                [.int(taskId), .text(Self.now()), .blob(DPAPI.protect(Array(text.utf8)))])
    }

    /// Notes and the last tasks as plain text for the model (session start).
    func memoryText(maxBytes: Int) -> String {
        lock.lock(); defer { lock.unlock() }
        var out = ""
        func add(_ s: String) -> Bool {
            if out.utf8.count + s.utf8.count + 1 > maxBytes { return false }
            out += s + "\n"; return true
        }
        for r in query(db, "SELECT created_at, body FROM note_files ORDER BY id DESC LIMIT 200") {
            guard case let .text(t)? = r.first, case let .blob(b)? = r.last,
                  let body = DPAPI.unprotect(b).map({ String(decoding: $0, as: UTF8.self) }) else { continue }
            if !add("Notiz \(t): \(body)") { return out }
        }
        for r in query(db, "SELECT created_at, prompt, status, outcome FROM tasks ORDER BY id DESC LIMIT 20") {
            guard r.count == 4, case let .text(t) = r[0], case let .blob(p) = r[1], case let .text(st) = r[2] else { continue }
            let prompt = DPAPI.unprotect(p).map { String(decoding: $0, as: UTF8.self) } ?? "?"
            var res = ""
            if case let .blob(o) = r[3], let d = DPAPI.unprotect(o) { res = String(decoding: d, as: UTF8.self) }
            if !add("Aufgabe \(t) [\(st)]: \(prompt) → \(res)") { return out }
        }
        return out
    }

    /// For "Zuruf tasks": decrypted list.
    func listing() -> [String] {
        lock.lock(); defer { lock.unlock() }
        var lines: [String] = []
        for r in query(db, "SELECT id, created_at, status, prompt, outcome, turns, actions, duration_ms FROM tasks ORDER BY id DESC LIMIT 50") {
            guard r.count == 8, case let .int(id) = r[0], case let .text(t) = r[1], case let .text(st) = r[2], case let .blob(p) = r[3] else { continue }
            let prompt = DPAPI.unprotect(p).map { String(decoding: $0, as: UTF8.self) } ?? "(nicht entschlüsselbar)"
            var res = ""
            if case let .blob(o) = r[4], let d = DPAPI.unprotect(o) { res = String(decoding: d, as: UTF8.self) }
            var extra = ""
            if case let .int(tu) = r[5], case let .int(ac) = r[6], case let .real(ms) = r[7] { extra = " (\(tu) Runden, \(ac) Aktionen, \(fmt(ms / 1000, 1)) s)" }
            lines.append("#\(id) \(t) [\(st)] \(prompt) → \(res)\(extra)")
        }
        let notes = query(db, "SELECT COUNT(*) FROM note_files").first?.first
        if case let .int(n)? = notes { lines.append("Notizen: \(n)") }
        return lines
    }

    struct HistoryEntry {
        let isNote: Bool
        let created: String
        let status: String   // task status, "note" for notes
        let text: String     // task prompt or note body
        let result: String
    }

    /// For the overlay: newest tasks first, then newest notes.
    func history(tasks: Int = 30, notes: Int = 10) -> [HistoryEntry] {
        lock.lock(); defer { lock.unlock() }
        func dec(_ v: Value) -> String? {
            if case let .blob(b) = v { return DPAPI.unprotect(b).map { String(decoding: $0, as: UTF8.self) } }
            return nil
        }
        var out: [HistoryEntry] = []
        for r in query(db, "SELECT created_at, status, prompt, outcome FROM tasks ORDER BY id DESC LIMIT ?", [.int(Int64(tasks))]) {
            guard r.count == 4, case let .text(t) = r[0], case let .text(st) = r[1] else { continue }
            out.append(HistoryEntry(isNote: false, created: t, status: st, text: dec(r[2]) ?? "(nicht entschlüsselbar)", result: dec(r[3]) ?? ""))
        }
        for r in query(db, "SELECT created_at, body FROM note_files ORDER BY id DESC LIMIT ?", [.int(Int64(notes))]) {
            guard r.count == 2, case let .text(t) = r[0] else { continue }
            out.append(HistoryEntry(isNote: true, created: t, status: "note", text: dec(r[1]) ?? "(nicht entschlüsselbar)", result: ""))
        }
        return out
    }

    /// Raw bytes of the first stored prompt (to prove it is encrypted at rest).
    func rawPromptBytes(_ id: Int64) -> [UInt8]? {
        lock.lock(); defer { lock.unlock() }
        guard case let .blob(b)? = query(db, "SELECT prompt FROM tasks WHERE id = ?", [.int(id)]).first?.first else { return nil }
        return b
    }

    // MARK: SQLite helpers

    enum Value { case int(Int64), real(Double), text(String), blob([UInt8]), null }

    private static func open(_ path: String) throws -> OpaquePointer? {
        var h: OpaquePointer? = nil
        let flags = SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE | SQLITE_OPEN_FULLMUTEX
        if sqlite3_open_v2(path, &h, flags, nil) != SQLITE_OK {
            let msg = h.map { String(cString: sqlite3_errmsg($0)) } ?? "?"
            sqlite3_close(h)
            throw StoreError(description: "SQLite öffnen fehlgeschlagen: \(msg)")
        }
        sqlite3_busy_timeout(h, 2000)
        return h
    }

    private func exec(_ h: OpaquePointer?, _ sql: String) throws {
        var err: UnsafeMutablePointer<CChar>? = nil
        if sqlite3_exec(h, sql, nil, nil, &err) != SQLITE_OK {
            let m = err.map { String(cString: $0) } ?? "?"
            sqlite3_free(err)
            throw StoreError(description: "SQLite: \(m)")
        }
    }

    private static let transient = unsafeBitCast(-1, to: sqlite3_destructor_type.self)

    private func bind(_ st: OpaquePointer?, _ args: [Value]) {
        for (i, a) in args.enumerated() {
            let idx = Int32(i + 1)
            switch a {
            case let .int(v): sqlite3_bind_int64(st, idx, v)
            case let .real(v): sqlite3_bind_double(st, idx, v)
            case let .text(v): sqlite3_bind_text(st, idx, v, -1, TaskStore.transient)
            case let .blob(v): v.withUnsafeBytes { _ = sqlite3_bind_blob(st, idx, $0.baseAddress, Int32(v.count), TaskStore.transient) }
            case .null: sqlite3_bind_null(st, idx)
            }
        }
    }

    @discardableResult
    private func run(_ h: OpaquePointer?, _ sql: String, _ args: [Value] = []) -> Bool {
        var st: OpaquePointer? = nil
        guard sqlite3_prepare_v2(h, sql, -1, &st, nil) == SQLITE_OK else { say("SQLite: \(String(cString: sqlite3_errmsg(h)))"); return false }
        defer { sqlite3_finalize(st) }
        bind(st, args)
        let rc = sqlite3_step(st)
        if rc != SQLITE_DONE && rc != SQLITE_ROW { say("SQLite: \(String(cString: sqlite3_errmsg(h)))"); return false }
        return true
    }

    private func query(_ h: OpaquePointer?, _ sql: String, _ args: [Value] = []) -> [[Value]] {
        var st: OpaquePointer? = nil
        guard sqlite3_prepare_v2(h, sql, -1, &st, nil) == SQLITE_OK else { return [] }
        defer { sqlite3_finalize(st) }
        bind(st, args)
        var rows: [[Value]] = []
        while sqlite3_step(st) == SQLITE_ROW {
            var row: [Value] = []
            for c in 0..<sqlite3_column_count(st) {
                switch sqlite3_column_type(st, c) {
                case SQLITE_INTEGER: row.append(.int(sqlite3_column_int64(st, c)))
                case SQLITE_FLOAT: row.append(.real(sqlite3_column_double(st, c)))
                case SQLITE_TEXT: row.append(.text(String(cString: sqlite3_column_text(st, c))))
                case SQLITE_BLOB:
                    let n = Int(sqlite3_column_bytes(st, c))
                    if let p = sqlite3_column_blob(st, c) { row.append(.blob(Array(UnsafeRawBufferPointer(start: p, count: n)))) }
                    else { row.append(.blob([])) }
                default: row.append(.null)
                }
            }
            rows.append(row)
        }
        return rows
    }

    private static func now() -> String {
        let f = ISO8601DateFormatter()
        return f.string(from: Date())
    }

    /// Short, stable hash of the current user's SID (folder name per account).
    static func accountHash() -> String {
        let sid = FolderSecurity.currentUserSidString() ?? "unknown"
        var h: UInt64 = 0xcbf2_9ce4_8422_2325
        for b in sid.utf8 { h ^= UInt64(b); h = h &* 0x100_0000_01b3 }
        return String(h, radix: 16)
    }
}

/// DPAPI (CryptProtectData) for the current Windows user.
enum DPAPI {
    static func protect(_ data: [UInt8]) -> [UInt8] {
        var input = data
        return input.withUnsafeMutableBufferPointer { buf -> [UInt8] in
            var inBlob = DATA_BLOB(cbData: DWORD(buf.count), pbData: buf.baseAddress)
            var outBlob = DATA_BLOB()
            guard CryptProtectData(&inBlob, nil, nil, nil, nil, DWORD(CRYPTPROTECT_UI_FORBIDDEN), &outBlob) else {
                fatalError("DPAPI protect fehlgeschlagen \(GetLastError())")  // never store plain text instead
            }
            defer { LocalFree(outBlob.pbData) }
            return Array(UnsafeBufferPointer(start: outBlob.pbData, count: Int(outBlob.cbData)))
        }
    }

    static func unprotect(_ data: [UInt8]) -> [UInt8]? {
        var input = data
        return input.withUnsafeMutableBufferPointer { buf -> [UInt8]? in
            var inBlob = DATA_BLOB(cbData: DWORD(buf.count), pbData: buf.baseAddress)
            var outBlob = DATA_BLOB()
            guard CryptUnprotectData(&inBlob, nil, nil, nil, nil, DWORD(CRYPTPROTECT_UI_FORBIDDEN), &outBlob) else { return nil }
            defer { LocalFree(outBlob.pbData) }
            return Array(UnsafeBufferPointer(start: outBlob.pbData, count: Int(outBlob.cbData)))
        }
    }
}

/// Reads the folder's access list (read only, changes nothing).
enum FolderSecurity {
    static func currentUserSidString() -> String? {
        var tok: HANDLE? = nil
        guard OpenProcessToken(GetCurrentProcess(), DWORD(TOKEN_QUERY), &tok) else { return nil }
        defer { CloseHandle(tok) }
        var len: DWORD = 0
        GetTokenInformation(tok, TokenUser, nil, 0, &len)
        var buf = [UInt8](repeating: 0, count: Int(len))
        return buf.withUnsafeMutableBytes { raw -> String? in
            guard GetTokenInformation(tok, TokenUser, raw.baseAddress, len, &len) else { return nil }
            let tu = raw.baseAddress!.assumingMemoryBound(to: TOKEN_USER.self).pointee
            var str: LPWSTR? = nil
            guard ConvertSidToStringSidW(tu.User.Sid, &str), let s = str else { return nil }
            defer { LocalFree(s) }
            return String(decodingCString: s, as: UTF16.self)
        }
    }

    /// Creates a folder that only the current user, SYSTEM and Administrators
    /// can access (protected DACL, inheritance from the parent is cut off).
    static func createPrivateFolder(path: String) throws {
        guard let me = currentUserSidString() else { throw StoreError(description: "eigene SID nicht lesbar") }
        let sddl = "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;\(me))"
        var sd: PSECURITY_DESCRIPTOR? = nil
        let ok = withWide(sddl) { ConvertStringSecurityDescriptorToSecurityDescriptorW($0, DWORD(SDDL_REVISION_1), &sd, nil) }
        guard ok else { throw StoreError(description: "Sicherheitsbeschreibung ungültig (\(GetLastError()))") }
        defer { LocalFree(sd) }
        var sa = SECURITY_ATTRIBUTES(nLength: DWORD(MemoryLayout<SECURITY_ATTRIBUTES>.size), lpSecurityDescriptor: sd, bInheritHandle: false)
        let created = withWide(path) { CreateDirectoryW($0, &sa) }
        guard created else { throw StoreError(description: "Ordner nicht anlegbar: \(path) (\(GetLastError()))") }
    }

    /// SIDs that are allowed to write (besides the user, SYSTEM and Administrators).
    /// nil = no foreign writer.
    static func foreignWriters(path: String) throws -> String? {
        var dacl: PACL? = nil
        var sd: PSECURITY_DESCRIPTOR? = nil
        let rc = withWide(path) { p in
            GetNamedSecurityInfoW(p, SE_FILE_OBJECT, SECURITY_INFORMATION(DACL_SECURITY_INFORMATION), nil, nil, &dacl, nil, &sd)
        }
        guard rc == ERROR_SUCCESS else { throw StoreError(description: "Rechte des Ordners nicht lesbar (\(rc))") }
        defer { LocalFree(sd) }
        guard let acl = dacl else { return "keine Zugriffsliste (jeder darf alles)" }
        let me = currentUserSidString() ?? ""
        let allowed: Set<String> = [me, "S-1-5-18", "S-1-5-32-544", "S-1-3-0"]  // user, SYSTEM, Administrators, CREATOR OWNER
        let writeMask: DWORD = DWORD(FILE_WRITE_DATA | FILE_APPEND_DATA | FILE_WRITE_EA | FILE_WRITE_ATTRIBUTES | FILE_DELETE_CHILD)
            | DWORD(DELETE | WRITE_DAC | WRITE_OWNER) | DWORD(GENERIC_WRITE) | DWORD(bitPattern: Int32(bitPattern: 0x1000_0000)) /* GENERIC_ALL */
        var foreign: [String] = []
        for i in 0..<DWORD(acl.pointee.AceCount) {
            var ace: LPVOID? = nil
            guard GetAce(acl, i, &ace), let a = ace else { continue }
            let header = a.assumingMemoryBound(to: ACE_HEADER.self).pointee
            if header.AceType != BYTE(ACCESS_ALLOWED_ACE_TYPE) { continue }
            if header.AceFlags & BYTE(INHERIT_ONLY_ACE) != 0 { continue }
            let allowedAce = a.assumingMemoryBound(to: ACCESS_ALLOWED_ACE.self)
            if allowedAce.pointee.Mask & writeMask == 0 { continue }
            let sidPtr = UnsafeMutableRawPointer(mutating: a).advanced(by: MemoryLayout<ACE_HEADER>.size + MemoryLayout<ACCESS_MASK>.size)
            var str: LPWSTR? = nil
            guard ConvertSidToStringSidW(sidPtr, &str), let s = str else { continue }
            let sidText = String(decodingCString: s, as: UTF16.self)
            LocalFree(s)
            if !allowed.contains(sidText) { foreign.append(sidText) }
        }
        return foreign.isEmpty ? nil : foreign.joined(separator: ", ")
    }
}
