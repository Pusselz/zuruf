import Foundation
import WinSDK
import CZurufNative
import CWinSQLite

/// Offline unit tests (no input, no network, no window): `Zuruf selftest`.
enum Selftest {
    static var failures = 0
    static var passed = 0

    static func expect(_ ok: Bool, _ name: String, _ detail: @autoclosure () -> String = "") {
        if ok { passed += 1 } else { failures += 1; say("FEHLER: \(name) \(detail())") }
    }

    static func run() -> Int32 {
        splitter()
        parser()
        expect(OpenAIBackend.safeGameText("Figur!VII25"), "Spieltext zulässig")
        expect(OpenAIBackend.allowedKey(.hotkey(["ctrl", "a"])), "Live-Auswahl")
        expect(!OpenAIBackend.allowedKey(.hotkey(["win", "r"])), "Kein Wechsel aus dem Fenster")
        expect(!OpenAIBackend.allowedKey(.hotkey(["ctrl", "v"])), "Nie den Schlüssel einfügen")
        expect(!OpenAIBackend.allowedKey(.type("x\npress enter")), "Keine zweite Befehlszeile")
        for bad in ["", "A\nB", "\u{0}X", "A\u{2028}B", String(repeating: "a", count: 141)] {
            expect(!OpenAIBackend.safeGameText(bad), "Live-Text blockieren")
        }
        aliases()
        liveGuard()
        streamProtocol()
        hotkeys()
        modelRetry()
        taskImport()
        importRollback()
        monitors()
        overlayStates()
        freshness()
        settleAndFence()
        interruptRules()
        say("Selbsttest: \(passed) OK, \(failures) Fehler")
        return failures == 0 ? 0 : 1
    }

    // MARK: own input, UI hotkeys, UIPI (fix round 3)

    static func interruptRules() {
        // Desktop: your input interrupts only while input runs; own windows (island, overlay) never.
        expect(InterruptMonitor.interrupts(softIdle: false, executing: false, ownUI: false), "ohne Desktop-Modus unterbricht jede Eingabe")
        expect(!InterruptMonitor.interrupts(softIdle: true, executing: false, ownUI: false), "Desktop: Eingabe während der Modell-Wartezeit unterbricht nicht")
        expect(InterruptMonitor.interrupts(softIdle: true, executing: true, ownUI: false), "Desktop: Eingabe während der Ausführung unterbricht")
        expect(!InterruptMonitor.interrupts(softIdle: true, executing: true, ownUI: true), "Eingabe in die Insel/das Overlay unterbricht nie")
        expect(!InterruptMonitor.interrupts(softIdle: false, executing: true, ownUI: true), "eigene Fenster auch ohne Desktop-Modus")
        // Hotkeys that open UI: the next key waits for a new foreground window or focus.
        for c in [Command.press(key: "win", repeatCount: 1), .hotkey(["win", "r"]), .hotkey(["alt", "tab"]), .hotkey(["ctrl", "l"]),
                  .hotkey(["ctrl", "shift", "esc"]), .hotkey(["ctrl", "t"]), .hotkey(["win", "s"])] {
            expect(Agent.opensUI(c), "öffnet Oberfläche: \(c.text)")
        }
        for c in [Command.press(key: "enter", repeatCount: 1), .hotkey(["ctrl", "c"]), .type("win+r"), .press(key: "win", repeatCount: 2)] {
            expect(!Agent.opensUI(c), "öffnet keine Oberfläche: \(c.text)")
        }
        expect(Safety.ownIntegrity != nil, "eigene Integritätsstufe lesbar")
        if let fg = GetForegroundWindow() { _ = Safety.aboveOwnIntegrity(windowOf: fg) }   // must not crash
        expect(Agent.userBusyNote.contains("neues Bild"), "Hinweis ans Modell bei eigener Eingabe")
    }

    // MARK: line splitter

    static func feedAll(_ chunks: [String]) -> [String] {
        let s = StreamingLineSplitter()
        var out: [String] = []
        for c in chunks { out += s.feed(c) }
        return out + s.finish()
    }

    static func splitter() {
        let cases: [(String, [String], [String])] = [
            ("LF", ["a\nb\n"], ["a", "b"]),
            ("CRLF in einem Stück", ["move 1,2\r\nclick\r\n"], ["move 1,2", "click"]),
            ("CRLF über Stückgrenze", ["move 1,2\r", "\nclick\r", "\n"], ["move 1,2", "click"]),
            ("einzelnes CR", ["a\rb\n"], ["a", "b"]),
            ("CR CR LF", ["a\r\r\nb"], ["a", "", "b"]),
            ("U+2028", ["a\u{2028}b"], ["a", "b"]),
            ("Rest ohne Zeilenende", ["a\nb"], ["a", "b"]),
            ("nur Leerzeichen am Ende", ["a\n  "], ["a"]),
            ("Umlaute/Emoji", ["type äöü 😀\r\n"], ["type äöü 😀"]),
        ]
        for (name, chunks, want) in cases {
            let got = feedAll(chunks)
            expect(got == want, "Splitter \(name)", "→ \(got)")
        }
        // Every split position of a CRLF text must give the same lines.
        let text = "move 10,20\r\ntype Hallo\r\npress enter\r\n"
        let scalars = Array(text.unicodeScalars)
        for cut in 0...scalars.count {
            var a = String.UnicodeScalarView(), b = String.UnicodeScalarView()
            a.append(contentsOf: scalars[..<cut]); b.append(contentsOf: scalars[cut...])
            let got = feedAll([String(a), String(b)])
            expect(got == ["move 10,20", "type Hallo", "press enter"], "Splitter Schnitt bei \(cut)", "→ \(got)")
        }
        // Streaming: a line comes out with the chunk that ends it, not later.
        let s = StreamingLineSplitter()
        expect(s.feed("click 1,2").isEmpty, "Splitter wartet auf Zeilenende")
        expect(s.feed("\r") == ["click 1,2"], "Splitter gibt Zeile bei CR sofort aus")
        expect(s.feed("\n").isEmpty, "Splitter: LF nach CR ist keine Leerzeile")
    }

    // MARK: parser

