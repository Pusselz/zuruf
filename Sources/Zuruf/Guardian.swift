import WinSDK
import Foundation

/// Review step before every input action. Modeled on what the Skydive analysis
/// found ("Guardian"): no action runs before it is cleared, and only one review
/// runs at a time. Here the review is local (Safety rules). A remote reviewer
/// (e.g. a second model) can be added behind the same function later;
/// --review-delay-ms simulates its latency for measurements.
final class Guardian {
    private let lock = NSLock()   // one review at a time
    var simulatedDelayMs = 0
    let log: RunLog

    init(log: RunLog) { self.log = log }

    struct Review {
        let verdict: SafetyVerdict
        let ms: Double
    }

    func review(_ cmd: Command, id: Int, foreground: HWND?, pointerTargets: [HWND?] = []) -> Review {
        lock.lock()
        defer { lock.unlock() }
        let t0 = Clock.now()
        log.event("review.started", ["id": id, "cmd": cmd.text])
        let v = Safety.check(cmd, foreground: foreground, pointerTargets: pointerTargets)
        if simulatedDelayMs > 0 { Sleep(DWORD(simulatedDelayMs)) }
        let ms = Clock.since(t0)
        let vText: String
        switch v {
        case .allow: vText = "allow"
        case let .confirm(w): vText = "confirm: \(w)"
        case let .block(w): vText = "block: \(w)"
        }
        log.event("review.finished", ["id": id, "verdict": vText, "review_ms": ms])
        return Review(verdict: v, ms: ms)
    }
}
