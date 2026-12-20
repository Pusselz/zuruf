import WinSDK
import Foundation

// Win32 UI: input overlay, "running" indicator, confirmation dialog.
// Both windows are hidden from screen capture (SetWindowDisplayAffinity),
// so the model never sees them.

let WM_APP_STATUS = UINT(WM_APP) + 1
let WM_APP_DONE = UINT(WM_APP) + 2
let WM_APP_REFRESH = UINT(WM_APP) + 3
let WM_APP_SHOT = UINT(WM_APP) + 4
let WDA_EXCLUDEFROMCAPTURE_: DWORD = 0x11
let HOTKEY_ID: Int32 = 1

/// The last task ended because the model could not be reached.
struct ModelFailure: Equatable { let task: String; let message: String }

/// What the overlay shows. Pure, so the selftest checks every state without a window.
struct OverlayContent: Equatable {
    enum Button: Equatable { case none, cancel, retry }
    let state: String
    /// One line for the console ("Overlay: …"), tests read it.
    let log: String
    let button: Button

    static func make(running: String?, failure: ModelFailure?, history: Result<[TaskStore.HistoryEntry], Error>) -> OverlayContent {
        var state: String, log: String
        switch history {
        case .success(let h) where h.isEmpty:
            state = "Noch keine gespeicherten Aufgaben. Tippe oben eine Aufgabe ein."
            log = "leer"
        case .success(let h):
            let notes = h.filter { $0.isNote }.count
            state = "Verlauf: \(h.count - notes) Aufgaben, \(notes) Notizen"
            log = "liste aufgaben=\(h.count - notes) notizen=\(notes) erste='\(h.first.map { $0.text } ?? "")'"
        case .failure(let e):
            state = "Verlauf nicht verfügbar: \(e)  –  F5 = erneut versuchen"
            log = "fehler \(e)"
        }
        if let r = running {
            return OverlayContent(state: "Läuft: \(r)  –  Enter = neue Anweisung", log: "läuft '\(r)' " + log, button: .cancel)
        }
        if let f = failure {
            return OverlayContent(state: "Modell nicht erreichbar: „\(f.task)“ wurde nicht ausgeführt  –  Enter = erneut versuchen",
                                  log: "modellfehler '\(f.task)' " + log, button: .retry)
        }
        return OverlayContent(state: state, log: log, button: .none)
    }

    var buttonTitle: String { button == .retry ? "Erneut versuchen" : "Aufgabe abbrechen" }
}

final class UI {
    static let shared = UI()

    var indicator: HWND? = nil
    var overlay: HWND? = nil
    var edit: HWND? = nil
    var stateLabel: HWND? = nil
    var list: HWND? = nil
    var cancelButton: HWND? = nil
    var hintLabel: HWND? = nil
    // Settings page (F2)
    var settingsLabel: HWND? = nil
    var hotkeyEdit: HWND? = nil
    var mouseCheck: HWND? = nil
    var saveButton: HWND? = nil
    private(set) var settingsMode = false
    var currentSettings: (() -> Settings)? = nil
    /// Saves hotkey text + "mouse fast". Returns (ok, message for the state line).
    var onSaveSettings: ((String, Bool) -> (ok: Bool, message: String))? = nil
    var font: HFONT? = nil
    var smallFont: HFONT? = nil
    let statusText = Locked("")
    /// Called on the main thread when the user submits a task in the overlay.
    var onSubmit: ((String) -> Void)? = nil
    /// Called on the main thread when the agent thread has finished.
    var onDone: (() -> Void)? = nil
    var quitWhenDone = false

    // Overlay data (main thread only).
    /// Loads saved tasks and notes. Throws when the task store is not available.
    var loadHistory: (() throws -> [TaskStore.HistoryEntry])? = nil
    /// Text of the running task, nil when idle.
    var runningTask: (() -> String?)? = nil
    /// Stops the running task ("Abbrechen" in the overlay).
    var onCancel: (() -> Void)? = nil
    /// Last model connection failure, nil when none (shown with "Erneut versuchen").
    var modelFailure: (() -> ModelFailure?)? = nil
    /// Starts the failed task again.
    var onRetry: ((String) -> Void)? = nil
    private var buttonAction = OverlayContent.Button.none
    private(set) var history: [TaskStore.HistoryEntry] = []
    /// Test option --overlay-shot FILE: draws only the overlay window into a BMP.
    var overlayShotPath: String? = nil

