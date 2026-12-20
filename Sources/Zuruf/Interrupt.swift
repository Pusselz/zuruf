import WinSDK
import Foundation

/// Watches real user input with low-level hooks while a task runs.
/// - Input with our marker in dwExtraInfo is ignored (that is Zuruf itself).
/// - Esc twice within 600 ms -> abort.
/// - Other real key presses, mouse clicks or a mouse move > 40 px -> interrupt.
///   Desktop (softIdle): only while Zuruf executes input (first to last SendInput of a step).
///   Outside of that the input is only noted (activity); the agent drops the step and takes a new picture.
/// - Input into Zuruf's own windows (uiPids: island, overlay) is ignored. Esc Esc always stops.
/// The hooks must be installed on a thread with a message loop (main thread).
enum InterruptReason: String { case doubleEsc = "doppeltes Esc", userInput = "Eingabe durch Nutzer", hostStop = "Stopp vom Host", userStop = "Abbruch im Eingabefeld" }

/// Real user input that did not interrupt (desktop, outside of the execution phase).
struct UserActivity {
    /// Key presses, clicks and wheel events.
    var acts = 0
    /// Mouse moves over 40 px.
    var moves = 0
    /// Time of the last real input event (Clock ticks, 0 = none yet).
    var last: Int64 = 0
    /// Last event as text (for the log).
    var what = ""
}

final class InterruptMonitor {
    static let shared = InterruptMonitor()

    /// true while the agent executes; hooks only react then.
    let armed = Locked(false)
    /// true while a confirmation dialog is open (user input is expected then).
    let paused = Locked(false)
    /// true while Zuruf Live shows an approval card (ZURUF_GUARD wait, or {"hold": true}
    /// during a model step): keys and mouse moves do not interrupt (you press the approval key),
    /// Esc Esc still stops, mouse clicks and the wheel still interrupt (fail-closed).
    let keysHeld = Locked(false)
    let reason = Locked<InterruptReason?>(nil)
    /// What triggered the interrupt (for the log).
    let detail = Locked("")
    var interruptOnUserInput = true
    /// Desktop (Zuruf Live): user input interrupts only while `executing`; otherwise it is noted in `activity`.
    var softIdle = false
    /// true from the first SendInput of a step until the step ends.
    let executing = Locked(false)
    let activity = Locked(UserActivity())
    /// Processes of Zuruf's own windows (island, overlay; --ui-pids): input there is never an interruption.
    let uiPids = Locked<Set<DWORD>>([])
    /// true while Zuruf's own input field is open: typing there is not an
    /// interruption, the agent waits instead (new instruction, Skydive 7.3 Nr. 16).
    let overlayOpen = Locked(false)
    /// Zuruf's own shortcut: pressing it never interrupts (7.5: reserved for you).
    let hotkey = Locked<Hotkey?>(nil)
    /// Modifiers held right now (real input only), and whether the current
    /// modifier press was part of a shortcut or another key.
    fileprivate var heldMods: Set<String> = []
    fileprivate var modsUsed = false
    /// All modifiers of the current press. Strg+Alt tapped alone switches Zuruf Live's
    /// microphone: that never interrupts (you talk to the running task).
    fileprivate var chord: Set<String> = []

    private var kbHook: HHOOK? = nil
    private var mouseHook: HHOOK? = nil
    fileprivate var lastEsc: Int64 = 0
    fileprivate var moveStart: POINT? = nil

    /// Installs the hooks on an own thread with its own message loop and high
    /// priority. Every input event in Windows waits for this callback, so it must
    /// never wait behind UI work.
    func install() {
        let ready = DispatchSemaphore(value: 0)
        let t = Thread { [self] in
            SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_TIME_CRITICAL)
            kbHook = SetWindowsHookExW(WH_KEYBOARD_LL, keyboardProc, GetModuleHandleW(nil), 0)
            mouseHook = SetWindowsHookExW(WH_MOUSE_LL, mouseProc, GetModuleHandleW(nil), 0)
            if kbHook == nil || mouseHook == nil { say("Warnung: Eingabe-Hooks nicht installiert (\(lastErrorText()))") }
            ready.signal()
            var msg = MSG()
            while GetMessageW(&msg, nil, 0, 0) { DispatchMessageW(&msg) }
        }
        t.start()
        ready.wait()
    }

    func arm() {
        reason.set(nil); detail.set(""); moveStart = nil; lastEsc = 0; modsUsed = false
        executing.set(false); activity.set(UserActivity()); armed.set(true)
    }
    func disarm() { armed.set(false); executing.set(false) }
    /// Stop from the host process (pipe "stop") or the overlay button. Only while a task runs.
    func requestStop(_ r: InterruptReason = .hostStop) { if armed.get() { trigger(r, r.rawValue) } }

    func trigger(_ r: InterruptReason, _ what: String) {
        reason.update { if $0 == nil || r == .doubleEsc { $0 = r } }
        detail.update { if $0.isEmpty { $0 = what } }
    }

    /// Real user input: interrupt, or (desktop, not executing) only note it.
    fileprivate func userInput(_ what: String, move: Bool = false) {
        let now = Clock.now()
        activity.update { a in
            if move { a.moves += 1 } else { a.acts += 1 }
            a.last = now; a.what = what
        }
        if !softIdle || executing.get() { trigger(.userInput, what) }
    }

    /// Time of real input that is too small to count (e.g. a short mouse move), for the idle wait.
    fileprivate func touch() { let now = Clock.now(); activity.update { $0.last = now } }

    /// Does this window belong to Zuruf's own UI (island, overlay)?
    func isOwnUI(_ h: HWND?) -> Bool {
        guard let h else { return false }
        let pids = uiPids.get()
        if pids.isEmpty { return false }
        var pid: DWORD = 0
        GetWindowThreadProcessId(GetAncestor(h, UINT(GA_ROOT)) ?? h, &pid)
        return pids.contains(pid)
    }

    /// Pure rule (self-test): does real input interrupt now? Esc Esc is handled separately and always stops.
    static func interrupts(softIdle: Bool, executing: Bool, ownUI: Bool) -> Bool {
        !ownUI && (!softIdle || executing)
    }
}

