import WinSDK
import Foundation

/// Test window for automatic tests: a text field and a button.
/// Writes what arrives (text, button click) with QPC time stamps to a log file.
/// So tests do not need to type into real apps of the user.
enum TestTarget {
    static var logHandle: FileHandle? = nil
    static var edit: HWND? = nil
    static var button: HWND? = nil
    static var window: HWND? = nil
    static var moveAfterMs = 0
    static var stealAfterMs = 0
    static var thief: HWND? = nil

    static func write(_ s: String) {
        logHandle?.write((s + "\n").data(using: .utf8)!)
    }

    static func screenRect(_ h: HWND?) -> RECT {
        var r = RECT()
        GetWindowRect(h, &r)
        return r
    }

    static func run(_ args: Args) -> Int32 {
        guard let path = args.opts["log"] else { say("--log fehlt"); return 1 }
        FileManager.default.createFile(atPath: path, contents: nil)
        logHandle = FileHandle(forWritingAtPath: path)
        moveAfterMs = args.int("move-after", 0)
        stealAfterMs = args.int("steal-focus-after", 0)
        let inst = GetModuleHandleW(nil)
        let cls = wide("ZurufTestTarget")
        cls.withUnsafeBufferPointer { c in
            var wc = WNDCLASSEXW()
            wc.cbSize = UINT(MemoryLayout<WNDCLASSEXW>.size)
            wc.lpfnWndProc = targetProc
            wc.hInstance = inst
            wc.lpszClassName = c.baseAddress
            wc.hbrBackground = GetSysColorBrush(COLOR_WINDOW)
            wc.hCursor = LoadCursorW(nil, UnsafePointer<WCHAR>(bitPattern: 32512))
            RegisterClassExW(&wc)
        }
        let x = Int32(args.int("x", 200)), y = Int32(args.int("y", 300))
        window = cls.withUnsafeBufferPointer { c in
            withWide("Zuruf Testfenster") { t in
                CreateWindowExW(DWORD(WS_EX_TOPMOST), c.baseAddress, t, DWORD(WS_OVERLAPPEDWINDOW) | DWORD(WS_VISIBLE),
                                x, y, 900, 520, nil, nil, inst, nil)
            }
        }
        edit = withWide("EDIT") { c in
            CreateWindowExW(DWORD(WS_EX_CLIENTEDGE), c, nil, DWORD(WS_CHILD | WS_VISIBLE | ES_MULTILINE | ES_AUTOVSCROLL | WS_VSCROLL),
                            20, 20, 840, 330, window, HMENU(bitPattern: 101), inst, nil)
        }
        button = withWide("BUTTON") { c in
            withWide("OK – Test") { t in
                CreateWindowExW(0, c, t, DWORD(WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON),
                                20, 370, 220, 70, window, HMENU(bitPattern: 102), inst, nil)
            }
        }
        let font = CreateFontW(-26, 0, 0, 0, 400, 0, 0, 0, DWORD(DEFAULT_CHARSET), 0, 0, DWORD(CLEARTYPE_QUALITY), 0,
                               wide("Segoe UI").withUnsafeBufferPointer { $0.baseAddress })
        let fw = WPARAM(UInt(bitPattern: Int(bitPattern: UnsafeRawPointer(font))))
        SendMessageW(edit, UINT(WM_SETFONT), fw, 1)
        SendMessageW(button, UINT(WM_SETFONT), fw, 1)
        ShowWindow(window, SW_SHOWNORMAL)  // first call may take the hidden state from Start-Process
        ShowWindow(window, SW_SHOWNORMAL)
        SetForegroundWindow(window)
        UpdateWindow(window)
        if moveAfterMs > 0 { SetTimer(window, 1, UINT(moveAfterMs), nil) }
        if stealAfterMs > 0 { SetTimer(window, 2, UINT(stealAfterMs), nil) }
        let er = screenRect(edit), br = screenRect(button)
        write("READY qpc=\(Clock.now()) edit=\((er.left + er.right) / 2),\((er.top + er.bottom) / 2) button=\((br.left + br.right) / 2),\((br.top + br.bottom) / 2)")
        var msg = MSG()
        while GetMessageW(&msg, nil, 0, 0) {
            TranslateMessage(&msg)
            DispatchMessageW(&msg)
        }
        return 0
    }
}

private func targetProc(_ hwnd: HWND?, _ msg: UINT, _ wParam: WPARAM, _ lParam: LPARAM) -> LRESULT {
    switch msg {
    case UINT(WM_COMMAND):
        let id = Int(wParam & 0xFFFF), code = Int((wParam >> 16) & 0xFFFF)
        if id == 101 && code == Int(EN_CHANGE) {
            var buf = [WCHAR](repeating: 0, count: 8192)
            let n = GetWindowTextW(TestTarget.edit, &buf, Int32(buf.count))
            let text = String(decoding: buf[0..<Int(n)], as: UTF16.self)
                .replacingOccurrences(of: "\r\n", with: "\\n")
            TestTarget.write("TEXT qpc=\(Clock.now()) \(text)")
        } else if id == 102 && code == Int(BN_CLICKED) {
            TestTarget.write("BUTTON qpc=\(Clock.now())")
        }
        return 0
    case UINT(WM_TIMER) where wParam == 2:
        KillTimer(hwnd, 2)
        // Second window takes the focus (like a pop-up of another program).
        TestTarget.thief = withWide("ZurufTestTarget") { c in
            withWide("Zuruf Störfenster") { t in
                CreateWindowExW(DWORD(WS_EX_TOPMOST), c, t, DWORD(WS_OVERLAPPEDWINDOW) | DWORD(WS_VISIBLE),
                                1300, 300, 400, 300, nil, nil, GetModuleHandleW(nil), nil)
            }
        }
        ShowWindow(TestTarget.thief, SW_SHOWNORMAL)
        SetForegroundWindow(TestTarget.thief)
        TestTarget.write("STOLE qpc=\(Clock.now()) fg=\(windowTitle(GetForegroundWindow()))")
        return 0
    case UINT(WM_TIMER):
        KillTimer(hwnd, 1)
        var r = RECT()
        GetWindowRect(hwnd, &r)
        SetWindowPos(hwnd, nil, r.left + 500, r.top + 150, 0, 0, UINT(SWP_NOSIZE | SWP_NOZORDER))
        let br = TestTarget.screenRect(TestTarget.button)
        TestTarget.write("MOVED qpc=\(Clock.now()) button=\((br.left + br.right) / 2),\((br.top + br.bottom) / 2)")
        return 0
    case UINT(WM_DESTROY):
        if hwnd == TestTarget.window { PostQuitMessage(0) }
        return 0
    default:
        return DefWindowProcW(hwnd, msg, wParam, lParam)
    }
}
