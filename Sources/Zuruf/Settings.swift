import WinSDK
import Foundation

/// User settings (model: Skydive's settings plists and "tested shortcut" file).
/// Stored as JSON, default %LOCALAPPDATA%\Zuruf\settings.json; tests pass --settings FILE.
struct Settings: Codable, Equatable {
    /// Canonical combo, e.g. "ctrl+alt+space".
    var hotkey = "ctrl+alt+space"
    /// "smooth" (animated mouse) or "fast" (jumps).
    var mouse = "smooth"

    static func defaultPath() -> String {
        let base = ProcessInfo.processInfo.environment["LOCALAPPDATA"] ?? "."
        return URL(fileURLWithPath: base).appendingPathComponent("Zuruf").appendingPathComponent("settings.json").path
    }

    /// Missing file = defaults. A broken file also gives defaults (and a message).
    static func load(_ path: String) -> Settings {
        guard let d = FileManager.default.contents(atPath: path) else { return Settings() }
        guard var s = try? JSONDecoder().decode(Settings.self, from: d) else {
            say("Einstellungen unlesbar (\(path)) – Standardwerte")
            return Settings()
        }
        if case .failure = Hotkey.parse(s.hotkey) { s.hotkey = Settings().hotkey }
        if s.mouse != "fast" { s.mouse = "smooth" }
        return s
    }

    func save(_ path: String) throws {
        let url = URL(fileURLWithPath: path)
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        let enc = JSONEncoder()
        enc.outputFormatting = [.prettyPrinted, .sortedKeys]
        try enc.encode(self).write(to: url, options: .atomic)
    }
}

/// A global shortcut for Zuruf: parse, check, register.
struct Hotkey: Equatable {
    let combo: String          // canonical, e.g. "ctrl+alt+k"
    let modifiers: [String]    // canonical modifier names
    let key: String            // canonical main key
    let vk: Int32

    var registerMods: UINT {
        var m: UINT = 0x4000  // MOD_NOREPEAT
        for x in modifiers {
            switch x {
            case "alt": m |= UINT(MOD_ALT)
            case "ctrl": m |= UINT(MOD_CONTROL)
            case "shift": m |= UINT(MOD_SHIFT)
            case "win": m |= UINT(MOD_WIN)
            default: break
            }
        }
        return m
    }

    /// "Strg+Alt+K" for messages.
    var display: String {
        let names = ["ctrl": "Strg", "alt": "Alt", "shift": "Umschalt", "win": "Win", "space": "Leertaste"]
        return (modifiers + [key]).map { names[$0] ?? $0.uppercased() }.joined(separator: "+")
    }

    /// Rules: at least one of ctrl/alt/win, exactly one other key at the end,
    /// no combo from the risky list (e.g. alt+f4), no Windows-reserved combo.
    static func parse(_ raw: String) -> Result<Hotkey, InputError> {
        let text = raw.trimmingCharacters(in: .whitespaces)
        guard !text.isEmpty else { return .failure(InputError(description: "leer")) }
        if text.contains(" ") { return .failure(InputError(description: "ohne Leerzeichen schreiben, z. B. ctrl+alt+k")) }
        let parts = text.split(separator: "+", omittingEmptySubsequences: false).map(String.init)
        var mods: [String] = [], main: [String] = []
        for p in parts {
            guard let c = KeyMap.canonical(p) else { return .failure(InputError(description: "unbekannte Taste „\(p)“")) }
            if KeyMap.isModifier(c) {
                if mods.contains(c) { return .failure(InputError(description: "Taste doppelt: \(c)")) }
                mods.append(c)
            } else { main.append(c) }
        }
        guard main.count == 1 else { return .failure(InputError(description: "genau eine Taste außer Strg/Alt/Umschalt/Win nötig")) }
        guard mods.contains(where: { $0 != "shift" }) else {
            return .failure(InputError(description: "mindestens Strg, Alt oder Win nötig (sonst stört das Kürzel beim Tippen)"))
        }
        let ordered = KeyMap.modifiers.filter { mods.contains($0) }
        let combo = KeyMap.comboText(ordered + main)
        if Safety.riskyHotkeys.contains(combo) { return .failure(InputError(description: "\(combo) ist eine Windows-Funktion mit Risiko")) }
        if ["win+l", "win+d", "win+e", "win+tab", "ctrl+alt+delete", "ctrl+shift+esc", "alt+tab", "ctrl+esc", "win+space"].contains(combo) {
            return .failure(InputError(description: "\(combo) gehört Windows"))
        }
        guard let vk = KeyMap.vk(main[0]) else { return .failure(InputError(description: "Taste nicht nutzbar")) }
        return .success(Hotkey(combo: combo, modifiers: ordered, key: main[0], vk: vk))
    }

    /// Registers for the calling thread's message queue (main thread). false = in use.
    func register(id: Int32) -> Bool { RegisterHotKey(nil, id, registerMods, UINT(vk)) }
}