    static func parser() {
        let ok: [(String, Command)] = [
            ("move 10,20", .move(x: 10, y: 20)),
            ("move 10, 20", .move(x: 10, y: 20)),
            ("move 10 ,20", .move(x: 10, y: 20)),
            ("MOVE 1,2", .move(x: 1, y: 2)),
            ("  move 1,2  ", .move(x: 1, y: 2)),
            ("click", .click(x: nil, y: nil, button: .left, count: 1)),
            ("click 5,6 right", .click(x: 5, y: 6, button: .right, count: 1)),
            ("click right 5,6", .click(x: 5, y: 6, button: .right, count: 1)),
            ("click 1,2 double", .click(x: 1, y: 2, button: .left, count: 2)),
            ("double 1,2", .click(x: 1, y: 2, button: .left, count: 2)),
            ("drag 1,2 3,4", .drag(x1: 1, y1: 2, x2: 3, y2: 4)),
            ("stroke 3,4 5,6 7,8", .stroke([StrokePoint(x: 3, y: 4), StrokePoint(x: 5, y: 6), StrokePoint(x: 7, y: 8)])),
            ("scroll 3", .scroll(dy: 3, dx: 0)),
            ("scroll -2,1", .scroll(dy: -2, dx: 1)),
            ("type hallo welt ", .type("hallo welt ")),
            ("type\tTab", .type("Tab")),
            ("type  zwei Leerzeichen", .type(" zwei Leerzeichen")),
            ("press enter", .press(key: "enter", repeatCount: 1)),
            ("press Return", .press(key: "enter", repeatCount: 1)),
            ("press ESCAPE 2", .press(key: "esc", repeatCount: 2)),
            ("press F12", .press(key: "f12", repeatCount: 1)),
            ("hotkey ctrl+l", .hotkey(["ctrl", "l"])),
            ("hotkey Control + L", .hotkey(["ctrl", "l"])),
            ("hotkey win", .hotkey(["win"])),
            ("sleep 100", .sleep(ms: 100)),
            ("settle 1000", .settle(maxMs: 1000)),
            ("settle 1", .settle(maxMs: 1)),
            ("SETTLE 3000", .settle(maxMs: 3000)),
            ("wait", .wait),
            ("inspect 10,20", .inspect(x: 10, y: 20, radius: 200)),
            ("inspect 10,20 300", .inspect(x: 10, y: 20, radius: 300)),
            ("confirm Senden?", .confirm("Senden?")),
            ("task.finish", .finish("")),
            ("done fertig", .finish("fertig")),
            ("note Login-Seite ist oben rechts", .note("Login-Seite ist oben rechts")),
        ]
        for (line, want) in ok {
            switch CommandParser.parse(line) {
            case .success(let c)?: expect(c == want, "Parser '\(line)'", "→ \(c)")
            case .failure(let e)?: expect(false, "Parser '\(line)'", "→ Fehler \(e.reason)")
            case nil: expect(false, "Parser '\(line)'", "→ nil")
            }
        }
        let bad = [
            "move 10 20", "move 10,20 30,40", "move a,b", "move", "move 1,2,3",
            "click 5,6 7,8", "click 5,6 left right", "click 5", "click 5,6,7", "click 1,2 double double", "click nach oben",
            "drag 1,2", "drag 1,2 3,4 5,6",
            "stroke 1,2", "stroke 1,2 x,y", "stroke 2,3 -4,5", "stroke " + String(repeating: "1,2 ", count: 257),
            "scroll 3,abc", "scroll 3 down", "scroll 0", "scroll 999", "scroll", "scroll 1,2,3",
            "type", "type ",
            "press enter 3x", "press enter 0", "press enter 99", "press ctrl+l", "press foo", "press", "press a b c",
            "hotkey ctrl l", "hotkey ctrl+", "hotkey ctrl+ctrl+a", "hotkey a+ctrl", "hotkey ctrl+a+b", "hotkey", "hotkey ctrl+foo",
            "sleep", "sleep 20000", "sleep 1 2", "sleep -5", "sleep abc",
            "settle", "settle 0", "settle 3001", "settle 1 2", "settle -5", "settle abc", "settle 1,5",
            "wait 500", "confirm", "say", "note", "inspect 10,20 5", "inspect", "frobnicate 1",
        ]
        for line in bad {
            if case .failure? = CommandParser.parse(line) { expect(true, "") }
            else { expect(false, "Parser muss ablehnen: '\(line)'", "→ \(String(describing: CommandParser.parse(line)))") }
        }
        for line in ["", "   ", "# Kommentar", "```", "```text"] {
            expect(CommandParser.parse(line) == nil, "Parser ignoriert '\(line)'")
        }
    }

    // MARK: same decision for every alias of a key combo

    static func verdict(_ line: String, console: Bool = false) -> SafetyVerdict? {
        guard case .success(let c)? = CommandParser.parse(line) else { return nil }
        return Safety.evaluate(c, inConsole: console, foregroundElevated: false)
    }

    static func aliases() {
        let groups: [[String]] = [
            ["hotkey alt+f4", "hotkey ALT+F4", "hotkey option+f4"],
            ["hotkey ctrl+shift+esc", "hotkey shift+ctrl+escape", "hotkey control+shift+esc", "hotkey strg+shift+Esc"],
            ["hotkey shift+delete", "hotkey shift+del", "hotkey Shift+Delete"],
            ["hotkey win+r", "hotkey cmd+r", "hotkey windows+r", "hotkey super+R"],
            ["hotkey ctrl+alt+delete", "hotkey alt+ctrl+del"],
        ]
        for g in groups {
            let vs = g.map { verdict($0) }
            let first = vs[0]
            var isConfirm = false
            if case .confirm? = first { isConfirm = true }
            expect(isConfirm, "Alias-Gruppe braucht Freigabe: \(g[0])", "→ \(String(describing: first))")
            for (i, v) in vs.enumerated() { expect(v == first, "Alias gleiche Freigabe: \(g[i]) wie \(g[0])", "→ \(String(describing: v))") }
        }
        for l in ["hotkey ctrl+alt+space", "hotkey alt+control+spacebar", "hotkey Strg+Alt+Space"] {
            var blocked = false
            if case .block? = verdict(l) { blocked = true }
            expect(blocked, "reserviertes Kürzel blockiert: \(l)")
        }
        // Enter in a terminal: press and hotkey, every alias -> confirm; outside a terminal -> allow.
        for l in ["press enter", "press return", "press Return 2", "hotkey enter", "hotkey return", "hotkey ctrl+enter"] {
            var c = false
            if case .confirm? = verdict(l, console: true) { c = true }
            expect(c, "Enter im Terminal braucht Freigabe: \(l)")
            expect(verdict(l, console: false) == .allow, "Enter außerhalb Terminal erlaubt: \(l)")
        }
        for l in ["hotkey ctrl+l", "hotkey alt+tab", "press f4", "press delete", "type hallo"] {
            expect(verdict(l) == .allow, "harmlos erlaubt: \(l)", "→ \(String(describing: verdict(l)))")
        }
        for l in ["type rm -rf /", "type Remove-Item C:\\x", "type FORMAT c:"] {
            var c = false
            if case .confirm? = verdict(l) { c = true }
            expect(c, "gefährlicher Text braucht Freigabe: \(l)")
        }
        // Elevated window blocks every input command, not the others.
        if case .success(let c)? = CommandParser.parse("click 1,2") {
            var b = false
            if case .block = Safety.evaluate(c, inConsole: false, foregroundElevated: true) { b = true }
            expect(b, "Admin-Fenster blockiert Eingabe")
        }
        if case .success(let c)? = CommandParser.parse("say hallo") {
            expect(Safety.evaluate(c, inConsole: false, foregroundElevated: true) == .allow, "Admin-Fenster: say bleibt erlaubt")
        }
    }

    // MARK: live guard (Freigabe-Taste, Fragen an Zuruf Live, Antwortzeile)