    private let indicatorClass = wide("ZurufIndicator")
    private let overlayClass = wide("ZurufOverlay")

    func create() {
        let inst = GetModuleHandleW(nil)
        font = CreateFontW(-22, 0, 0, 0, 500, 0, 0, 0, DWORD(DEFAULT_CHARSET), 0, 0, DWORD(CLEARTYPE_QUALITY), 0,
                           wide("Segoe UI").withUnsafeBufferPointer { $0.baseAddress })
        smallFont = CreateFontW(-17, 0, 0, 0, 400, 0, 0, 0, DWORD(DEFAULT_CHARSET), 0, 0, DWORD(CLEARTYPE_QUALITY), 0,
                                wide("Segoe UI").withUnsafeBufferPointer { $0.baseAddress })

        indicatorClass.withUnsafeBufferPointer { cls in
            var wc = WNDCLASSEXW()
            wc.cbSize = UINT(MemoryLayout<WNDCLASSEXW>.size)
            wc.lpfnWndProc = uiWndProc
            wc.hInstance = inst
            wc.lpszClassName = cls.baseAddress
            wc.hCursor = LoadCursorW(nil, UnsafePointer<WCHAR>(bitPattern: 32512))
            RegisterClassExW(&wc)
        }
        overlayClass.withUnsafeBufferPointer { cls in
            var wc = WNDCLASSEXW()
            wc.cbSize = UINT(MemoryLayout<WNDCLASSEXW>.size)
            wc.lpfnWndProc = uiWndProc
            wc.hInstance = inst
            wc.lpszClassName = cls.baseAddress
            wc.hbrBackground = CreateSolidBrush(rgb(32, 33, 38))
            wc.hCursor = LoadCursorW(nil, UnsafePointer<WCHAR>(bitPattern: 32512))
            RegisterClassExW(&wc)
        }

        // Primary monitor work area (physical px, process is DPI aware).
        var wa = RECT()
        SystemParametersInfoW(UINT(SPI_GETWORKAREA), 0, &wa, 0)
        let sw = Int(wa.right - wa.left)

        // Indicator: small pill at the top centre, click-through, no focus.
        let iw = 760, ih = 46
        let exI = DWORD(WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE)
        indicator = indicatorClass.withUnsafeBufferPointer { cls in
            CreateWindowExW(exI, cls.baseAddress, nil, DWORD(bitPattern: Int32(bitPattern: 0x8000_0000)),
                            Int32(Int(wa.left) + (sw - iw) / 2), wa.top + 12, Int32(iw), Int32(ih), nil, nil, inst, nil)
        }
        SetLayeredWindowAttributes(indicator, 0, 225, DWORD(LWA_ALPHA))
        SetWindowDisplayAffinity(indicator, WDA_EXCLUDEFROMCAPTURE_)

        // Overlay at the bottom centre: input, state line, saved tasks and notes,
        // cancel button (only while a task runs), key help.
        let ow = 900, oh = 420
        let exO = DWORD(WS_EX_TOPMOST | WS_EX_TOOLWINDOW)
        overlay = overlayClass.withUnsafeBufferPointer { cls in
            CreateWindowExW(exO, cls.baseAddress, nil, DWORD(bitPattern: Int32(bitPattern: 0x8000_0000)) | DWORD(WS_BORDER),
                            Int32(Int(wa.left) + (sw - ow) / 2), wa.bottom - Int32(oh) - 120, Int32(ow), Int32(oh), nil, nil, inst, nil)
        }
        SetWindowDisplayAffinity(overlay, WDA_EXCLUDEFROMCAPTURE_)
        edit = withWide("EDIT") { cls in
            CreateWindowExW(0, cls, nil, DWORD(WS_CHILD | WS_VISIBLE | ES_AUTOHSCROLL), 16, 16, Int32(ow - 32), 32, overlay, nil, inst, nil)
        }
        func child(_ cls: String, _ style: Int32, _ x: Int, _ y: Int, _ w: Int, _ h: Int, _ id: Int, _ f: HFONT?) -> HWND? {
            let hw = withWide(cls) { c in
                CreateWindowExW(0, c, nil, DWORD(WS_CHILD | WS_VISIBLE) | DWORD(bitPattern: style), Int32(x), Int32(y), Int32(w), Int32(h),
                                overlay, HMENU(bitPattern: id), inst, nil)
            }
            SendMessageW(hw, UINT(WM_SETFONT), WPARAM(UInt(bitPattern: Int(bitPattern: UnsafeRawPointer(f)))), 1)
            return hw
        }
        stateLabel = child("STATIC", 0, 16, 60, ow - 32 - 200, 24, 2, smallFont)
        cancelButton = child("BUTTON", Int32(BS_PUSHBUTTON), ow - 16 - 190, 54, 190, 32, 4, smallFont)
        SetWindowTextW(cancelButton, wide("Aufgabe abbrechen").withUnsafeBufferPointer { $0.baseAddress })
        list = child("LISTBOX", Int32(LBS_NOTIFY | LBS_NOINTEGRALHEIGHT | WS_VSCROLL), 16, 92, ow - 32, oh - 92 - 40, 3, smallFont)
        hintLabel = child("STATIC", 0, 16, oh - 34, ow - 32, 24, 5, smallFont)
        settingsLabel = child("STATIC", 0, 16, 104, ow - 32, 24, 6, smallFont)
        SetWindowTextW(settingsLabel, wide("Tastenkürzel zum Öffnen (z. B. ctrl+alt+k):").withUnsafeBufferPointer { $0.baseAddress })
        hotkeyEdit = child("EDIT", Int32(ES_AUTOHSCROLL | WS_BORDER), 16, 132, 360, 30, 7, smallFont)
        mouseCheck = child("BUTTON", Int32(BS_AUTOCHECKBOX), 16, 180, ow - 32, 28, 8, smallFont)
        SetWindowTextW(mouseCheck, wide("Maus springt sofort (schnell statt animiert)").withUnsafeBufferPointer { $0.baseAddress })
        saveButton = child("BUTTON", Int32(BS_PUSHBUTTON), 16, 226, 190, 32, 9, smallFont)
        SetWindowTextW(saveButton, wide("Speichern").withUnsafeBufferPointer { $0.baseAddress })
        for h in [settingsLabel, hotkeyEdit, mouseCheck, saveButton] { ShowWindow(h, SW_HIDE) }
        SendMessageW(edit, UINT(WM_SETFONT), WPARAM(UInt(bitPattern: Int(bitPattern: UnsafeRawPointer(font)))), 1)
        withWide("Was soll Zuruf tun?") { cue in
            _ = SendMessageW(edit, UINT(0x1501) /* EM_SETCUEBANNER */, 1, LPARAM(Int(bitPattern: cue)))
        }
    }

