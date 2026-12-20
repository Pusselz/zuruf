import WinSDK
import Foundation

/// Local safety rules. They run on this PC before every input command,
/// independent of the model. Result: allow, ask the user, or block.
enum SafetyVerdict: Equatable {
    case allow
    case confirm(String)
    case block(String)
}

enum Safety {
    /// Key combinations that need the user's OK. Written in any order/alias;
    /// stored canonical, so every alias of a combo gets the same decision.
    static let riskyHotkeys: Set<String> = Set([
        "alt+f4", "ctrl+shift+esc", "win+r", "win+x", "shift+delete", "ctrl+alt+delete", "win+l",
    ].map { canonicalCombo($0)! })
    /// Reserved for the user (Zuruf's own shortcut): the model must never press it.
    /// Follows the shortcut chosen in the settings.
    private static let reservedBox = Locked<Set<String>>([canonicalCombo("ctrl+alt+space")!])
    static var reservedHotkeys: Set<String> { reservedBox.get() }
    static func setReservedHotkey(_ combo: String) { reservedBox.set([combo]) }
    /// Freigabe-Taste von Zuruf Live (Freigabe-Karte): immer gesperrt, unabhängig vom eigenen Kürzel.
    static let approvalHotkey = canonicalCombo("ctrl+alt+enter")!

    static func canonicalCombo(_ text: String) -> String? {
        let names = text.split(separator: "+").map(String.init)
        let keys = names.compactMap(KeyMap.canonical)
        return keys.count == names.count ? KeyMap.comboText(keys) : nil
    }
    /// Text fragments that look like destructive shell commands.
    static let riskyText = [
        "rm -rf", "rm -r ", "del /", "rd /s", "rmdir /s", "format ", "remove-item", "shutdown",
        "diskpart", "reg delete", "bcdedit", "cipher /w", "mkfs", "drop table", "git push --force",
    ]
    /// Window classes of consoles/terminals: "Enter" there runs a command.
    static let consoleClasses: Set<String> = [
        "ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS", "PseudoConsoleWindow", "mintty",
    ]

    /// pointerTargets: Fenster unter den Zielpunkten einer Zeiger-Eingabe. Sie trifft diese Fenster, nicht den
    /// Vordergrund: ein normales Fenster darf angeklickt werden, auch wenn ein Admin-Fenster vorne ist.
    static func check(_ cmd: Command, foreground: HWND?, pointerTargets: [HWND?] = []) -> SafetyVerdict {
        let elevated: Bool
        if pointerTargets.isEmpty {
            elevated = foreground.map { isElevated(windowOf: $0) && !selfIsElevated } ?? false
        } else {
            elevated = !selfIsElevated && pointerTargets.contains { $0.map(isElevated(windowOf:)) ?? false }
        }
        let inConsole = foreground.map { consoleClasses.contains(className($0)) } ?? false
        return evaluate(cmd, inConsole: inConsole, foregroundElevated: elevated)
    }

    /// Pure rule set (no Windows calls): used by check() and by the self-test.
    static func evaluate(_ cmd: Command, inConsole: Bool, foregroundElevated: Bool) -> SafetyVerdict {
        if foregroundElevated && cmd.sendsInput {
            return .block("Das Fenster im Vordergrund läuft mit Admin-Rechten. Ohne uiAccess kommt Eingabe dort nicht an (UIPI).")
        }
        switch cmd {
        case let .hotkey(keys):
            let combo = KeyMap.comboText(keys)
            if combo == approvalHotkey { return .block("Tastenkürzel \(combo) ist für deine Freigabe reserviert") }
            if reservedHotkeys.contains(combo) { return .block("Tastenkürzel \(combo) ist für dich reserviert") }
            if riskyHotkeys.contains(combo) { return .confirm("Tastenkombination \(combo)") }
            if keys.last == "enter" && inConsole { return .confirm("\(combo) in einem Terminal-Fenster (führt einen Befehl aus)") }
        case let .type(t):
            let l = t.lowercased()
            if let hit = riskyText.first(where: { l.contains($0) }) { return .confirm("Text enthält „\(hit.trimmingCharacters(in: .whitespaces))“: \(t)") }
        case let .press(k, _):
            if k == "enter" && inConsole { return .confirm("Enter in einem Terminal-Fenster (führt einen Befehl aus)") }
        default: break
        }
        return .allow
    }

    static func className(_ h: HWND) -> String {
        var buf = [WCHAR](repeating: 0, count: 256)
        let n = GetClassNameW(h, &buf, Int32(buf.count))
        return String(decoding: buf[0..<Int(max(0, n))], as: UTF16.self)
    }

    static let selfIsElevated: Bool = tokenElevated(GetCurrentProcess())

    static func isElevated(windowOf h: HWND) -> Bool {
        var pid: DWORD = 0
        GetWindowThreadProcessId(h, &pid)
        guard pid != 0, let p = OpenProcess(DWORD(PROCESS_QUERY_LIMITED_INFORMATION), false, pid) else {
            // No access to the process at all: usually a protected/elevated process.
            return true
        }
        defer { CloseHandle(p) }
        return tokenElevated(p)
    }

    /// Mandatory integrity level of a process (e.g. 0x2000 medium, 0x3000 high); nil = not readable.
    static func integrityLevel(_ process: HANDLE?) -> DWORD? {
        var tok: HANDLE? = nil
        guard OpenProcessToken(process, DWORD(TOKEN_QUERY), &tok) else { return nil }
        defer { CloseHandle(tok) }
        var len: DWORD = 0
        _ = GetTokenInformation(tok, TokenIntegrityLevel, nil, 0, &len)
        guard len >= DWORD(MemoryLayout<TOKEN_MANDATORY_LABEL>.size) else { return nil }
        let buf = UnsafeMutableRawPointer.allocate(byteCount: Int(len), alignment: 8)
        defer { buf.deallocate() }
        guard GetTokenInformation(tok, TokenIntegrityLevel, buf, len, &len) else { return nil }
        let label = buf.assumingMemoryBound(to: TOKEN_MANDATORY_LABEL.self).pointee
        guard let sid = label.Label.Sid, let count = GetSidSubAuthorityCount(sid)?.pointee, count > 0,
              let level = GetSidSubAuthority(sid, DWORD(count - 1))?.pointee else { return nil }
        return level
    }

    static let ownIntegrity: DWORD? = integrityLevel(GetCurrentProcess())

    /// UIPI: does the window's process run with a higher integrity level than Zuruf? Then injected keys
    /// are dropped silently (SendInput still reports success). Not readable -> true (fail-closed).
    static func aboveOwnIntegrity(windowOf h: HWND) -> Bool {
        var pid: DWORD = 0
        GetWindowThreadProcessId(h, &pid)
        if pid == GetCurrentProcessId() { return false }
        guard pid != 0, let own = ownIntegrity,
              let p = OpenProcess(DWORD(PROCESS_QUERY_LIMITED_INFORMATION), false, pid) else { return true }
        defer { CloseHandle(p) }
        guard let level = integrityLevel(p) else { return true }
        return level > own
    }

    private static func tokenElevated(_ process: HANDLE?) -> Bool {
        var tok: HANDLE? = nil
        guard OpenProcessToken(process, DWORD(TOKEN_QUERY), &tok) else { return true }
        defer { CloseHandle(tok) }
        var e = TOKEN_ELEVATION()
        var len: DWORD = 0
        guard GetTokenInformation(tok, TokenElevation, &e, DWORD(MemoryLayout<TOKEN_ELEVATION>.size), &len) else { return false }
        return e.TokenIsElevated != 0
    }
}