private func modifierName(_ vk: DWORD) -> String? {
    switch vk {
    case 0x10, 0xA0, 0xA1: return "shift"
    case 0x11, 0xA2, 0xA3: return "ctrl"
    case 0x12, 0xA4, 0xA5: return "alt"
    case 0x5B, 0x5C: return "win"
    default: return nil
    }
}

private func keyboardProc(_ code: Int32, _ wParam: WPARAM, _ lParam: LPARAM) -> LRESULT {
    let m = InterruptMonitor.shared
    if code == HC_ACTION, let k = UnsafePointer<KBDLLHOOKSTRUCT>(bitPattern: Int(lParam))?.pointee,
       k.dwExtraInfo != zurufInputMarker {
        let down = wParam == WPARAM(WM_KEYDOWN) || wParam == WPARAM(WM_SYSKEYDOWN)
        let mod = modifierName(k.vkCode)
        // Modifier alone: decide on release (it may be the start of our own shortcut).
        var wasLoneModifier = false
        if let mod {
            if down { if m.heldMods.isEmpty { m.modsUsed = false; m.chord = [] }; m.heldMods.insert(mod); m.chord.insert(mod) }
            else {
                m.heldMods.remove(mod)
                wasLoneModifier = m.heldMods.isEmpty && !m.modsUsed && m.chord != ["ctrl", "alt"]
            }
        }
        if m.armed.get(), !m.paused.get() {
            // Typing in Zuruf's own field, or keys for an open approval card: only Esc Esc stops.
            // Zuruf's own window in front (island, overlay): keys there are no interruption.
            let quiet = m.overlayOpen.get() || m.keysHeld.get() || m.isOwnUI(GetForegroundWindow())
            if down && k.vkCode == 0x1B {
                // Esc Esc always stops, also from the open input field.
                let now = Clock.now()
                if m.lastEsc != 0 && Clock.ms(m.lastEsc, now) < 600 { m.trigger(.doubleEsc, "Esc Esc") }
                m.lastEsc = now
                if m.interruptOnUserInput && !quiet { m.userInput("Taste Esc") }
            } else if down && mod == nil {
                m.modsUsed = !m.heldMods.isEmpty
                let isOwnShortcut = m.hotkey.get().map { $0.vk == Int32(k.vkCode) && Set($0.modifiers) == m.heldMods } ?? false
                if m.interruptOnUserInput && !quiet && !isOwnShortcut {
                    m.userInput("Taste vk=\(k.vkCode) flags=\(k.flags) extra=\(k.dwExtraInfo)")
                }
            } else if wasLoneModifier && m.interruptOnUserInput && !quiet {
                m.userInput("Taste vk=\(k.vkCode) (losgelassen) flags=\(k.flags)")
            }
        }
    }
    return CallNextHookEx(nil, code, wParam, lParam)
}

private func mouseProc(_ code: Int32, _ wParam: WPARAM, _ lParam: LPARAM) -> LRESULT {
    let m = InterruptMonitor.shared
    if code == HC_ACTION, m.armed.get(), !m.paused.get(), !m.overlayOpen.get(), m.interruptOnUserInput,
       let s = UnsafePointer<MSLLHOOKSTRUCT>(bitPattern: Int(lParam))?.pointee,
       s.dwExtraInfo != zurufInputMarker {
        let msg = UINT(wParam)
        let injected = (s.flags & DWORD(LLMHF_INJECTED)) != 0
        if msg == UINT(WM_LBUTTONDOWN) || msg == UINT(WM_RBUTTONDOWN) || msg == UINT(WM_MBUTTONDOWN) || msg == UINT(WM_MOUSEWHEEL) {
            // Click or wheel on Zuruf's own window (island, overlay): no interruption.
            if !m.isOwnUI(WindowFromPoint(s.pt)) {
                m.userInput("Maustaste/Rad msg=\(msg) flags=\(s.flags) extra=\(s.dwExtraInfo)")
            }
        } else if msg == UINT(WM_MOUSEMOVE), !injected, m.isOwnUI(WindowFromPoint(s.pt)) {
            // Pointer over the island/overlay: not counted; afterwards measure from here.
            m.moveStart = s.pt
        } else if msg == UINT(WM_MOUSEMOVE) {
            // SetCursorPos (used as fine correction) creates moves without marker;
            // those are not injected-by-hardware but have LLMHF_INJECTED set.
            if m.keysHeld.get() {
                // Approval card open: moves do not interrupt; afterwards measure from here.
                if !injected { m.moveStart = s.pt }
            } else if !injected {
                if let st = m.moveStart {
                    if abs(Int(s.pt.x - st.x)) + abs(Int(s.pt.y - st.y)) > 40 {
                        m.userInput("Mausbewegung \(st.x),\(st.y) -> \(s.pt.x),\(s.pt.y) flags=\(s.flags) extra=\(s.dwExtraInfo)", move: true)
                        m.moveStart = s.pt        // desktop: count the next 40 px from here
                    } else { m.touch() }
                } else { m.moveStart = s.pt }
            }
        }
    }
    return CallNextHookEx(nil, code, wParam, lParam)
}