    private func setText(_ h: HWND?, _ s: String) { _ = wide(s).withUnsafeBufferPointer { SetWindowTextW(h, $0.baseAddress) } }

    private func text(of h: HWND?) -> String {
        var buf = [WCHAR](repeating: 0, count: 2048)
        let n = GetWindowTextW(h, &buf, Int32(buf.count))
        return String(decoding: buf[0..<Int(n)], as: UTF16.self).trimmingCharacters(in: .whitespaces)
    }

    private func updateHint() {
        let h: String
        if settingsMode { h = "Enter = speichern · Tab = weiter · Leertaste = Häkchen · F2 = zurück · Esc = schließen" }
        else if runningTask?() != nil { h = "Enter = neue Anweisung an diese Aufgabe · Tab = zum Knopf · Esc Esc = sofort abbrechen · F2 = Einstellungen" }
        else if buttonAction == .retry { h = "Enter = erneut versuchen · neuen Text tippen + Enter = andere Aufgabe · Tab = zum Knopf · Esc = schließen" }
        else { h = "Enter = starten · ↓ = Verlauf · Enter im Verlauf = wieder öffnen · F5 = neu laden · F2 = Einstellungen · Esc = schließen" }
        setText(hintLabel, h)
    }

    /// F2: settings page instead of the history list.
    func showSettings(_ on: Bool) {
        settingsMode = on
        for h in [settingsLabel, hotkeyEdit, mouseCheck, saveButton] { ShowWindow(h, on ? SW_SHOW : SW_HIDE) }
        ShowWindow(list, on ? SW_HIDE : SW_SHOW)
        ShowWindow(edit, on ? SW_HIDE : SW_SHOW)
        if on {
            ShowWindow(cancelButton, SW_HIDE)
            let s = currentSettings?() ?? Settings()
            setText(hotkeyEdit, s.hotkey)
            SendMessageW(mouseCheck, UINT(BM_SETCHECK), WPARAM(s.mouse == "fast" ? 1 : 0), 0)
            setText(stateLabel, "Einstellungen")
            SetFocus(hotkeyEdit)
            SendMessageW(hotkeyEdit, UINT(EM_SETSEL), 0, -1)
            say("Einstellungen: offen tastenkürzel=\(s.hotkey) maus=\(s.mouse)")
        } else {
            refreshOverlay()
            SetFocus(edit)
        }
        updateHint()
    }

