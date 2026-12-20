import WinSDK
import Foundation

/// Marker in dwExtraInfo of every input Zuruf sends. The input hooks use it
/// to tell our own input from the user's input.
let zurufInputMarker: ULONG_PTR = 0x4652_4646  // "FRFF"

struct InputError: Error, CustomStringConvertible {
    let description: String
}

/// Sends mouse and keyboard input with SendInput.
enum InputExecutor {
    private static func send(_ inputs: [INPUT]) throws {
        var arr = inputs
        let sent = arr.withUnsafeMutableBufferPointer {
            SendInput(UINT($0.count), $0.baseAddress, Int32(MemoryLayout<INPUT>.size))
        }
        if sent != UINT(inputs.count) {
            // Typical reason: target window runs with higher rights (UIPI) or a
            // secure desktop (UAC, lock screen) is active.
            throw InputError(description: "Windows hat nur \(sent) von \(inputs.count) Eingaben angenommen (\(lastErrorText())). Mögliche Ursache: Fenster mit Admin-Rechten oder gesperrter Desktop.")
        }
    }

    private static func mouse(_ flags: Int32, data: Int32 = 0, dx: Int32 = 0, dy: Int32 = 0) -> INPUT {
        var i = INPUT()
        i.type = DWORD(INPUT_MOUSE)
        i.mi.dx = dx
        i.mi.dy = dy
        i.mi.mouseData = DWORD(bitPattern: data)
        i.mi.dwFlags = DWORD(flags)
        i.mi.dwExtraInfo = zurufInputMarker
        return i
    }

    private static func key(_ vk: Int32, up: Bool) -> INPUT {
        var i = INPUT()
        i.type = DWORD(INPUT_KEYBOARD)
        i.ki.wVk = WORD(vk)
        i.ki.wScan = WORD(MapVirtualKeyW(UINT(vk), UINT(MAPVK_VK_TO_VSC)))
        var f: DWORD = 0
        if up { f |= DWORD(KEYEVENTF_KEYUP) }
        if KeyMap.extended.contains(vk) { f |= DWORD(KEYEVENTF_EXTENDEDKEY) }
        i.ki.dwFlags = f
        i.ki.dwExtraInfo = zurufInputMarker
        return i
    }

    private static func unicode(_ unit: UInt16, up: Bool) -> INPUT {
        var i = INPUT()
        i.type = DWORD(INPUT_KEYBOARD)
        i.ki.wVk = 0
        i.ki.wScan = unit
        i.ki.dwFlags = DWORD(KEYEVENTF_UNICODE) | (up ? DWORD(KEYEVENTF_KEYUP) : 0)
        i.ki.dwExtraInfo = zurufInputMarker
        return i
    }

    /// "fast" jumps; "smooth" moves in steps with ease-out (durationMs).
    static var smoothMs = 0

    /// Moves the cursor like a hand would (smoothMs > 0) or jumps.
    static func glideTo(_ x: Int, _ y: Int) throws {
        if smoothMs > 0 {
            var p = POINT()
            GetCursorPos(&p)
            let sx = Int(p.x), sy = Int(p.y)
            let dist = abs(x - sx) + abs(y - sy)
            if dist > 4 {
                let steps = max(4, smoothMs / 10)
                let t0 = Clock.now()
                for i in 1..<steps {
                    let t = Double(i) / Double(steps)
                    let e = 1 - (1 - t) * (1 - t) * (1 - t)  // ease-out cubic
                    try moveTo(sx + Int(Double(x - sx) * e), sy + Int(Double(y - sy) * e))
                    let due = Double(smoothMs) * t
                    let wait = due - Clock.since(t0)
                    if wait > 0 { Sleep(DWORD(wait)) }
                }
            }
        }
        try moveTo(x, y)
    }

    /// Moves the cursor to a screen point (physical px) and checks the result.
    static func moveTo(_ x: Int, _ y: Int) throws {
        let vx = Int(GetSystemMetrics(SM_XVIRTUALSCREEN)), vy = Int(GetSystemMetrics(SM_YVIRTUALSCREEN))
        let vw = Int(GetSystemMetrics(SM_CXVIRTUALSCREEN)), vh = Int(GetSystemMetrics(SM_CYVIRTUALSCREEN))
        let nx = Int32(((x - vx) * 65535 + (vw - 1) / 2) / max(1, vw - 1))
        let ny = Int32(((y - vy) * 65535 + (vh - 1) / 2) / max(1, vh - 1))
        try send([mouse(Int32(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK), dx: nx, dy: ny)])
        var p = POINT()
        GetCursorPos(&p)
        if abs(Int(p.x) - x) > 1 || abs(Int(p.y) - y) > 1 {
            // Rounding of the absolute coordinates: correct exactly.
            SetCursorPos(Int32(x), Int32(y))
        }
    }