    static func liveGuard() {
        func isBlock(_ v: SafetyVerdict?) -> Bool { if case .block? = v { return true }; return false }
        // The approval key is never for the model: every alias, also in a terminal and after a shortcut change.
        for l in ["hotkey ctrl+alt+enter", "hotkey alt+ctrl+return", "hotkey Strg+Alt+Enter", "hotkey control+option+enter"] {
            expect(isBlock(verdict(l)), "Freigabe-Taste gesperrt: \(l)", "→ \(String(describing: verdict(l)))")
            expect(isBlock(verdict(l, console: true)), "Freigabe-Taste gesperrt im Terminal: \(l)")
        }
        Safety.setReservedHotkey("ctrl+alt+k")
        expect(isBlock(verdict("hotkey ctrl+alt+enter")), "Freigabe-Taste bleibt gesperrt bei eigenem Kürzel")
        Safety.setReservedHotkey("ctrl+alt+space")
        expect(verdict("hotkey ctrl+enter") == .allow && verdict("hotkey alt+enter") == .allow, "Strg+Enter/Alt+Enter nicht gesperrt")
        // Which commands ask the live client (besides local rules).
        let kinds: [(String, String?)] = [
            ("click 1,2", "click"), ("click", "click"), ("double 1,2", "double"), ("click 1,2 right", "rightclick"),
            ("click 1,2 middle", "click"), ("drag 1,2 3,4", "drag"), ("press enter", "press"), ("hotkey ctrl+enter", "hotkey"),
            ("type hallo", nil), ("scroll 3", nil), ("move 1,2", nil), ("stroke 1,2 3,4", "drag"), ("stroke 1,2 3,4 5,6", "drag"),
            ("sleep 10", nil), ("wait", nil), ("settle 500", nil),
        ]
        for (line, want) in kinds {
            guard case .success(let c)? = CommandParser.parse(line) else { expect(false, "Parser '\(line)'"); continue }
            expect(Agent.guardKind(c) == want, "Freigabe-Art '\(line)'", "→ \(String(describing: Agent.guardKind(c)))")
        }
        // --guard-type: only `type` is added; everything else stays as it is.
        if case .success(let t)? = CommandParser.parse("type hallo"), case .success(let m)? = CommandParser.parse("move 1,2") {
            expect(Agent.guardKind(t, type: true) == "type" && Agent.guardKind(m, type: true) == nil,
                   "--guard-type: Tippen fragt, Bewegen nicht")
        }
        // Answer line: only exactly this id with a real true counts; everything else is a "no".
        func g(_ s: String, _ id: Int = 3) -> (Bool, String, Bool) { let r = OpenAIBackend.parseGuard(Array(s.utf8), id: id); return (r.ok, r.why, r.card) }
        expect(g(#"{"guard": 3, "ok": true, "why": ""}"# + "\n") == (true, "", false), "Freigabe ja (ohne card = keine Karte)")
        expect(g(#"{"guard":3,"ok":true}"#) == (true, "", false), "Freigabe ja ohne why")
        expect(g(#"{"guard": 3, "ok": false, "why": "Abgelehnt"}"#) == (false, "Abgelehnt", false), "Freigabe nein mit Grund")
        expect(g(#"{"guard": 3, "ok": true, "why": "", "card": true}"#) == (true, "", true), "Freigabe ja mit Karte")
        expect(g(#"{"guard": 3, "ok": true, "why": "YOLO", "card": false}"#) == (true, "YOLO", false), "Freigabe ja ohne Karte (card false)")
        expect(g(#"{"guard": 3, "ok": false, "why": "Abgelehnt", "card": true}"#) == (false, "Abgelehnt", true), "Ablehnung auf Karte")
        for bad in [#"{"guard": 2, "ok": true}"#, #"{"guard": "3", "ok": true}"#, #"{"guard": 3, "ok": 1}"#, #"{"guard": 3, "ok": "true"}"#,
                    #"{"ok": true}"#, #"{"guard": 3}"#, #"{"turn": 3, "action": "view"}"#, "", "ja", #"[3, true]"#,
                    #"{"guard": 3, "ok": true, "card": "true"}"#, #"{"guard": 3, "ok": true, "card": 1}"#, #"{"guard": 2, "ok": true, "card": true}"#] {
            expect(!g(bad).0 && !g(bad).2, "Freigabe-Antwort abgelehnt: \(bad)")
        }
        // Intermediate line during a model step: {"hold": true|false}; everything else is no hold line.
        func h(_ s: String) -> Bool? { OpenAIBackend.parseHold(Array(s.utf8)) }
        expect(h(#"{"hold": true}"# + "\n") == true, "hold true")
        expect(h(#"{"hold":false}"#) == false, "hold false")
        for other in [#"{"turn": 1, "action": "view", "commands": []}"#, #"{"hold": true, "turn": 1}"#, #"{"hold": true, "action": "done"}"#,
                      #"{"hold": 1}"#, #"{"hold": "true"}"#, #"{"guard": 3, "ok": true}"#, #"{}"#, "", "hold", #"[true]"#] {
            expect(h(other) == nil, "keine hold-Zeile: \(other)", "→ \(String(describing: h(other)))")
        }
        // Zurückgehalten statt abgelehnt: nur ein Nein mit "retry": true für genau diese Nummer.
        func rt(_ s: String, _ id: Int = 3) -> Bool { OpenAIBackend.parseGuardRetry(Array(s.utf8), id: id) }
        expect(rt(#"{"guard": 3, "ok": false, "why": "Nutzer spricht noch", "retry": true}"# + "\n"), "Freigabe: zurückgehalten (retry)")
        expect(g(#"{"guard": 3, "ok": false, "why": "Nutzer spricht noch", "retry": true}"#) == (false, "Nutzer spricht noch", false),
               "zurückgehalten bleibt ein Nein")
        for bad in [#"{"guard": 3, "ok": true, "retry": true}"#, #"{"guard": 3, "ok": false}"#, #"{"guard": 3, "ok": false, "retry": false}"#,
                    #"{"guard": 2, "ok": false, "retry": true}"#, #"{"guard": 3, "ok": false, "retry": 1}"#, #"{"interrupt": true}"#, ""] {
            expect(!rt(bad), "kein retry: \(bad)")
        }
        // Unterbrechungs-Zeile von Zuruf Live: {"interrupt": true}; alles andere nicht.
        func it(_ s: String) -> Bool { OpenAIBackend.parseInterrupt(Array(s.utf8)) }
        expect(it(#"{"interrupt": true}"# + "\n") && it(#"{"interrupt":true}"#), "interrupt true")
        for other in [#"{"interrupt": false}"#, #"{"interrupt": 1}"#, #"{"interrupt": "true"}"#, #"{"interrupt": true, "turn": 1}"#,
                      #"{"interrupt": true, "action": "view"}"#, #"{"interrupt": true, "guard": 3}"#, #"{"interrupt": true, "hold": true}"#,
                      #"{"hold": true}"#, #"{"guard": 3, "ok": true}"#, #"{"turn": 1, "action": "view", "commands": []}"#, "", "interrupt"] {
            expect(!it(other), "keine Unterbrechungs-Zeile: \(other)")
        }
        expect(h(#"{"interrupt": true}"#) == nil, "interrupt ist keine hold-Zeile")
        expect(!g(#"{"interrupt": true}"#).0, "interrupt ist kein Ja")
        // Puffer: Unterbrechungen werden entnommen, Antworten und ein angefangener Rest bleiben in Reihenfolge.
        let answer = #"{"guard": 3, "ok": true}"# + "\n"
        var buf = Array((#"{"interrupt": true}"# + "\n" + answer + #"{"interrupt": true}"# + "\n" + #"{"turn": 4, "act"#).utf8)
        expect(OpenAIBackend.takeInterrupts(&buf), "Puffer: Unterbrechung erkannt")
        expect(String(decoding: buf, as: UTF8.self) == answer + #"{"turn": 4, "act"#, "Puffer: Rest unverändert", "→ \(String(decoding: buf, as: UTF8.self))")
        var plain = Array((answer + #"{"interrupt": tr"#).utf8)
        expect(!OpenAIBackend.takeInterrupts(&plain) && String(decoding: plain, as: UTF8.self) == answer + #"{"interrupt": tr"#,
               "Puffer: unvollständige Zeile ist noch keine Unterbrechung")
        var empty = [UInt8]()
        expect(!OpenAIBackend.takeInterrupts(&empty) && empty.isEmpty, "Puffer: leer")
        // Admin-Fenster: Tasten zählen gegen den Vordergrund, Zeiger gegen das Fenster unter dem Punkt.
        expect(Agent.adminBarrier(keyboard: true, pointer: false, foregroundAbove: true, targetAbove: false) == Agent.adminKeysNote,
               "Admin vorne: Tasten gesperrt")
        expect(Agent.adminBarrier(keyboard: false, pointer: true, foregroundAbove: true, targetAbove: false) == nil,
               "Admin vorne: Klick auf ein normales Fenster erlaubt (holt es nach vorne)")
        expect(Agent.adminBarrier(keyboard: false, pointer: true, foregroundAbove: true, targetAbove: true) == Agent.adminPointerNote,
               "Admin vorne: Klick in das Admin-Fenster gesperrt")
        expect(Agent.adminBarrier(keyboard: false, pointer: true, foregroundAbove: false, targetAbove: true) == Agent.adminPointerNote,
               "Klick in ein Admin-Fenster im Hintergrund gesperrt")
        expect(Agent.adminBarrier(keyboard: true, pointer: false, foregroundAbove: false, targetAbove: true) == nil
               && Agent.adminBarrier(keyboard: false, pointer: false, foregroundAbove: true, targetAbove: true) == nil,
               "ohne Admin vorne: Tasten frei; Befehle ohne Eingabe immer frei")
        expect(Agent.adminKeysNote.contains("activate_window") && Agent.adminKeysNote.contains("Taskleiste"), "Admin-Hinweis nennt den Ausweg")
        // Zuruf selbst vorne: Tasten gesperrt, Zeiger frei.
        expect(Agent.ownUIBarrier(keyboard: true, foregroundOwn: true) == Agent.ownUINote, "Zuruf vorne: Tasten gesperrt")
        expect(Agent.ownUIBarrier(keyboard: false, foregroundOwn: true) == nil, "Zuruf vorne: Klick erlaubt (holt das Ziel nach vorne)")
        expect(Agent.ownUIBarrier(keyboard: true, foregroundOwn: false) == nil, "fremdes Fenster vorne: Tasten frei")
        expect(Agent.ownUINote.contains("activate_window"), "Zuruf-vorne-Hinweis nennt den Ausweg")
        let uiVorher = InterruptMonitor.shared.uiPids.get()
        InterruptMonitor.shared.uiPids.set([])
        expect(!InterruptMonitor.shared.isOwnUI(GetForegroundWindow()), "ohne --ui-pids gilt kein Fenster als eigenes")
        InterruptMonitor.shared.uiPids.set(uiVorher)
        // Zeile je ausgeführter Eingabe: nur Art und Zeit, kein Text.
        if case .success(let c)? = CommandParser.parse("type geheim 123") {
            let line = Agent.doneLine(id: 7, cmd: c, dry: true)
            struct Done: Decodable { let id: Int; let kind: String; let ms: Double; let dry: Bool }
            let prefix = "ZURUF_DONE "
            let d = line.hasPrefix(prefix) ? try? JSONDecoder().decode(Done.self, from: Data(line.dropFirst(prefix.count).utf8)) : nil
            expect(d?.id == 7 && d?.kind == "type" && d?.dry == true && (d?.ms ?? 0) > 0 && !line.contains("geheim"),
                   "ZURUF_DONE: Art und Zeit, kein getippter Text", "→ \(line)")
        }
        // Nachträglich verworfene Freigabe: nur ein Ja auf einer Karte wird gemeldet (ZURUF_GUARD_DROPPED).
        let otherWindow = "anderes Fenster im Vordergrund als bei der Freigabe"
        let drops: [(Bool, Bool, String?, Bool, String?)] = [
            (true, true, nil, true, nil), (true, true, nil, false, otherWindow),
            (true, true, "Eingabe durch Nutzer", true, "Eingabe durch Nutzer"), (true, true, "doppeltes Esc", false, "doppeltes Esc"),
            (true, false, nil, false, nil), (true, false, "Eingabe durch Nutzer", true, nil),
            (false, true, nil, false, nil), (false, true, "doppeltes Esc", true, nil), (false, false, nil, false, nil),
        ]
        for (ok, card, interrupt, same, want) in drops {
            let got = Agent.guardDrop(ok: ok, card: card, interrupt: interrupt, sameWindow: same)
            expect(got == want, "verworfen ok=\(ok) card=\(card) unterbrochen=\(interrupt ?? "-") gleichesFenster=\(same)",
                   "→ \(got ?? "nil")")
        }
        for (id, why) in [(3, "Freigabe-Tasten noch gedrückt"), (12, otherWindow), (1, #"„Senden" \ Zeile"#)] {
            let line = Agent.guardDroppedLine(id: id, why: why)
            let prefix = "ZURUF_GUARD_DROPPED "
            struct Dropped: Decodable { let id: Int; let why: String }
            let d = line.hasPrefix(prefix) && !line.contains("\n")
                ? try? JSONDecoder().decode(Dropped.self, from: Data(line.dropFirst(prefix.count).utf8)) : nil
            expect(d?.id == id && d?.why == why, "Zeile verworfen #\(id)", "→ \(line)")
        }
    }

    static func streamProtocol() {}

    // MARK: own shortcut (settings page)

    static func hotkeys() {
        for (raw, combo) in [("ctrl+alt+k", "ctrl+alt+k"), ("Strg+Alt+K", "ctrl+alt+k"), ("shift+win+f9", "shift+win+f9"),
                             ("alt+ctrl+space", "ctrl+alt+space")] {
            if case .success(let h) = Hotkey.parse(raw) { expect(h.combo == combo, "Kürzel \(raw) → \(combo)", "→ \(h.combo)") }
            else { expect(false, "Kürzel erlaubt: \(raw)") }
        }
        for raw in ["k", "shift+k", "alt+f4", "ctrl+alt+delete", "win+l", "ctrl + k", "ctrl+ctrl+k", "ctrl+k+l", "ctrl+alt", "ctrl+foo", ""] {
            var bad = false
            if case .failure = Hotkey.parse(raw) { bad = true }
            expect(bad, "Kürzel abgelehnt: '\(raw)'")
        }
        if case .success(let h) = Hotkey.parse("ctrl+alt+k") {
            expect(h.display == "Strg+Alt+K", "Anzeige Strg+Alt+K", "→ \(h.display)")
        }
        // The model may not press the user's own shortcut – also after a change.
        Safety.setReservedHotkey("ctrl+alt+k")
        expect(verdict("hotkey ctrl+alt+k").map { if case .block = $0 { return true }; return false } ?? false, "neues eigenes Kürzel gesperrt")
        expect(verdict("hotkey ctrl+alt+space") == .allow, "altes Kürzel wieder frei")
        Safety.setReservedHotkey("ctrl+alt+space")
        // Settings file: round trip and broken values.
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("zuruf-selftest-\(ProcessInfo.processInfo.processIdentifier)")
        let f = dir.appendingPathComponent("settings.json").path
        expect(Settings.load(f) == Settings(), "fehlende Datei = Standard")
        try? Settings(hotkey: "ctrl+alt+k", mouse: "fast").save(f)
        expect(Settings.load(f) == Settings(hotkey: "ctrl+alt+k", mouse: "fast"), "Einstellungen gespeichert und gelesen")
        try? Data(#"{"hotkey":"alt+f4","mouse":"x"}"#.utf8).write(to: URL(fileURLWithPath: f))
        expect(Settings.load(f) == Settings(), "ungültige Werte = Standard")
        try? Data("kaputt".utf8).write(to: URL(fileURLWithPath: f))
        expect(Settings.load(f) == Settings(), "kaputte Datei = Standard")
        try? FileManager.default.removeItem(at: dir)
    }

    // MARK: model connection errors (mock, no screen)

    static func modelRetry() {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("zuruf-selftest-retry-\(ProcessInfo.processInfo.processIdentifier)")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let script = dir.appendingPathComponent("s.txt").path
        try? Data("say eins\ntask.finish zwei".utf8).write(to: URL(fileURLWithPath: script))
        let req = TurnRequest(task: "t", turn: 0, imageJPEG: [], imageWidth: 1, imageHeight: 1, frameId: 0, history: [],
                              results: [], extraImages: [], memory: "", instructions: [], activeMonitor: 1, monitorCount: 1, previews: [],
                              screenToImage: { ($0, $1) })
        func attempt(connect: Int, mid: Int, delays: [Int] = [10, 10], stop: Bool = false) -> (ok: Bool, retries: Int, text: String, err: String) {
            guard let m = try? MockBackend(scriptPath: script, vars: [:], firstTokenMs: 0, charsPerSecond: 100_000) else { return (false, -1, "", "kein Mock") }
            m.failConnect = connect; m.failMidstream = mid
            var retries = 0, text = ""
            do {
                try ModelRetry.stream(m, req, delaysMs: delays, shouldStop: { stop }, onRetry: { _, _ in retries += 1 }) { text += $0; return true }
                return (true, retries, text, "")
            } catch { return (false, retries, text, "\(error)") }
        }
        let a = attempt(connect: 2, mid: 0)
        expect(a.ok && a.retries == 2 && a.text.contains("task.finish zwei"), "2 Verbindungsfehler, 3. Versuch klappt", "\(a)")
        let b = attempt(connect: 3, mid: 0)
        expect(!b.ok && b.retries == 2 && b.text.isEmpty && b.err.contains("3 Versuche"), "3 Fehler = Abbruch nach 3 Versuchen", "\(b)")
        let c = attempt(connect: 0, mid: 1)
        expect(!c.ok && c.retries == 0 && c.text == "say eins\n" && c.err.contains("kein neuer Versuch"),
               "Fehler mitten in der Antwort: kein neuer Versuch (keine doppelte Aktion)", "\(c)")
        let d = attempt(connect: 1, mid: 1)
        expect(!d.ok && d.retries == 1 && d.text == "say eins\n", "erst Verbindungsfehler, dann Abbruch mitten drin", "\(d)")
        let t0 = Clock.now()
        let e = attempt(connect: 1, mid: 0, delays: [5000], stop: true)
        expect(!e.ok && Clock.since(t0) < 1000, "Esc Esc beendet das Warten auf den neuen Versuch", "\(e) \(Clock.since(t0)) ms")
        let f = attempt(connect: 1, mid: 0, delays: [])
        expect(!f.ok && f.retries == 0, "ohne Wartezeiten kein neuer Versuch", "\(f)")
    }

    // MARK: task import (synthetic data, own store under %TEMP%)

    static func taskImport() {
        func parse(_ json: String) -> Result<[ImportedTask], InputError> { TaskImport.parse(Array(json.utf8), now: "2026-12-19T00:00:00Z") }
        let good = #"{"format":"zuruf-tasks","version":1,"tasks":[{"prompt":" Rechnung ablegen ","status":"finished","created_at":"2026-12-01T10:00:00Z","result":"ok","notes":["Ordner Rechnungen"]},{"prompt":"Zweite","status":"aborted"}]}"#
        if case .success(let t) = parse(good) {
            expect(t.count == 2 && t[0].prompt == "Rechnung ablegen" && t[0].notes == ["Ordner Rechnungen"] && t[1].createdAt == "2026-12-19T00:00:00Z" && t[1].result == "",
                   "Import: gültige Datei", "\(t)")
        } else { expect(false, "Import: gültige Datei") }
        let bads: [(String, String)] = [
            ("kaputt", "JSON kaputt"),
            (#"{"format":"x","version":1,"tasks":[{"prompt":"a","status":"finished"}]}"#, "format"),
            (#"{"format":"zuruf-tasks","version":2,"tasks":[{"prompt":"a","status":"finished"}]}"#, "version 2"),
            (#"{"format":"zuruf-tasks","version":1,"tasks":[]}"#, "keine Aufgaben"),
            (#"{"format":"zuruf-tasks","version":1,"tasks":[{"prompt":"a","status":"finished"},{"prompt":"b","status":"running"}]}"#, "Aufgabe 2: status \"running\""),
            (#"{"format":"zuruf-tasks","version":1,"tasks":[{"prompt":"  ","status":"finished"}]}"#, "prompt ist leer"),
            (#"{"format":"zuruf-tasks","version":1,"tasks":[{"prompt":"a","status":"finished","created_at":"gestern"}]}"#, "ISO-8601"),
            (#"{"format":"zuruf-tasks","version":1,"tasks":[{"status":"finished"}]}"#, "Feld \"prompt\" fehlt"),
            (#"{"format":"zuruf-tasks","version":1,"tasks":[{"prompt":"a","status":"finished","notes":[""]}]}"#, "Notiz leer"),
        ]
        for (json, want) in bads {
            if case .failure(let e) = parse(json) { expect("\(e)".contains(want), "Import abgelehnt: \(want)", "→ \(e)") }
            else { expect(false, "Import abgelehnt: \(want)") }
        }
        expect(TaskImport.fingerprint(Array("a".utf8)) == "af63dc4c8601ec8c", "FNV-1a 64 Prüfwert", TaskImport.fingerprint(Array("a".utf8)))
        // Store: all or nothing, no second import of the same file.
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("zuruf-selftest-import-\(ProcessInfo.processInfo.processIdentifier)")
        defer { try? FileManager.default.removeItem(at: dir) }
        guard let st = try? TaskStore(folder: dir), case .success(let tasks) = parse(good) else { expect(false, "Import-Speicher öffnen"); return }
        let fp = TaskImport.fingerprint(Array(good.utf8))
        let r = try? st.importTasks(tasks, fingerprint: fp, source: "good.json")
        expect(r.map { $0 == (2, 1) } ?? false, "Import schreibt 2 Aufgaben, 1 Notiz", "\(String(describing: r))")
        var dup = false
        do { _ = try st.importTasks(tasks, fingerprint: fp, source: "good.json") } catch { dup = "\(error)".contains("schon importiert") }
        expect(dup, "gleiche Datei nicht zweimal")
        let h = st.history()
        expect(h.filter { !$0.isNote }.count == 2 && h.contains { $0.isNote && $0.text == "Ordner Rechnungen" }
               && h.contains { $0.text == "Rechnung ablegen" && $0.status == "finished" && $0.result == "ok" },
               "Import im Verlauf (verschlüsselt gespeichert, lesbar)", "\(h.map { $0.text })")
        expect(st.rawPromptBytes(1).map { !String(decoding: $0, as: UTF8.self).contains("Rechnung") } ?? false, "Import-Text verschlüsselt (DPAPI)")
    }
}

extension Selftest {
    // MARK: monitors with generated pictures (no screen access)

    /// Decodes a JPEG and returns the mean B, G, R of a square (center cx,cy in 0...1).
    static func meanColor(_ jpg: [UInt8], cx: Double, cy: Double, r: Int = 4) -> (b: Int, g: Int, r: Int)? {
        var ptr: UnsafeMutablePointer<UInt8>? = nil
        var w: Int32 = 0, h: Int32 = 0
        guard jpg.withUnsafeBufferPointer({ ff_decode_jpeg_bgra($0.baseAddress, Int32($0.count), &ptr, &w, &h) }) == 0, let p = ptr else { return nil }
        defer { ff_free(p) }
        let x0 = Int(cx * Double(w - 1)), y0 = Int(cy * Double(h - 1))
        var s = (0, 0, 0), n = 0
        for y in max(0, y0 - r)...min(Int(h) - 1, y0 + r) {
            for x in max(0, x0 - r)...min(Int(w) - 1, x0 + r) {
                let o = (y * Int(w) + x) * 4
                s.0 += Int(p[o]); s.1 += Int(p[o + 1]); s.2 += Int(p[o + 2]); n += 1
            }
        }
        return (s.0 / n, s.1 / n, s.2 / n)
    }

    static func monitors() {
        // Command "monitor N": strict like all commands.
        if case .success(let c)? = CommandParser.parse("monitor 2") { expect(c == .monitor(2) && c.text == "monitor 2" && !c.sendsInput, "monitor 2") }
        else { expect(false, "monitor 2") }
        for l in ["monitor", "monitor 0", "monitor 9", "monitor 1 2", "monitor x", "monitor 1,2"] {
            var bad = false
            if case .failure? = CommandParser.parse(l) { bad = true }
            expect(bad, "abgelehnt: \(l)")
        }
        // Generated monitors side by side.
        guard let fs = try? FakeScreens(spec: "1920x1080,1280x1024,800x600") else { expect(false, "FakeScreens"); return }
        expect(fs.monitors.map { "\($0.x),\($0.w)x\($0.h)" } == ["0,1920x1080", "1920,1280x1024", "3200,800x600"], "3 erzeugte Monitore nebeneinander",
               "\(fs.monitors)")
        for bad in ["1920", "10x10", "1920x1080,", Array(repeating: "100x100", count: 9).joined(separator: ",")] {
            expect((try? FakeScreens(spec: bad)) == nil, "--fake-screens abgelehnt: \(bad.prefix(20))")
        }
        // JPEG from a generated picture: size and colours survive scaling + encoding.
        let px = FakeScreen.pixels(index: 2, w: 400, h: 300)
        if let e = try? encodeJPEG(bgra: px, width: 400, height: 300, maxWidth: 160, quality: 90) {
            expect(e.width == 160 && e.height == 120 && jpegSize(e.jpeg).map { $0 == (160, 120) } ?? false, "JPEG 400x300 → 160x120",
                   "\(e.width)x\(e.height) \(String(describing: jpegSize(e.jpeg)))")
            let c = meanColor(e.jpeg, cx: 0.5, cy: 0.5)
            expect(c.map { abs($0.r - 240) <= 8 && abs($0.b - 127) <= 8 && abs($0.g - 127) <= 8 } ?? false, "Farbe Bildmitte stimmt (R=240, B≈G≈127)",
                   "\(String(describing: c))")
        } else { expect(false, "JPEG aus erzeugtem Bild") }
        expect((try? encodeJPEG(bgra: [1, 2, 3], width: 10, height: 10, maxWidth: 0, quality: 80)) == nil, "falsche Puffergröße abgelehnt")
        // Previews: each shows its own monitor (red channel marks the monitor).
        for i in [1, 2] {
            guard let p = try? fs.preview(i, maxWidth: 320) else { expect(false, "Vorschau Monitor \(i + 1)"); continue }
            let r = fs.monitors[i]
            let h = r.h * 320 / r.w
            expect(p.label == "Monitor \(i + 1) (Vorschau) \(r.w)x\(r.h) bei \(r.x),0" && p.width == 320 && p.height == h
                   && jpegSize(p.jpeg).map { $0 == (320, h) } ?? false, "Vorschau Monitor \(i + 1): \(p.label), 320x\(h)", "\(p.label) \(p.width)x\(p.height)")
            let c = meanColor(p.jpeg, cx: 0.9, cy: 0.1)
            let want = Int(FakeScreen.red(i))
            expect(c.map { abs($0.r - want) <= 8 && $0.b > 200 && $0.g < 60 } ?? false, "Vorschau Monitor \(i + 1) zeigt den richtigen Monitor (R=\(want), oben rechts)",
                   "\(String(describing: c))")
        }
        expect((try? fs.preview(3, maxWidth: 320)) == nil, "Vorschau eines fehlenden Monitors abgelehnt")
        // Thumbnails (freshness check) differ between monitors, equal for the same one.
        if let a = try? fs.open(0).thumb(), let a2 = try? fs.open(0).thumb(), let b = try? fs.open(1).thumb() {
            expect(a.width == 384 && a.height == 216, "Vorschaubild 384x216", "\(a.width)x\(a.height)")
            expect(thumbDiff(a, a2, screen: fs.monitors[0], at: nil) == 0, "gleicher Monitor = gleiches Vorschaubild")
            expect(thumbDiff(a, b, screen: fs.monitors[0], at: nil) > 0, "anderer Monitor = anderes Vorschaubild")
        } else { expect(false, "Vorschaubilder") }
        // inspect cut-out from a generated picture: right part of monitor 1.
        if let s = try? fs.open(0), let z = try? s.jpegRegion(x: 1700, y: 0, w: 200, h: 100, maxWidth: 800, quality: 90) {
            let c = meanColor(z.jpeg, cx: 0.5, cy: 0.5)
            expect(z.width == 200 && z.height == 100 && c.map { $0.b > 225 } ?? false, "Ausschnitt aus erzeugtem Bild", "\(z.width)x\(z.height) \(String(describing: c))")
        } else { expect(false, "Ausschnitt") }
        // Coordinates of a monitor that does not start at x = 0.
        if let s = try? fs.open(1) {
            let p = s.toScreen(0, 0, imageW: 1280, imageH: 1024)
            expect(p == (1920, 0) && s.toImage(1920 + 640, 512, imageW: 640, imageH: 512) == (320, 256), "Koordinaten Monitor 2", "\(p)")
        }
    }

    // MARK: overlay states (pure, no window)

    static func overlayStates() {
        let one = [TaskStore.HistoryEntry(isNote: false, created: "2026-12-19T10:00:00Z", status: "failed", text: "Mail senden", result: "")]
        let fail = ModelFailure(task: "Mail senden", message: "Verbindung zum Modell fehlgeschlagen – 3 Versuche")
        let err = StoreError(description: "gesperrt")
        let cases: [(String, OverlayContent, OverlayContent.Button, String)] = [
            ("leer", .make(running: nil, failure: nil, history: .success([])), .none, "leer"),
            ("Verlauf", .make(running: nil, failure: nil, history: .success(one)), .none, "liste aufgaben=1"),
            ("Verlauf-Fehler", .make(running: nil, failure: nil, history: .failure(err)), .none, "fehler gesperrt"),
            ("Modellfehler", .make(running: nil, failure: fail, history: .success(one)), .retry, "modellfehler 'Mail senden' liste"),
            ("Modellfehler + Verlauf-Fehler", .make(running: nil, failure: fail, history: .failure(err)), .retry, "modellfehler 'Mail senden' fehler"),
            ("läuft vor Modellfehler", .make(running: "Neu", failure: fail, history: .success(one)), .cancel, "läuft 'Neu'"),
        ]
        for (name, c, button, log) in cases {
            expect(c.button == button && c.log.hasPrefix(log), "Overlay \(name): Knopf \(button)", "→ \(c.button) \(c.log)")
        }
        let r = OverlayContent.make(running: nil, failure: fail, history: .success([]))
        expect(r.buttonTitle == "Erneut versuchen" && r.state.contains("Enter = erneut versuchen") && r.state.contains("Mail senden"),
               "Modellfehler-Text mit „Erneut versuchen“", r.state)
        expect(OverlayContent.make(running: "x", failure: nil, history: .success([])).buttonTitle == "Aufgabe abbrechen", "Knopf beim Laufen = abbrechen")
    }

    // MARK: import rollback when SQLite fails in the middle

    /// Isolated test store; a trigger makes SQLite fail at the 2nd task, after the 1st task,
    /// its meta row and its note are already written inside the transaction.
    static func importRollback() {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("zuruf-selftest-rollback-\(ProcessInfo.processInfo.processIdentifier)")
        defer { try? FileManager.default.removeItem(at: dir) }
        let good = #"{"format":"zuruf-tasks","version":1,"tasks":[{"prompt":"Erste","status":"finished","notes":["Notiz eins"]},{"prompt":"Zweite","status":"aborted"}]}"#
        guard let st = try? TaskStore(folder: dir), case .success(let tasks) = TaskImport.parse(Array(good.utf8), now: "2026-12-19T00:00:00Z") else {
            expect(false, "Rückweg: Testspeicher öffnen"); return
        }
        var raw: OpaquePointer? = nil
        guard sqlite3_open_v2(dir.appendingPathComponent("tasks.sqlite3").path, &raw, SQLITE_OPEN_READWRITE, nil) == SQLITE_OK else {
            expect(false, "Rückweg: zweite Verbindung"); return
        }
        defer { sqlite3_close(raw) }
        func exec(_ sql: String) -> Bool { sqlite3_exec(raw, sql, nil, nil, nil) == SQLITE_OK }
        func count(_ table: String) -> Int {
            var s: OpaquePointer? = nil
            defer { sqlite3_finalize(s) }
            guard sqlite3_prepare_v2(raw, "SELECT COUNT(*) FROM \(table)", -1, &s, nil) == SQLITE_OK, sqlite3_step(s) == SQLITE_ROW else { return -1 }
            return Int(sqlite3_column_int64(s, 0))
        }
        let tables = ["tasks", "task_meta", "note_files", "task_imports"]
        expect(exec("CREATE TABLE probe(n INTEGER); CREATE TRIGGER fail_second BEFORE INSERT ON tasks WHEN NEW.status = 'aborted' BEGIN INSERT INTO probe VALUES((SELECT COUNT(*) FROM tasks) * 100 + (SELECT COUNT(*) FROM note_files) * 10 + (SELECT COUNT(*) FROM task_meta)); SELECT RAISE(ABORT, 'Testfehler mitten im Import'); END;"),
               "Rückweg: Test-Trigger angelegt")
        let fp = TaskImport.fingerprint(Array(good.utf8))
        var msg = ""
        do { _ = try st.importTasks(tasks, fingerprint: fp, source: "rollback.json"); msg = "kein Fehler" } catch { msg = "\(error)" }
        expect(msg.contains("Import abgebrochen, nichts gespeichert"), "Rückweg: Import meldet Abbruch", msg)
        let after = tables.map(count)
        expect(after == [0, 0, 0, 0], "Rückweg: nach SQLite-Fehler ist nichts gespeichert (tasks, task_meta, note_files, task_imports)", "\(after)")
        // The trigger also wrote into "probe" – rolled back as well, so it is empty. Proof that the
        // failure came mid-transaction: run the same insert order without RAISE and read the probe.
        expect(count("probe") == 0, "Rückweg: auch die Zeile des Triggers ist zurückgerollt")
        expect(exec("DROP TRIGGER fail_second; CREATE TRIGGER probe_second BEFORE INSERT ON tasks WHEN NEW.status = 'aborted' BEGIN INSERT INTO probe VALUES((SELECT COUNT(*) FROM tasks) * 100 + (SELECT COUNT(*) FROM note_files) * 10 + (SELECT COUNT(*) FROM task_meta)); END;"),
               "Rückweg: Mess-Trigger statt Fehler")
        let r = try? st.importTasks(tasks, fingerprint: fp, source: "rollback.json")
        expect(r.map { $0 == (2, 1) } ?? false, "Rückweg: dieselbe Datei geht danach (Fingerabdruck wurde nicht gespeichert)", "\(String(describing: r))")
        var s: OpaquePointer? = nil
        var probe = -1
        if sqlite3_prepare_v2(raw, "SELECT n FROM probe", -1, &s, nil) == SQLITE_OK, sqlite3_step(s) == SQLITE_ROW { probe = Int(sqlite3_column_int64(s, 0)) }
        sqlite3_finalize(s)
        expect(probe == 111, "Rückweg: Fehlerstelle lag mitten im Import (1 Aufgabe, 1 Notiz, 1 Meta schon geschrieben)", "probe=\(probe)")
        expect(tables.map(count) == [2, 2, 1, 1], "Rückweg: zweiter Versuch vollständig", "\(tables.map(count))")
    }
}

extension Selftest {
    // MARK: freshness with generated pictures: frame id, time, thumbnail belong together

    static func freshness() {
        let rect = ScreenRect(x: 0, y: 0, w: 1920, h: 1080)
        let blockRect = ScreenRect(x: 900, y: 500, w: 200, h: 100)
        // Frame n starts at (n-1)*33 ms: frames 1–4 without block, from frame 5 (132 ms) with block.
        let s = FakeScreen(index: 0, rect: rect, change: .init(afterMs: 100, rect: blockRect))
        expect(s.block(at: 4) == nil && s.block(at: 5) != nil, "Testbild: Block erscheint mit Bild 5")
        let before = s.thumb(id: 2), alsoBefore = s.thumb(id: 3), after = s.thumb(id: 6)
        let target = (1000, 550), elsewhere = (200, 200)
        func v(_ pic: UInt64, _ ref: Thumb, _ now: Thumb?, _ p: (Int, Int)) -> Freshness.Verdict {
            Freshness.check(pictureFrameId: pic, reference: ref, now: now, screen: rect, point: p, threshold: 12).verdict
        }
        expect(v(2, before, before, target).isFresh, "frisch: kein neues Bild")
        expect(v(2, before, alsoBefore, target).isFresh, "frisch: neues Bild, Zielstelle gleich")
        expect(!v(2, before, after, target).isFresh, "veraltet: Block an der Zielstelle", "\(v(2, before, after, target))")
        expect(v(2, before, after, elsewhere).isFresh, "frisch: Block nur woanders")
        expect(!v(3, before, before, target).isFresh, "veraltet: Vorschaubild gehört zu anderem Bild als das Modell sah")
        expect(!v(2, before, nil, target).isFresh, "veraltet: aktuelles Bild nicht lesbar")
        expect(!v(6, after, before, elsewhere).isFresh, "veraltet: Bildnummer läuft rückwärts (Quelle neu)")
        // Snapshots while the frame changes: picture, thumbnail, id and time always from the same frame.
        let live = FakeScreen(index: 0, rect: rect, change: .init(afterMs: 120, rect: blockRect))
        var n = 0, bad: [String] = [], sawOld = false, sawNew = false
        let t0 = Clock.now()
        while Clock.since(t0) < 320 {
            guard let snap = try? live.snapshot(maxWidth: 640, quality: 85) else { bad.append("Fehler"); break }
            let id = snap.frame.frameId
            n += 1
            if snap.thumb.frameId != id { bad.append("id \(snap.thumb.frameId)≠\(id)") }
            if snap.thumb.pixels != live.thumb(id: id).pixels { bad.append("Vorschaubild≠Bild \(id)") }
            if snap.frame.frameQpc != live.qpc(of: id) { bad.append("Zeit≠Bild \(id)") }
            let hasBlock = live.block(at: id) != nil
            if hasBlock { sawNew = true } else { sawOld = true }
            if let c = meanColor(snap.frame.jpeg, cx: 1000.0 / 1919, cy: 550.0 / 1079) {
                let white = c.r > 235 && c.g > 235 && c.b > 235
                if white != hasBlock { bad.append("Bild \(id): Block=\(white), erwartet \(hasBlock)") }
            } else { bad.append("JPEG \(id) unlesbar") }
        }
        expect(bad.isEmpty && sawOld && sawNew, "Schnappschüsse über einen Bildwechsel: Bild, Vorschaubild, Nummer und Zeit passen (\(n) Stück)",
               "\(bad.prefix(3)) alt=\(sawOld) neu=\(sawNew)")
        // Frame time = arrival time of exactly this frame (not of a later one).
        expect(live.qpc(of: 3) - live.qpc(of: 2) > 0 && abs(Clock.ms(live.qpc(of: 2), live.qpc(of: 3)) - 33) < 0.5, "Zeitstempel je Bild 33 ms Abstand")
    }

    // MARK: Vorlauf-Runde: settle, Zaun vor der ersten Eingabe, Modifikatoren am Laufende

    static func settleAndFence() {
        // Modifikatoren nur loslassen, wenn der Lauf selbst Eingaben gesendet hat.
        expect(!Agent.releaseModifiersAtEnd(dryInput: false, inputSent: false), "Lauf ohne Eingabe: keine Tastenereignisse am Ende")
        expect(Agent.releaseModifiersAtEnd(dryInput: false, inputSent: true), "Lauf mit Eingabe: Modifikatoren loslassen")
        expect(!Agent.releaseModifiersAtEnd(dryInput: true, inputSent: true), "Trockenlauf: nie loslassen")

        let rect = ScreenRect(x: 0, y: 0, w: 1920, h: 1080)
        let block = ScreenRect(x: 900, y: 500, w: 200, h: 100)
        func settle(_ maxMs: Int, change: FakeScreen.Change? = nil, focusAfterMs: Double? = nil, stopAfterMs: Double? = nil,
                    pointer: (Int, Int) = (100, 100)) -> Settle.Result {
            let s = FakeScreen(index: 0, rect: rect, change: change)
            let t0 = Clock.now()
            return Settle.run(maxMs: maxMs, source: s, threshold: 12,
                              focus: { focusAfterMs.map { Clock.since(t0) >= $0 ? "b" : "a" } ?? "a" },
                              pointer: { pointer }, stop: { stopAfterMs.map { Clock.since(t0) >= $0 } ?? false })
        }
        func show(_ r: Settle.Result) -> String { "\(r.reason) nach \(fmt(r.ms)) ms (Abweichung \(fmt(r.diff)))" }
        var r = settle(300)
        expect(r.reason == "timeout" && r.ms >= 300 && r.ms < 450, "settle: ohne Änderung bis maxms", show(r))
        r = settle(1000, change: .init(afterMs: 250, rect: block))
        expect(r.reason == "change" && r.ms >= 250 && r.ms < 450, "settle: sichtbare Änderung beendet das Warten", show(r))
        r = settle(1000, change: .init(afterMs: 40, rect: block))
        expect(r.reason == "change" && r.ms >= 120 && r.ms < 250, "settle: frühe Änderung zählt erst nach 120 ms", show(r))
        r = settle(1000, focusAfterMs: 200)
        expect(r.reason == "focus" && r.ms >= 200 && r.ms < 350, "settle: Fokuswechsel beendet das Warten", show(r))
        r = settle(50)
        expect(r.reason == "timeout" && r.ms >= 50 && r.ms < 150, "settle: maxms unter 120 ms gilt", show(r))
        r = settle(1000, stopAfterMs: 100)
        expect(r.reason == "stopped" && r.ms >= 100 && r.ms < 250, "settle: Esc Esc / neue Anweisung bricht ab", show(r))
        let small = ScreenRect(x: 1000, y: 500, w: 30, h: 30)
        r = settle(1000, change: .init(afterMs: 150, rect: small))
        expect(r.reason == "change" && r.ms < 400, "settle: kleine Änderung (Menüpunkt) zählt", show(r))
        r = settle(400, change: .init(afterMs: 150, rect: small), pointer: (1000, 500))
        expect(r.reason == "timeout", "settle: Änderung nur unter dem Mauszeiger zählt nicht", show(r))

        // Kacheln und Bereiche.
        expect(TileDiff.thumbRect(rect, screen: rect, width: 384, height: 216) == ThumbRect(x0: 0, y0: 0, x1: 384, y1: 216), "Zaun: ganzer Monitor = ganzes Vorschaubild")
        expect(TileDiff.thumbRect(ScreenRect(x: 2000, y: 0, w: 500, h: 500), screen: rect, width: 384, height: 216) == nil, "Zaun: Fenster auf anderem Monitor = kein Bereich")
        let base = FakeScreen(index: 0, rect: rect)
        let ref = base.thumb(id: 1)
        expect(!TileDiff.changed(ref, Thumb(pixels: [0], width: 1, height: 1, frameId: 2), threshold: 12).tiles.isEmpty, "Zaun: andere Bildgröße = geändert")
        func paint(_ t: Thumb, _ rs: [ScreenRect], id: UInt64, v: UInt8 = 255) -> Thumb {
            var px = t.pixels
            for q in rs {
                guard let tr = TileDiff.thumbRect(q, screen: rect, width: t.width, height: t.height) else { continue }
                for y in tr.y0..<tr.y1 { for x in tr.x0..<tr.x1 { px[y * t.width + x] = v } }
            }
            return Thumb(pixels: px, width: t.width, height: t.height, frameId: id)
        }
        let win = ScreenRect(x: 600, y: 300, w: 800, h: 500)
        let region = TileDiff.thumbRect(win, screen: rect, width: ref.width, height: ref.height)
        func fv(_ s: [Thumb], skip: [ScreenRect] = []) -> ScreenFence.Verdict {
            ScreenFence.verdict(reference: ref, samples: s, region: region,
                                skip: skip.compactMap { TileDiff.thumbRect($0, screen: rect, width: ref.width, height: ref.height) }, threshold: 12)
        }
        let chat = ScreenRect(x: 700, y: 400, w: 300, h: 200)   // anderer Chat im selben Fenster
        expect(!fv([ref]).stale, "Zaun: unverändert = frisch")
        expect(fv([paint(ref, [chat], id: 5)]).stale, "Zaun: anderer Inhalt im Vordergrundfenster = veraltet")
        expect(fv([paint(ref, [chat], id: 5), paint(ref, [chat], id: 6)]).stale, "Zaun: Änderung steht still = veraltet")
        expect(!fv([paint(ref, [ScreenRect(x: 50, y: 50, w: 300, h: 200)], id: 5)]).stale, "Zaun: Änderung außerhalb des Vordergrundfensters = frisch")
        let video = ScreenRect(x: 1100, y: 600, w: 200, h: 150)
        let vv = fv([paint(ref, [video], id: 5, v: 255), paint(ref, [video], id: 6, v: 0)])
        expect(!vv.stale && vv.moving > 0, "Zaun: nur Video/Animation = frisch", "\(vv)")
        let mix = fv([paint(ref, [video, chat], id: 5), paint(paint(ref, [video], id: 6, v: 0), [chat], id: 6)])
        expect(mix.stale && mix.persistent > 0, "Zaun: Video und stehende Änderung = veraltet", "\(mix)")
        let ptr = ScreenRect(x: 1205, y: 705, w: 50, h: 50)
        expect(!fv([paint(ref, [ptr], id: 5)], skip: [TileDiff.pointerBox((1205, 705))]).stale, "Zaun: nur der Mauszeiger hat sich bewegt = frisch")
        expect(fv([paint(ref, [ptr], id: 5)]).stale, "Zaun: gleiche Änderung ohne Zeiger dort = veraltet")
        expect(!fv([paint(ref, [ScreenRect(x: 1000, y: 450, w: 12, h: 10)], id: 5)]).stale, "Zaun: winzige Änderung (Zähler) = frisch")
        expect(fv([]).stale, "Zaun: kein aktuelles Bild = veraltet")

        // Fenster, Eingabefeld und Titel.
        let moved = ScreenRect(x: 610, y: 300, w: 800, h: 500)
        func cc(_ kb: Bool, _ a: ScreenRect?, _ b: ScreenRect?, _ fa: String, _ fb: String) -> String? {
            ScreenFence.contextChange(keyboard: kb, rectAtFrame: a, rectNow: b, focusAtFrame: fa, focusNow: fb)
        }
        expect(cc(true, win, win, "1|2|Chat A", "1|2|Chat A") == nil, "Zaun: gleiches Fenster, Feld und Titel = frisch")
        expect(cc(false, win, moved, "1|2|A", "1|2|A") != nil, "Zaun: Fenster verschoben = veraltet (Maus)")
        expect(cc(true, win, win, "1|2|Chat A", "1|2|Chat B") != nil, "Zaun: anderer Titel = veraltet (Tasten)")
        expect(cc(true, win, win, "1|2|A", "1|3|A") != nil, "Zaun: anderes Eingabefeld = veraltet (Tasten)")
        expect(cc(false, win, win, "1|2|Chat A", "1|2|Chat B") == nil, "Zaun: Titel zählt nicht für Maus (Zielstelle wird geprüft)")
        expect(cc(true, nil, win, "", "1|2|A") != nil, "Zaun: Fenster neu = veraltet")

        // Pixel-Zaun: nur koordinatenabhängige Klicks/Ziehen und kritische Tasten prüfen Pixel.
        expect(!Agent.needsPixelFence(.move(x: 10, y: 10)), "Zaun: move braucht keinen Pixel-Zaun")
        expect(!Agent.needsPixelFence(.scroll(dy: 3, dx: 0)), "Zaun: scroll braucht keinen Pixel-Zaun")
        expect(!Agent.needsPixelFence(.press(key: "left", repeatCount: 1)), "Zaun: press left braucht keinen Pixel-Zaun")
        expect(!Agent.needsPixelFence(.press(key: "right", repeatCount: 1)), "Zaun: press right braucht keinen Pixel-Zaun")
        expect(!Agent.needsPixelFence(.press(key: "up", repeatCount: 1)), "Zaun: press up braucht keinen Pixel-Zaun")
        expect(!Agent.needsPixelFence(.press(key: "down", repeatCount: 1)), "Zaun: press down braucht keinen Pixel-Zaun")
        expect(!Agent.needsPixelFence(.press(key: "esc", repeatCount: 1)), "Zaun: press esc braucht keinen Pixel-Zaun")
        expect(Agent.needsPixelFence(.click(x: 10, y: 10, button: .left, count: 1)), "Zaun: click behält Pixel-Zaun")
        expect(Agent.needsPixelFence(.type("abc")), "Zaun: type behält Pixel-Zaun")
        expect(Agent.needsPixelFence(.press(key: "enter", repeatCount: 1)), "Zaun: press enter behält Pixel-Zaun")
        expect(Agent.needsPixelFence(.press(key: "space", repeatCount: 1)), "Zaun: press space behält Pixel-Zaun")
        expect(Agent.needsPixelFence(.hotkey(["ctrl", "v"])), "Zaun: hotkey behält Pixel-Zaun")
    }
}