    fileprivate func saveSettings() {
        let fast = SendMessageW(mouseCheck, UINT(BM_GETCHECK), 0, 0) == 1
        guard let r = onSaveSettings?(text(of: hotkeyEdit), fast) else { return }
        setText(stateLabel, r.message)
        say("Einstellungen: \(r.ok ? "gespeichert" : "abgelehnt") \(r.message)")
        if !r.ok { SetFocus(hotkeyEdit); SendMessageW(hotkeyEdit, UINT(EM_SETSEL), 0, -1) }
    }

    /// Tab order of the visible controls.
    private func moveFocus(back: Bool) {
        var order: [HWND?]
        if settingsMode { order = [hotkeyEdit, mouseCheck, saveButton] }
        else {
            order = [edit]
            if !history.isEmpty { order.append(list) }
            if IsWindowVisible(cancelButton) { order.append(cancelButton) }
        }
        let cur = GetFocus()
        let i = order.firstIndex(where: { $0 == cur }) ?? 0
        let next = order[(i + (back ? order.count - 1 : 1)) % order.count]
        SetFocus(next)
        if next == list && SendMessageW(list, UINT(LB_GETCURSEL), 0, 0) < 0 { SendMessageW(list, UINT(LB_SETCURSEL), 0, 0) }
    }

    /// Reloads the overlay: running task, saved tasks and notes, or empty/error state.
    /// Prints one "Overlay:" line so tests can check the state without looking at the screen.
    func refreshOverlay() {
        SendMessageW(list, UINT(LB_RESETCONTENT), 0, 0)
        history = []
        let loaded = Result { try loadHistory?() ?? [] }
        if case .success(let h) = loaded { history = h }
        for h in history { addListLine(UI.line(h)) }
        let c = OverlayContent.make(running: runningTask?() ?? nil, failure: modelFailure?() ?? nil, history: loaded)
        buttonAction = c.button
        setText(cancelButton, c.buttonTitle)
        ShowWindow(cancelButton, c.button == .none ? SW_HIDE : SW_SHOW)
        setText(stateLabel, c.state)
        updateHint()
        say("Overlay: \(c.log)")
        if overlayShotPath != nil { PostMessageW(overlay, WM_APP_SHOT, 0, 0) }
    }

