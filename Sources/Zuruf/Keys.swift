import Foundation

/// Key names. Every alias maps to ONE canonical name, so the safety rules see
/// "ctrl+shift+esc", "Control+Shift+Escape" and "shift+ctrl+esc" as the same combo.
enum KeyMap {
    /// alias -> canonical name
    static let aliases: [String: String] = [
        "return": "enter", "escape": "esc", "del": "delete", "ins": "insert",
        "control": "ctrl", "strg": "ctrl", "cmd": "win", "windows": "win", "super": "win", "meta": "win",
        "lwin": "win", "option": "alt", "apps": "menu", "pgup": "pageup", "pgdn": "pagedown",
        "bksp": "backspace", "spacebar": "space", "arrowup": "up", "arrowdown": "down",
        "arrowleft": "left", "arrowright": "right", "prtsc": "printscreen",
    ]

    /// canonical name -> virtual-key code
    static let codes: [String: Int32] = [
        "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "space": 0x20, "backspace": 0x08,
        "delete": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
        "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
        "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B,
        "capslock": 0x14, "printscreen": 0x2C, "menu": 0x5D,
        "plus": 0xBB, "minus": 0xBD, "comma": 0xBC, "period": 0xBE,
    ]

    static let modifiers: [String] = ["ctrl", "alt", "shift", "win"]  // fixed order
    static let extended: Set<Int32> = [0x2D, 0x2E, 0x24, 0x23, 0x21, 0x22, 0x26, 0x28, 0x25, 0x27, 0x5B, 0x5D]

    /// Canonical name or nil if unknown.
    static func canonical(_ raw: String) -> String? {
        let k = raw.trimmingCharacters(in: .whitespaces).lowercased()
        let c = aliases[k] ?? k
        if codes[c] != nil { return c }
        if c.count == 1, let s = c.unicodeScalars.first, ("a"..."z").contains(c) || ("0"..."9").contains(c), s.isASCII { return c }
        if c.hasPrefix("f"), let n = Int(c.dropFirst()), (1...24).contains(n), c == "f\(n)" { return c }
        return nil
    }

    static func vk(_ raw: String) -> Int32? {
        guard let c = canonical(raw) else { return nil }
        if let v = codes[c] { return v }
        if c.count == 1, let s = c.unicodeScalars.first {
            return s.value >= 0x61 ? Int32(s.value) - 32 : Int32(s.value)  // VK_A..Z / VK_0..9
        }
        if c.hasPrefix("f"), let n = Int(c.dropFirst()) { return 0x70 + Int32(n - 1) }
        return nil
    }

    static func isModifier(_ c: String) -> Bool { modifiers.contains(c) }

    /// Canonical combo text: modifiers in fixed order, then the main key.
    /// Input must already be canonical names.
    static func comboText(_ keys: [String]) -> String {
        let mods = modifiers.filter { keys.contains($0) }
        let rest = keys.filter { !isModifier($0) }
        return (mods + rest).joined(separator: "+")
    }
}
