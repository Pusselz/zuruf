import WinSDK
import Foundation

// Host and agent in two processes, connected by a named pipe (model: chapter 7.1).
//
//   Zuruf host --task TEXT [run options]
//     1. creates \\.\pipe\zuruf-<16 random bytes hex> (only this user, one instance, local only)
//     2. starts "Zuruf agent --pipe <id> [run options]" and accepts only that PID
//        and only this same program file
//     3. handshake {"home","token"}: the agent must return the token, all within 5 s
//     4. {"sequence":0,"settings":{…}} -> agent answers {"event":"ready"}
//     5. control messages with rising sequence: task, stop, shutdown
//   The agent sends events back: ready, started, done, error.

/// Pipe side of the agent process.
final class AgentControl {
    let channel: PipeChannel
    init(_ c: PipeChannel) { channel = c }

    func send(_ obj: [String: Any]) { try? channel.send(obj) }

    /// Reads control messages until shutdown or until the host is gone.
    /// Every exit path stops a running task and ends the main message loop.
    func startReader(mainThread: DWORD, isBusy: @escaping () -> Bool, onTask: @escaping (String) -> Void) {
        Thread { [self] in
            var lastSeq = 0
            var why = "Host hat beendet"
            while true {
                let m: [String: Any]
                do { m = try channel.receive() } catch { why = "Host-Verbindung weg (\(error))"; break }
                guard let seq = m["sequence"] as? Int, seq == lastSeq + 1 else {
                    why = "falsche Reihenfolge der Nachrichten"; send(["event": "error", "text": why]); break
                }
                lastSeq = seq
                if let t = m["task"] as? String { onTask(t) }
                else if m["stop"] != nil { InterruptMonitor.shared.requestStop() }
                else if m["shutdown"] != nil { break }
                else { send(["event": "error", "text": "unbekannte Nachricht"]) }
            }
            say("Agent: Ende – \(why)")
            InterruptMonitor.shared.requestStop()
            for _ in 0..<50 where isBusy() { Sleep(100) }
            PostThreadMessageW(mainThread, UINT(WM_QUIT), 0, 0)
        }.start()
    }
}

/// "Zuruf agent --pipe ID": connect, check the other end, answer the handshake.
func runAgentProcess(_ args: Args) -> Int32 {
    guard let id = args.opts["pipe"], id.count == 32, id.allSatisfy(\.isHexDigit) else { say("Agent: --pipe fehlt oder ungültig"); return 1 }
    do {
        let h = try PipeSecurity.connect(id: id, timeoutMs: 5000)
        let ch = PipeChannel(handle: h)
        // The server end must be this same program (a Zuruf host), nothing else.
        guard let spid = PipeSecurity.serverPid(h), let img = PipeSecurity.imagePath(pid: spid),
              PipeSecurity.sameFile(img, PipeSecurity.ownImagePath()) else {
            say("Agent: Pipe gehört nicht zu Zuruf – Abbruch"); return 7
        }
        let delay = args.int("test-hello-delay-ms", 0)
        if delay > 0 { Sleep(DWORD(delay)) }
        let hello = try ch.receive(timeoutMs: 5000)
        guard let token = hello["token"] as? String, token.count == 64 else { say("Agent: Handshake ungültig"); return 7 }
        try ch.send(["token": args.flags.contains("test-bad-token") ? String(repeating: "0", count: 64) : token])
        let s = try ch.receive(timeoutMs: 5000)
        guard s["sequence"] as? Int == 0, s["settings"] is [String: Any] else { say("Agent: Einstellungen fehlen"); return 7 }
        say("Agent: verbunden mit Host PID \(spid)")
        return runAgent(args, interactive: false, control: AgentControl(ch))
    } catch {
        say("Agent: \(error)")
        return 7
    }
}