    /// Only the overlay window itself (PrintWindow), nothing else of the screen.
    fileprivate func saveOverlayShot() {
        guard let path = overlayShotPath else { return }
        var rc = RECT(); GetWindowRect(overlay, &rc)
        let w = Int(rc.right - rc.left), h = Int(rc.bottom - rc.top)
        let screen = GetDC(nil); defer { ReleaseDC(nil, screen) }
        let dc = CreateCompatibleDC(screen); defer { DeleteDC(dc) }
        let bmp = CreateCompatibleBitmap(screen, Int32(w), Int32(h)); defer { DeleteObject(bmp) }
        let old = SelectObject(dc, bmp)
        // The overlay is hidden from capture; lift that only for this picture.
        SetWindowDisplayAffinity(overlay, 0)
        PrintWindow(overlay, dc, 2 /* PW_RENDERFULLCONTENT */)
        SetWindowDisplayAffinity(overlay, WDA_EXCLUDEFROMCAPTURE_)
        SelectObject(dc, old)
        var bi = BITMAPINFO()
        bi.bmiHeader.biSize = DWORD(MemoryLayout<BITMAPINFOHEADER>.size)
        bi.bmiHeader.biWidth = Int32(w); bi.bmiHeader.biHeight = Int32(h)
        bi.bmiHeader.biPlanes = 1; bi.bmiHeader.biBitCount = 32; bi.bmiHeader.biCompression = DWORD(BI_RGB)
        var px = [UInt8](repeating: 0, count: w * h * 4)
        GetDIBits(dc, bmp, 0, UINT(h), &px, &bi, UINT(DIB_RGB_COLORS))
        var file = [UInt8]()
        func le(_ v: Int, _ n: Int) { for i in 0..<n { file.append(UInt8((v >> (8 * i)) & 0xFF)) } }
        file += [0x42, 0x4D]; le(54 + px.count, 4); le(0, 4); le(54, 4)
        le(40, 4); le(w, 4); le(h, 4); le(1, 2); le(32, 2); le(0, 4); le(px.count, 4); le(2835, 4); le(2835, 4); le(0, 4); le(0, 4)
        file += px
        try? Data(file).write(to: URL(fileURLWithPath: path))
        say("Overlay-Bild: \(path)")
    }

    private func addListLine(_ s: String) {
        _ = wide(s).withUnsafeBufferPointer { SendMessageW(list, UINT(LB_ADDSTRING), 0, LPARAM(Int(bitPattern: $0.baseAddress))) }
    }

    static func line(_ h: TaskStore.HistoryEntry) -> String {
        let when = localTime(h.created)
        if h.isNote { return "📝  \(when)   Notiz: \(h.text)" }
        let mark: String
        switch h.status {
        case "finished": mark = "✓"
        case "running": mark = "…"
        case "aborted", "interrupted": mark = "■"
        default: mark = "!"
        }
        let result = h.status == "interrupted" ? "unterbrochen (Zuruf wurde beendet)" : h.result
        return "\(mark)  \(when)   \(h.text)\(result.isEmpty ? "" : "   →  \(result)")"
    }

    /// Stored UTC time (ISO 8601) as local "dd.MM. HH:mm".
    /// Uses the Windows time zone (Foundation reports UTC here).
    static func localTime(_ iso: String) -> String {
        let p = iso.split(whereSeparator: { "-T:Z".contains($0) }).compactMap { Int($0) }
        guard p.count >= 5 else { return iso }
        var utc = SYSTEMTIME(wYear: WORD(p[0]), wMonth: WORD(p[1]), wDayOfWeek: 0, wDay: WORD(p[2]),
                             wHour: WORD(p[3]), wMinute: WORD(p[4]), wSecond: 0, wMilliseconds: 0)
        var loc = SYSTEMTIME()
        guard SystemTimeToTzSpecificLocalTime(nil, &utc, &loc) else { return iso }
        return String(format: "%02d.%02d. %02d:%02d", loc.wDay, loc.wMonth, loc.wHour, loc.wMinute)
    }

    /// "Wieder öffnen": the saved task text goes back into the input field.
    private func reopenSelected() {
        let i = Int(SendMessageW(list, UINT(LB_GETCURSEL), 0, 0))
        guard i >= 0, i < history.count else { return }
        let h = history[i]
        if h.isNote { setText(stateLabel, "Notizen kann man nur lesen. Aufgaben mit Enter wieder öffnen."); return }
        setText(edit, h.text)
        SetFocus(edit)
        SendMessageW(edit, UINT(EM_SETSEL), WPARAM(h.text.utf16.count), LPARAM(h.text.utf16.count))
        say("Overlay: wieder geöffnet '\(h.text)'")
    }

    /// The button under the state line: "Aufgabe abbrechen" or "Erneut versuchen".
    fileprivate func pressButton() {
        switch buttonAction {
        case .cancel: cancelRunning()
        case .retry: retryFailed()
        case .none: break
        }
    }

