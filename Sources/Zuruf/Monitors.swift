import CZurufNative
import Foundation

/// All monitors: list them, open one for full pictures, small previews of the others
/// (model: Skydive sends further monitors as preview pictures, Kap. 7.3 Nr. 7).
protocol ScreenSet: AnyObject {
    /// Monitor areas, index 0 = primary (same order as the capture).
    var monitors: [ScreenRect] { get }
    /// Opens the full picture source of one monitor. Replaces the source opened before.
    func open(_ index: Int) throws -> ScreenSource
    func preview(_ index: Int, maxWidth: Int) throws -> ExtraImage
}

/// Scales a BGRA picture (width <= maxWidth) and encodes it as JPEG. No screen access.
func encodeJPEG(bgra: [UInt8], width: Int, height: Int, maxWidth: Int, quality: Int) throws -> (jpeg: [UInt8], width: Int, height: Int) {
    guard width > 0, height > 0, bgra.count == width * height * 4 else { throw CaptureError.native("Bildgröße passt nicht", -1) }
    var ptr: UnsafeMutablePointer<UInt8>? = nil
    var len: Int32 = 0, ow: Int32 = 0, oh: Int32 = 0
    let r = bgra.withUnsafeBufferPointer {
        ff_encode_bgra_jpeg($0.baseAddress, Int32(width), Int32(height), Int32(maxWidth), Int32(quality), &ptr, &len, &ow, &oh)
    }
    if r != 0 { throw CaptureError.native(String(cString: ff_last_error()), r) }
    defer { ff_free(ptr) }
    return (Array(UnsafeBufferPointer(start: ptr, count: Int(len))), Int(ow), Int(oh))
}

func previewLabel(_ index: Int, _ r: ScreenRect) -> String {
    "Monitor \(index + 1) (Vorschau) \(r.w)x\(r.h) bei \(r.x),\(r.y)"
}

/// The real monitors of this PC.
final class WindowsScreens: ScreenSet {
    var monitors: [ScreenRect] {
        (0..<Int(ff_monitor_count())).compactMap { i in
            var x: Int32 = 0, y: Int32 = 0, w: Int32 = 0, h: Int32 = 0
            return ff_monitor_rect_at(Int32(i), &x, &y, &w, &h) == 0 ? ScreenRect(x: Int(x), y: Int(y), w: Int(w), h: Int(h)) : nil
        }
    }

    func open(_ index: Int) throws -> ScreenSource { try ScreenCapture(monitor: index) }

    func preview(_ index: Int, maxWidth: Int) throws -> ExtraImage {
        let rects = monitors
        guard rects.indices.contains(index) else { throw CaptureError.native("Monitor \(index + 1) fehlt", -4) }
        var ptr: UnsafeMutablePointer<UInt8>? = nil
        var len: Int32 = 0, ow: Int32 = 0, oh: Int32 = 0
        let r = ff_preview_monitor_jpeg(Int32(index), Int32(maxWidth), 60, &ptr, &len, &ow, &oh)
        if r != 0 { throw CaptureError.native(String(cString: ff_last_error()), r) }
        defer { ff_free(ptr) }
        return ExtraImage(label: previewLabel(index, rects[index]), jpeg: Array(UnsafeBufferPointer(start: ptr, count: Int(len))),
                          width: Int(ow), height: Int(oh))
    }
}

/// Generated test pictures for several monitors (--fake-screens 1920x1080,1280x1024).
/// Nothing is read from the screen. Monitors stand side by side from x = 0.
final class FakeScreens: ScreenSet {
    let monitors: [ScreenRect]
    /// How often open() ran (test: monitor switch).
    private(set) var opens = 0
    /// Test: from this time after open() on, a white block appears (monitor coordinates).
    let change: FakeScreen.Change?

