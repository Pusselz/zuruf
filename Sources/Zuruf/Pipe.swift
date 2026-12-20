import WinSDK
import Foundation

struct PipeError: Error, CustomStringConvertible {
    let description: String
    var isTimeout = false
}

/// One JSON object per line over a named pipe. Overlapped I/O: a read that
/// waits on one thread never blocks a write from another thread.
final class PipeChannel {
    let handle: HANDLE
    private var buffer: [UInt8] = []
    private let writeLock = NSLock()
    private let closed = Locked(false)
    static let maxLine = 1 << 20

    init(handle: HANDLE) { self.handle = handle }
    deinit { close() }

    func close() {
        if closed.update({ let was = $0; $0 = true; return was }) { return }
        CancelIoEx(handle, nil)
        CloseHandle(handle)
    }

    /// Waits for one overlapped operation. Timeout -> cancel and throw.
    fileprivate static func wait(_ h: HANDLE, timeoutMs: DWORD, what: String,
                                 _ start: (UnsafeMutablePointer<OVERLAPPED>) -> Bool) throws -> DWORD {
        guard let ev = CreateEventW(nil, true, false, nil) else { throw PipeError(description: "CreateEvent \(GetLastError())") }
        defer { CloseHandle(ev) }
        let ov = UnsafeMutablePointer<OVERLAPPED>.allocate(capacity: 1)
        ov.initialize(to: OVERLAPPED())
        ov.pointee.hEvent = ev
        defer { ov.deallocate() }
        var n: DWORD = 0
        if !start(ov) {
            let e = GetLastError()
            if e == DWORD(ERROR_PIPE_CONNECTED) { return 0 }
            if e != DWORD(ERROR_IO_PENDING) { throw PipeError(description: "\(what): Win32-Fehler \(e)") }
            if WaitForSingleObject(ev, timeoutMs) == DWORD(WAIT_TIMEOUT) {
                CancelIoEx(h, ov)
                _ = GetOverlappedResult(h, ov, &n, true)
                throw PipeError(description: "\(what): Zeitlimit \(timeoutMs) ms", isTimeout: true)
            }
        }
        guard GetOverlappedResult(h, ov, &n, true) else { throw PipeError(description: "\(what): Win32-Fehler \(GetLastError())") }
        return n
    }

    func send(_ obj: [String: Any]) throws {
        var data = [UInt8](try JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]))
        data.append(0x0A)
        writeLock.lock(); defer { writeLock.unlock() }
        var off = 0
        while off < data.count {
            let n = try data.withUnsafeBytes { b in
                try PipeChannel.wait(handle, timeoutMs: 5000, what: "Senden") {
                    WriteFile(handle, b.baseAddress! + off, DWORD(data.count - off), nil, $0)
                }
            }
            if n == 0 { throw PipeError(description: "Senden: Pipe geschlossen") }
            off += Int(n)
        }
    }

    /// Next JSON object. Only one thread may receive.
    func receive(timeoutMs: DWORD = INFINITE) throws -> [String: Any] {
        let deadline = Clock.now()
        while true {
            if let nl = buffer.firstIndex(of: 0x0A) {
                var line = Array(buffer[..<nl])
                buffer.removeSubrange(...nl)
                if line.last == 0x0D { line.removeLast() }
                guard let obj = try? JSONSerialization.jsonObject(with: Data(line)) as? [String: Any] else {
                    throw PipeError(description: "Nachricht ist kein JSON-Objekt")
                }
                return obj
            }
            if buffer.count > PipeChannel.maxLine { throw PipeError(description: "Nachricht zu lang") }
            var left = timeoutMs
            if timeoutMs != INFINITE {
                let used = DWORD(min(Double(timeoutMs), Clock.since(deadline)))
                left = timeoutMs - used
            }
            var chunk = [UInt8](repeating: 0, count: 4096)
            let n = try chunk.withUnsafeMutableBytes { b in
                try PipeChannel.wait(handle, timeoutMs: left, what: "Empfangen") {
                    ReadFile(handle, b.baseAddress!, DWORD(b.count), nil, $0)
                }
            }
            if n == 0 { throw PipeError(description: "Pipe geschlossen") }
            buffer += chunk[..<Int(n)]
        }
    }
}

enum PipeSecurity {
    static func randomHex(_ bytes: Int) -> String {
        var g = SystemRandomNumberGenerator()   // BCryptGenRandom on Windows
        return (0..<bytes).map { _ in String(format: "%02x", UInt8.random(in: 0...255, using: &g)) }.joined()
    }

    static func path(_ id: String) -> String { "\\\\.\\pipe\\zuruf-\(id)" }