    /// "Erneut versuchen": the task that failed for lack of a model starts again.
    private func retryFailed() {
        guard runningTask?() == nil, let f = modelFailure?() ?? nil else { return }
        hideOverlay()
        say("Overlay: erneut versuchen '\(f.task)'")
        onRetry?(f.task)
    }

    fileprivate func cancelRunning() {
        guard runningTask?() != nil else { return }
        onCancel?()
        setText(stateLabel, "Wird abgebrochen …")
        say("Overlay: abbrechen")
    }

    func showOverlay() {
        // Set first: from now on typing is not an interruption, the agent waits.
        InterruptMonitor.shared.overlayOpen.set(true)
        SetWindowTextW(edit, wide("").withUnsafeBufferPointer { $0.baseAddress })
        if settingsMode { showSettings(false) } else { refreshOverlay() }
        ShowWindow(overlay, SW_SHOW)
        SetForegroundWindow(overlay)
        SetFocus(edit)
    }

    var overlayVisible: Bool { IsWindowVisible(overlay) }

    func hideOverlay() {
        ShowWindow(overlay, SW_HIDE)
        InterruptMonitor.shared.overlayOpen.set(false)
    }

    /// Thread-safe: set the indicator text (empty = hide).
    func setStatus(_ s: String) {
        statusText.set(s)
        PostMessageW(indicator, WM_APP_STATUS, 0, 0)
    }

    /// Call from the message loop before DispatchMessage. Returns true if handled.
    func preTranslate(_ msg: inout MSG) -> Bool {
        if msg.message == UINT(WM_HOTKEY) && Int32(msg.wParam) == HOTKEY_ID {
            showOverlay()
            return true
        }
        let inSettings = msg.hwnd == hotkeyEdit || msg.hwnd == mouseCheck || msg.hwnd == saveButton
        let inOverlay = inSettings || msg.hwnd == edit || msg.hwnd == list || msg.hwnd == cancelButton || msg.hwnd == overlay
        if inOverlay && msg.message == UINT(WM_KEYDOWN) {
            if msg.wParam == WPARAM(0x74) /* F5 */ && !settingsMode { refreshOverlay(); return true }
            if msg.wParam == WPARAM(0x71) /* F2 */ { showSettings(!settingsMode); return true }
            if msg.wParam == WPARAM(0x09) /* Tab */ { moveFocus(back: GetKeyState(0x10) < 0); return true }
            if msg.wParam == WPARAM(0x1B) { hideOverlay(); return true }
        }
        if inSettings && msg.message == UINT(WM_KEYDOWN) && msg.wParam == WPARAM(0x0D) { saveSettings(); return true }
        if msg.hwnd == cancelButton && msg.message == UINT(WM_KEYDOWN) && msg.wParam == WPARAM(0x0D) {
            pressButton(); return true
        }
        if msg.hwnd == list && msg.message == UINT(WM_KEYDOWN) {
            if msg.wParam == WPARAM(0x0D) { reopenSelected(); return true }
            if msg.wParam == WPARAM(0x26) /* Up */ && SendMessageW(list, UINT(LB_GETCURSEL), 0, 0) <= 0 { SetFocus(edit); return true }
        }
        if msg.hwnd == edit && msg.message == UINT(WM_KEYDOWN) {
            if msg.wParam == WPARAM(0x28) /* Down */ && !history.isEmpty {
                SetFocus(list)
                SendMessageW(list, UINT(LB_SETCURSEL), 0, 0)
                return true
            }
            if msg.wParam == WPARAM(0x0D) {
                var buf = [WCHAR](repeating: 0, count: 2048)
                let n = GetWindowTextW(edit, &buf, Int32(buf.count))
                let text = String(decoding: buf[0..<Int(n)], as: UTF16.self).trimmingCharacters(in: .whitespaces)
                // Empty field after a model error: Enter = "Erneut versuchen".
                if text.isEmpty && buttonAction == .retry { retryFailed(); return true }
                hideOverlay()
                if !text.isEmpty { onSubmit?(text) }
                return true
            }
        }
        return false
    }