    /// change: "MS:X,Y,W,H", e.g. "250:900,500,200,100" (--fake-change).
    init(spec: String, change changeSpec: String? = nil) throws {
        if let c = changeSpec {
            let p = c.split(separator: ":", omittingEmptySubsequences: false)
            let r = p.count == 2 ? p[1].split(separator: ",", omittingEmptySubsequences: false).compactMap { Int($0) } : []
            guard p.count == 2, let ms = Int(p[0]), ms >= 0, r.count == 4, r[2] > 0, r[3] > 0 else {
                throw InputError(description: "--fake-change: \"\(c)\" ist nicht MS:X,Y,W,H")
            }
            change = FakeScreen.Change(afterMs: ms, rect: ScreenRect(x: r[0], y: r[1], w: r[2], h: r[3]))
        } else { change = nil }
        var x = 0
        var list: [ScreenRect] = []
        for part in spec.split(separator: ",", omittingEmptySubsequences: false) {
            let wh = part.lowercased().split(separator: "x").compactMap { Int($0) }
            guard wh.count == 2, (64...8192).contains(wh[0]), (64...8192).contains(wh[1]) else {
                throw InputError(description: "--fake-screens: \"\(part)\" ist keine Größe wie 1920x1080")
            }
            list.append(ScreenRect(x: x, y: 0, w: wh[0], h: wh[1]))
            x += wh[0]
        }
        guard (1...8).contains(list.count) else { throw InputError(description: "--fake-screens: 1 bis 8 Monitore") }
        monitors = list
    }

    func open(_ index: Int) throws -> ScreenSource {
        guard monitors.indices.contains(index) else { throw CaptureError.native("bad monitor index", -4) }
        opens += 1
        return FakeScreen(index: index, rect: monitors[index], change: change)
    }

    func preview(_ index: Int, maxWidth: Int) throws -> ExtraImage {
        guard monitors.indices.contains(index) else { throw CaptureError.native("bad monitor index", -4) }
        let r = monitors[index]
        let p = try encodeJPEG(bgra: FakeScreen.pixels(index: index, w: r.w, h: r.h), width: r.w, height: r.h, maxWidth: maxWidth, quality: 60)
        return ExtraImage(label: previewLabel(index, r), jpeg: p.jpeg, width: p.width, height: p.height)
    }
}

/// One generated monitor picture: blue rises to the right, green downwards,
/// red marks the monitor (index 0 = 40, 1 = 140, 2 = 240, ...).
final class FakeScreen: ScreenSource {
    /// A white block that appears afterMs after the screen was opened.
    struct Change { let afterMs: Int; let rect: ScreenRect }
    static let frameMs = 33.0

    let index: Int
    let rect: ScreenRect
    let change: Change?
    private let t0 = Clock.now()

    init(index: Int, rect: ScreenRect, change: Change? = nil) { self.index = index; self.rect = rect; self.change = change }

    /// A "new frame" every 33 ms, like a 30 Hz screen.
    var frameId: UInt64 { UInt64(Clock.since(t0) / FakeScreen.frameMs) + 1 }

    /// The content is a function of the frame id only: the same id always gives the same picture.
    func block(at id: UInt64) -> ScreenRect? {
        guard let c = change, Double(id - 1) * FakeScreen.frameMs >= Double(c.afterMs) else { return nil }
        return c.rect
    }

    static func red(_ index: Int) -> UInt8 { UInt8((40 + 100 * index) % 256) }

    static func pixel(index: Int, x: Int, y: Int, w: Int, h: Int, block: ScreenRect? = nil) -> (b: UInt8, g: UInt8, r: UInt8) {
        if let b = block, x >= b.x, x < b.x + b.w, y >= b.y, y < b.y + b.h { return (255, 255, 255) }
        return (UInt8(x * 255 / max(1, w - 1)), UInt8(y * 255 / max(1, h - 1)), red(index))
    }

    static func pixels(index: Int, w: Int, h: Int, x0: Int = 0, y0: Int = 0, fullW: Int? = nil, fullH: Int? = nil,
                       block: ScreenRect? = nil) -> [UInt8] {
        let fw = fullW ?? w, fh = fullH ?? h
        var out = [UInt8](repeating: 255, count: w * h * 4)
        for y in 0..<h {
            for x in 0..<w {
                let p = pixel(index: index, x: x0 + x, y: y0 + y, w: fw, h: fh, block: block)
                let o = (y * w + x) * 4
                out[o] = p.b; out[o + 1] = p.g; out[o + 2] = p.r
            }
        }
        return out
    }