    /// Server end: only this user may connect, only one instance, no remote clients.
    static func createServer(id: String) throws -> HANDLE {
        guard let me = FolderSecurity.currentUserSidString() else { throw PipeError(description: "eigene SID nicht lesbar") }
        var sd: PSECURITY_DESCRIPTOR? = nil
        let ok = withWide("D:P(A;;GA;;;\(me))") {
            ConvertStringSecurityDescriptorToSecurityDescriptorW($0, DWORD(SDDL_REVISION_1), &sd, nil)
        }
        guard ok else { throw PipeError(description: "Sicherheitsbeschreibung ungültig (\(GetLastError()))") }
        defer { LocalFree(sd) }
        var sa = SECURITY_ATTRIBUTES(nLength: DWORD(MemoryLayout<SECURITY_ATTRIBUTES>.size), lpSecurityDescriptor: sd, bInheritHandle: false)
        let h = withWide(path(id)) {
            CreateNamedPipeW($0, DWORD(PIPE_ACCESS_DUPLEX) | DWORD(FILE_FLAG_OVERLAPPED) | DWORD(FILE_FLAG_FIRST_PIPE_INSTANCE),
                             DWORD(PIPE_TYPE_BYTE) | DWORD(PIPE_READMODE_BYTE) | DWORD(PIPE_WAIT) | DWORD(PIPE_REJECT_REMOTE_CLIENTS),
                             1, 65536, 65536, 0, &sa)
        }
        guard let h, h != INVALID_HANDLE_VALUE else { throw PipeError(description: "Pipe nicht anlegbar (\(GetLastError()))") }
        return h
    }

    static func waitForClient(_ h: HANDLE, timeoutMs: DWORD) throws {
        _ = try PipeChannel.wait(h, timeoutMs: timeoutMs, what: "Warten auf Agent") { ConnectNamedPipe(h, $0) }
    }

    /// Client end. Identification level only: the server cannot act as us.
    static func connect(id: String, timeoutMs: DWORD) throws -> HANDLE {
        let p = path(id)
        _ = withWide(p) { WaitNamedPipeW($0, timeoutMs) }
        let h = withWide(p) {
            CreateFileW($0, DWORD(GENERIC_READ) | DWORD(GENERIC_WRITE), 0, nil, DWORD(OPEN_EXISTING),
                        DWORD(FILE_FLAG_OVERLAPPED) | DWORD(SECURITY_SQOS_PRESENT) | 0x0001_0000 /* SECURITY_IDENTIFICATION */, nil)
        }
        guard let h, h != INVALID_HANDLE_VALUE else { throw PipeError(description: "Pipe nicht erreichbar (\(GetLastError()))") }
        return h
    }

    static func clientPid(_ h: HANDLE) -> DWORD? {
        var pid: DWORD = 0
        return GetNamedPipeClientProcessId(h, &pid) ? pid : nil
    }

    static func serverPid(_ h: HANDLE) -> DWORD? {
        var pid: DWORD = 0
        return GetNamedPipeServerProcessId(h, &pid) ? pid : nil
    }

    static func imagePath(pid: DWORD) -> String? {
        guard let p = OpenProcess(DWORD(PROCESS_QUERY_LIMITED_INFORMATION), false, pid) else { return nil }
        defer { CloseHandle(p) }
        var buf = [WCHAR](repeating: 0, count: 32768)
        var n = DWORD(buf.count)
        guard QueryFullProcessImageNameW(p, 0, &buf, &n) else { return nil }
        return String(decoding: buf[..<Int(n)], as: UTF16.self)
    }

    static func ownImagePath() -> String {
        var buf = [WCHAR](repeating: 0, count: 32768)
        let n = GetModuleFileNameW(nil, &buf, DWORD(buf.count))
        return String(decoding: buf[..<Int(n)], as: UTF16.self)
    }

    /// Same file on disk (volume serial + file index), independent of path spelling.
    static func sameFile(_ a: String, _ b: String) -> Bool {
        func id(_ p: String) -> (DWORD, DWORD, DWORD)? {
            let h = withWide(p) {
                CreateFileW($0, 0, DWORD(FILE_SHARE_READ) | DWORD(FILE_SHARE_WRITE) | DWORD(FILE_SHARE_DELETE), nil,
                            DWORD(OPEN_EXISTING), DWORD(FILE_FLAG_BACKUP_SEMANTICS), nil)
            }
            guard let h, h != INVALID_HANDLE_VALUE else { return nil }
            defer { CloseHandle(h) }
            var info = BY_HANDLE_FILE_INFORMATION()
            guard GetFileInformationByHandle(h, &info) else { return nil }
            return (info.dwVolumeSerialNumber, info.nFileIndexHigh, info.nFileIndexLow)
        }
        guard let x = id(a), let y = id(b) else { return false }
        return x == y
    }
}