    fileprivate func paintIndicator(_ hwnd: HWND?) {
        var ps = PAINTSTRUCT()
        let dc = BeginPaint(hwnd, &ps)
        var rc = RECT()
        GetClientRect(hwnd, &rc)
        let bg = CreateSolidBrush(rgb(20, 20, 24))
        FillRect(dc, &rc, bg)
        DeleteObject(bg)
        // Coloured bar on the left = "running" signal.
        var bar = RECT(left: 0, top: 0, right: 8, bottom: rc.bottom)
        let acc = CreateSolidBrush(rgb(255, 140, 40))
        FillRect(dc, &bar, acc)
        DeleteObject(acc)
        SelectObject(dc, font)
        SetBkMode(dc, TRANSPARENT)
        SetTextColor(dc, rgb(240, 240, 240))
        var tr = RECT(left: 22, top: 0, right: rc.right - 12, bottom: rc.bottom)
        var w = wide(statusText.get())
        DrawTextW(dc, &w, -1, &tr, UINT(DT_SINGLELINE | DT_VCENTER | DT_END_ELLIPSIS))
        EndPaint(hwnd, &ps)
    }
}

func rgb(_ r: Int, _ g: Int, _ b: Int) -> COLORREF { COLORREF(r | (g << 8) | (b << 16)) }

private func uiWndProc(_ hwnd: HWND?, _ msg: UINT, _ wParam: WPARAM, _ lParam: LPARAM) -> LRESULT {
    let ui = UI.shared
    switch msg {
    case WM_APP_STATUS:
        if hwnd == ui.indicator {
            if ui.statusText.get().isEmpty { ShowWindow(hwnd, SW_HIDE) }
            else { ShowWindow(hwnd, SW_SHOWNOACTIVATE); InvalidateRect(hwnd, nil, true) }
        }
        return 0
    case WM_APP_SHOT:
        ui.saveOverlayShot()
        return 0
    case WM_APP_REFRESH:
        if ui.overlayVisible { ui.refreshOverlay() }
        return 0
    case WM_APP_DONE:
        ui.onDone?()
        if ui.overlayVisible { ui.refreshOverlay() }
        if ui.quitWhenDone { PostQuitMessage(0) }
        return 0
    case UINT(WM_PAINT) where hwnd == ui.indicator:
        ui.paintIndicator(hwnd)
        return 0
    case UINT(WM_COMMAND) where hwnd == ui.overlay:
        let id = Int(LOWORD(wParam)), code = Int(WORD((wParam >> 16) & 0xFFFF))
        if id == 4 && code == Int(BN_CLICKED) { ui.pressButton() }
        if id == 9 && code == Int(BN_CLICKED) { ui.saveSettings() }
        if id == 3 && code == Int(LBN_DBLCLK) { PostMessageW(ui.list, UINT(WM_KEYDOWN), 0x0D, 0) }
        return 0
    case UINT(WM_CTLCOLOREDIT), UINT(WM_CTLCOLORSTATIC), UINT(WM_CTLCOLORLISTBOX):
        let dc = HDC(bitPattern: UInt(wParam))
        SetTextColor(dc, rgb(245, 245, 245))
        SetBkColor(dc, rgb(32, 33, 38))
        SetDCBrushColor(dc, rgb(32, 33, 38))
        return LRESULT(Int(bitPattern: UnsafeRawPointer(GetStockObject(DC_BRUSH))))
    case UINT(WM_ACTIVATE) where hwnd == ui.overlay:
        if LOWORD(wParam) == WORD(WA_INACTIVE) { ui.hideOverlay() }
        return 0
    default:
        return DefWindowProcW(hwnd, msg, wParam, lParam)
    }
}

func LOWORD(_ v: WPARAM) -> WORD { WORD(v & 0xFFFF) }

/// Asks the user. Blocks the calling (agent) thread. Interrupt hooks pause.
func askUser(_ question: String) -> Bool {
    InterruptMonitor.shared.paused.set(true)
    defer { InterruptMonitor.shared.paused.set(false) }
    let flags = UINT(MB_YESNO | MB_ICONWARNING | MB_TOPMOST | MB_SETFOREGROUND | MB_DEFBUTTON2)
    let r = withWide("Zuruf – Bestätigung") { title in
        withWide(question + "\n\nAusführen?") { text in MessageBoxW(nil, text, title, flags) }
    }
    return r == IDYES
}