/// "Zuruf host --task TEXT [run options]".
func runHost(_ args: Args) -> Int32 {
    guard let task = args.opts["task"] else { say("--task fehlt"); return 1 }
    let log = RunLog(prefix: "host")
    let id = PipeSecurity.randomHex(16)
    let server: HANDLE
    do { server = try PipeSecurity.createServer(id: id) } catch { say("Host: \(error)"); return 4 }
    if args.flags.contains("print-pipe") { say("PIPE \(PipeSecurity.path(id))") }
    let launchDelay = args.int("test-launch-delay-ms", 0)
    if launchDelay > 0 { Sleep(DWORD(launchDelay)) }

    // Pass the run options through, without the host's own options.
    let hostOnly: Set = ["--task", "--test-expect-image", "--test-launch-delay-ms", "--stop-after-ms"]
    var pass: [String] = []
    var it = CommandLine.arguments.dropFirst(2).makeIterator()
    while let a = it.next() {
        if hostOnly.contains(a) { _ = it.next(); continue }
        if a == "--print-pipe" { continue }
        pass.append(a)
    }
    let child = Process()
    child.executableURL = URL(fileURLWithPath: PipeSecurity.ownImagePath())
    child.arguments = ["agent", "--pipe", id] + pass
    let t0 = Clock.now()
    do { try child.run() } catch { CloseHandle(server); say("Host: Agent nicht startbar (\(error))"); return 4 }
    let expectedPid = DWORD(child.processIdentifier)

    func reject(_ why: String) -> Int32 {
        say("Host: Agent abgelehnt – \(why)")
        log.event("host.rejected", ["reason": why])
        if child.isRunning { child.terminate() }
        return 7
    }

    do { try PipeSecurity.waitForClient(server, timeoutMs: 5000) } catch {
        CloseHandle(server); return reject("\(error)")
    }
    let ch = PipeChannel(handle: server)
    let pid = PipeSecurity.clientPid(server) ?? 0
    guard pid == expectedPid else { return reject("unerwarteter Prozess an der Pipe (PID \(pid), erwartet \(expectedPid))") }
    let expectedImage = args.opts["test-expect-image"] ?? PipeSecurity.ownImagePath()
    guard let img = PipeSecurity.imagePath(pid: pid), PipeSecurity.sameFile(img, expectedImage) else {
        return reject("unerwartetes Programm an der Pipe")
    }

    let seq = Locked(0)
    func next() -> Int { seq.update { $0 += 1; return $0 } }
    var result: Int32 = 4
    do {
        let token = PipeSecurity.randomHex(32)
        try ch.send(["home": args.opts["store-dir"] ?? "", "token": token])
        let left = max(0, 5000 - Clock.since(t0))
        let reply = try ch.receive(timeoutMs: DWORD(left))
        guard reply["token"] as? String == token else { return reject("Token falsch") }
        let handshakeMs = Clock.since(t0)
        try ch.send(["sequence": 0, "settings": ["protocol": 1]])
        let ready = try ch.receive(timeoutMs: 5000)
        guard ready["event"] as? String == "ready" else { return reject("keine Bereitmeldung") }
        say("Host: Agent PID \(pid) verbunden, Start bis Handshake \(fmt(handshakeMs)) ms, bereit nach \(fmt(Clock.since(t0))) ms")
        log.event("host.ready", ["pid": Int(pid), "handshake_ms": handshakeMs, "ready_ms": Clock.since(t0)])

        try ch.send(["sequence": next(), "task": task])
        let stopAfter = args.int("stop-after-ms", 0)
        if stopAfter > 0 {
            Thread { Sleep(DWORD(stopAfter)); say("Host: sende stop"); try? ch.send(["sequence": next(), "stop": true]) }.start()
        }
        while true {
            let e = try ch.receive()
            let kind = e["event"] as? String ?? "?"
            say("Host: Ereignis \(kind)\((e["result"] as? String).map { " – \($0)" } ?? "")\((e["text"] as? String).map { " – \($0)" } ?? "")")
            log.event("host.event", ["kind": kind])
            if kind == "done" { result = Int32(e["exit"] as? Int ?? 4); break }
            if kind == "error" { result = 4; break }
        }
        try? ch.send(["sequence": next(), "shutdown": true])
    } catch {
        say("Host: \(error)")
        if let pe = error as? PipeError, pe.isTimeout { return reject("\(error)") }
    }
    for _ in 0..<50 where child.isRunning { Sleep(100) }
    if child.isRunning { say("Host: Agent reagiert nicht – wird beendet"); child.terminate() }
    else { say("Host: Agent beendet (Code \(child.terminationStatus))") }
    return result
}