    static func click(_ button: MouseButton, count: Int) throws {
        let (down, up): (Int32, Int32)
        switch button {
        case .left: (down, up) = (Int32(MOUSEEVENTF_LEFTDOWN), Int32(MOUSEEVENTF_LEFTUP))
        case .right: (down, up) = (Int32(MOUSEEVENTF_RIGHTDOWN), Int32(MOUSEEVENTF_RIGHTUP))
        case .middle: (down, up) = (Int32(MOUSEEVENTF_MIDDLEDOWN), Int32(MOUSEEVENTF_MIDDLEUP))
        }
        var seq: [INPUT] = []
        for _ in 0..<count { seq.append(mouse(down)); seq.append(mouse(up)) }
        try send(seq)
    }

    static func drag(from a: (Int, Int), to b: (Int, Int)) throws {
        try glideTo(a.0, a.1)
        try send([mouse(Int32(MOUSEEVENTF_LEFTDOWN))])
        defer { try? send([mouse(Int32(MOUSEEVENTF_LEFTUP))]) }
        let steps = 8
        for s in 1...steps {
            let x = a.0 + (b.0 - a.0) * s / steps, y = a.1 + (b.1 - a.1) * s / steps
            try moveTo(x, y)
            Sleep(4)
        }
    }

    /// One continuous pen gesture. Check each segment, including the point
    /// where the button is pressed, and release it even on focus loss or Esc.
    static func stroke(_ points: [(Int, Int)], allowed: ((Int, Int)) -> Bool) throws {
        let lost = InputError(description: "Zeichnen abgebrochen: Ziel oder Fokus hat sich geändert.")
        guard let a = points.first, points.count >= 2, allowed(a) else { throw lost }
        try moveTo(a.0, a.1)
        guard allowed(a) else { throw lost }
        try send([mouse(Int32(MOUSEEVENTF_LEFTDOWN))])
        defer { try? send([mouse(Int32(MOUSEEVENTF_LEFTUP))]) }
        for p in points.dropFirst() {
            guard allowed(p) else { throw lost }
            try moveTo(p.0, p.1)
            // Avoid losing small curves to Windows mouse-move coalescing.
            Thread.sleep(forTimeInterval: 0.004)
        }
    }

    /// dy > 0 scrolls down. Unit = wheel notches.
    static func scroll(dy: Int, dx: Int) throws {
        if dy != 0 { try send([mouse(Int32(MOUSEEVENTF_WHEEL), data: Int32(-dy * Int(WHEEL_DELTA)))]) }
        if dx != 0 { try send([mouse(Int32(MOUSEEVENTF_HWHEEL), data: Int32(dx * Int(WHEEL_DELTA)))]) }
    }

    /// Types text as one Unicode packet (no keyboard layout dependency).
    static func type(_ text: String) throws {
        var seq: [INPUT] = []
        for u in text.utf16 {
            if u == 10 {  // "\n" -> Enter
                seq.append(key(0x0D, up: false)); seq.append(key(0x0D, up: true))
            } else {
                seq.append(unicode(u, up: false)); seq.append(unicode(u, up: true))
            }
        }
        try send(seq)
    }

    static func press(_ name: String, times: Int) throws {
        guard let vk = KeyMap.vk(name) else { throw InputError(description: "unbekannte Taste \(name)") }
        var seq: [INPUT] = []
        for _ in 0..<times { seq.append(key(vk, up: false)); seq.append(key(vk, up: true)) }
        try send(seq)
    }

    /// Presses keys in order and releases them in reverse order. Keys are always
    /// released, even when sending fails half way.
    static func hotkey(_ names: [String]) throws {
        let vks = try names.map { n -> Int32 in
            guard let v = KeyMap.vk(n) else { throw InputError(description: "unbekannte Taste \(n)") }
            return v
        }
        var pressed: [Int32] = []
        defer { if !pressed.isEmpty { try? send(pressed.reversed().map { key($0, up: true) }) } }
        for v in vks { try send([key(v, up: false)]); pressed.append(v) }
        let toRelease = pressed
        pressed = []
        try send(toRelease.reversed().map { key($0, up: true) })
    }

    /// Releases modifier keys (safety net after errors or abort).
    static func releaseModifiers() {
        for vk: Int32 in [0x10, 0x11, 0x12, 0x5B] where GetAsyncKeyState(vk) < 0 {
            try? send([key(vk, up: true)])
        }
    }
}