    /// Time of a frame (QPC), the same for the picture and its thumbnail.
    func qpc(of id: UInt64) -> Int64 { t0 + Int64(Double(id - 1) * FakeScreen.frameMs * Double(Clock.freq) / 1000) }

    func jpeg(maxWidth: Int, quality: Int) throws -> CapturedFrame { try jpeg(id: frameId, maxWidth: maxWidth, quality: quality) }

    func jpeg(id: UInt64, maxWidth: Int, quality: Int) throws -> CapturedFrame {
        let t = Clock.now()
        let e = try encodeJPEG(bgra: FakeScreen.pixels(index: index, w: rect.w, h: rect.h, block: block(at: id)), width: rect.w, height: rect.h,
                               maxWidth: maxWidth, quality: quality)
        return CapturedFrame(jpeg: e.jpeg, frameId: id, frameQpc: qpc(of: id), width: e.width, height: e.height,
                             copyMs: 0, scaleMs: 0, encodeMs: Clock.since(t), totalMs: Clock.since(t))
    }

    func snapshot(maxWidth: Int, quality: Int) throws -> (frame: CapturedFrame, thumb: Thumb) {
        let id = frameId   // one id for both
        return (try jpeg(id: id, maxWidth: maxWidth, quality: quality), thumb(id: id))
    }

    func jpegRegion(x: Int, y: Int, w: Int, h: Int, maxWidth: Int, quality: Int) throws -> CapturedFrame {
        let t = Clock.now()
        let x0 = min(max(0, x), rect.w - 1), y0 = min(max(0, y), rect.h - 1)
        let cw = max(1, min(w, rect.w - x0)), ch = max(1, min(h, rect.h - y0))
        let id = frameId
        let e = try encodeJPEG(bgra: FakeScreen.pixels(index: index, w: cw, h: ch, x0: x0, y0: y0, fullW: rect.w, fullH: rect.h, block: block(at: id)),
                               width: cw, height: ch, maxWidth: maxWidth, quality: quality)
        return CapturedFrame(jpeg: e.jpeg, frameId: id, frameQpc: qpc(of: id), width: e.width, height: e.height,
                             copyMs: 0, scaleMs: 0, encodeMs: Clock.since(t), totalMs: Clock.since(t))
    }

    func thumb() throws -> Thumb { thumb(id: frameId) }

    func thumb(id: UInt64) -> Thumb {
        let w = ScreenCapture.thumbWidth, h = max(1, rect.h * w / rect.w)
        let b = block(at: id)
        var px = [UInt8](repeating: 0, count: w * h)
        for y in 0..<h {
            for x in 0..<w {
                let p = FakeScreen.pixel(index: index, x: x * rect.w / w, y: y * rect.h / h, w: rect.w, h: rect.h, block: b)
                px[y * w + x] = UInt8((Int(p.r) * 77 + Int(p.g) * 150 + Int(p.b) * 29) >> 8)
            }
        }
        return Thumb(pixels: px, width: w, height: h, frameId: id)
    }
}

/// Reads width and height from a JPEG (SOF marker). For tests and checks; nil = no JPEG.
func jpegSize(_ d: [UInt8]) -> (width: Int, height: Int)? {
    guard d.count > 4, d[0] == 0xFF, d[1] == 0xD8, d[d.count - 2] == 0xFF, d[d.count - 1] == 0xD9 else { return nil }
    var i = 2
    while i + 9 < d.count {
        guard d[i] == 0xFF else { return nil }
        let m = d[i + 1]
        let len = Int(d[i + 2]) << 8 | Int(d[i + 3])
        if (0xC0...0xC3).contains(m) { return (Int(d[i + 7]) << 8 | Int(d[i + 8]), Int(d[i + 5]) << 8 | Int(d[i + 6])) }
        i += 2 + len
    }
    return nil
}
