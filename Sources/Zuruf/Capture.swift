import CZurufNative
import Foundation

struct CapturedFrame {
    let jpeg: [UInt8]
    let frameId: UInt64
    let frameQpc: Int64
    let width: Int        // image size sent to the model
    let height: Int
    let copyMs: Double
    let scaleMs: Double
    let encodeMs: Double
    let totalMs: Double   // whole call incl. overhead
}

struct Thumb {
    let pixels: [UInt8]   // 8-bit gray
    let width: Int
    let height: Int
    let frameId: UInt64
}

/// Monitor area in physical pixels of the virtual desktop.
struct ScreenRect { let x: Int; let y: Int; let w: Int; let h: Int }

enum CaptureError: Error, CustomStringConvertible {
    case native(String, Int32)
    var description: String {
        switch self { case let .native(m, c): return "Bildschirmaufnahme: \(m) (Code \(c))" }
    }
}

/// Where the model's pictures come from: the real screen or generated test pictures.
protocol ScreenSource: AnyObject {
    /// Monitor area in physical pixels of the virtual desktop.
    var rect: ScreenRect { get }
    var frameId: UInt64 { get }
    func jpeg(maxWidth: Int, quality: Int) throws -> CapturedFrame
    func jpegRegion(x: Int, y: Int, w: Int, h: Int, maxWidth: Int, quality: Int) throws -> CapturedFrame
    func thumb() throws -> Thumb
    /// Picture for the model and the thumbnail for the freshness check, from ONE frame
    /// (same frame id). The check later compares against exactly what the model saw.
    func snapshot(maxWidth: Int, quality: Int) throws -> (frame: CapturedFrame, thumb: Thumb)
}

/// Freshness check before the first action of a turn (Skydive: "stale input context",
/// DisplayFrameFence). Zuruf has no video timestamps; it compares the thumbnail of the
/// picture the model saw with a new one around the target point. Unclear = stale.
enum Freshness {
    enum Verdict: Equatable {
        case fresh(String), stale(String)
        var isFresh: Bool { if case .fresh = self { return true }; return false }
    }

    static func check(pictureFrameId: UInt64, reference: Thumb, now: Thumb?, screen: ScreenRect,
                      point: (Int, Int), threshold: Double) -> (verdict: Verdict, diff: Double) {
        guard reference.frameId == pictureFrameId else {
            return (.stale("Vorschaubild \(reference.frameId) gehört nicht zum Bild \(pictureFrameId)"), -1)
        }
        guard let now else { return (.stale("aktuelles Bild nicht lesbar"), -1) }
        if now.frameId < reference.frameId { return (.stale("Bildquelle neu gestartet (Bild \(now.frameId) < \(reference.frameId))"), -1) }
        if now.frameId == reference.frameId { return (.fresh("kein neues Bild seit der Aufnahme"), 0) }
        let d = thumbDiff(reference, now, screen: screen, at: point)
        if d > threshold { return (.stale("Bild an der Zielstelle hat sich geändert (Abweichung \(fmt(d)))"), d) }
        return (.fresh("Zielstelle unverändert (Abweichung \(fmt(d)))"), d)
    }
}

extension ScreenSource {
    /// Image coordinates (model space) -> screen coordinates (physical px).
    func toScreen(_ ix: Int, _ iy: Int, imageW: Int, imageH: Int) -> (Int, Int) {
        let sx = rect.x + Int((Double(ix) + 0.5) * Double(rect.w) / Double(imageW))
        let sy = rect.y + Int((Double(iy) + 0.5) * Double(rect.h) / Double(imageH))
        return (min(max(sx, rect.x), rect.x + rect.w - 1), min(max(sy, rect.y), rect.y + rect.h - 1))
    }

    /// Screen coordinates -> image coordinates.
    func toImage(_ sx: Int, _ sy: Int, imageW: Int, imageH: Int) -> (Int, Int) {
        (Int(Double(sx - rect.x) * Double(imageW) / Double(rect.w)),
         Int(Double(sy - rect.y) * Double(imageH) / Double(rect.h)))
    }
}

/// Wrapper around the native WGC capture. Only one capture runs at a time.
final class ScreenCapture: ScreenSource {
    let rect: ScreenRect
    static let thumbWidth = 384
    /// The native layer has one capture. A replaced (older) object must not stop the new one.
    private static let generation = Locked(0)
    private let myGeneration: Int

    init(monitor: Int) throws {
        myGeneration = ScreenCapture.generation.update { g -> Int in g += 1; return g }
        let r = ff_capture_start(Int32(monitor))
        if r != 0 { throw CaptureError.native(String(cString: ff_last_error()), r) }
        var x: Int32 = 0, y: Int32 = 0, w: Int32 = 0, h: Int32 = 0
        _ = ff_capture_monitor_rect(&x, &y, &w, &h)
        rect = ScreenRect(x: Int(x), y: Int(y), w: Int(w), h: Int(h))
        let f = ff_capture_wait_first(2000)
        if f != 0 { throw CaptureError.native(String(cString: ff_last_error()), f) }
    }

    deinit { if ScreenCapture.generation.get() == myGeneration { ff_capture_stop() } }

    var frameId: UInt64 { ff_capture_frame_id() }

    func jpeg(maxWidth: Int, quality: Int) throws -> CapturedFrame {
        let t0 = Clock.now()
        var ptr: UnsafeMutablePointer<UInt8>? = nil
        var len: Int32 = 0
        var info = ff_frame_info()
        let r = ff_capture_jpeg(Int32(maxWidth), Int32(quality), &ptr, &len, &info)
        if r != 0 { throw CaptureError.native(String(cString: ff_last_error()), r) }
        defer { ff_free(ptr) }
        let bytes = Array(UnsafeBufferPointer(start: ptr, count: Int(len)))
        return CapturedFrame(jpeg: bytes, frameId: info.frame_id, frameQpc: info.frame_qpc,
                             width: Int(info.out_width), height: Int(info.out_height),
                             copyMs: info.copy_ms, scaleMs: info.scale_ms, encodeMs: info.encode_ms,
                             totalMs: Clock.since(t0))
    }

    /// JPEG of a screen region (physical px of the monitor, relative to its origin).
    func jpegRegion(x: Int, y: Int, w: Int, h: Int, maxWidth: Int, quality: Int) throws -> CapturedFrame {
        let t0 = Clock.now()
        var ptr: UnsafeMutablePointer<UInt8>? = nil
        var len: Int32 = 0
        var info = ff_frame_info()
        let r = ff_capture_jpeg_region(Int32(x), Int32(y), Int32(w), Int32(h), Int32(maxWidth), Int32(quality), &ptr, &len, &info)
        if r != 0 { throw CaptureError.native(String(cString: ff_last_error()), r) }
        defer { ff_free(ptr) }
        return CapturedFrame(jpeg: Array(UnsafeBufferPointer(start: ptr, count: Int(len))), frameId: info.frame_id,
                             frameQpc: info.frame_qpc, width: Int(info.out_width), height: Int(info.out_height),
                             copyMs: info.copy_ms, scaleMs: info.scale_ms, encodeMs: info.encode_ms, totalMs: Clock.since(t0))
    }

    func thumb() throws -> Thumb { try thumb(current: false) }

    func snapshot(maxWidth: Int, quality: Int) throws -> (frame: CapturedFrame, thumb: Thumb) {
        let f = try jpeg(maxWidth: maxWidth, quality: quality)
        let t = try thumb(current: true)   // same CPU copy, no new frame
        guard t.frameId == f.frameId else { throw CaptureError.native("Vorschaubild \(t.frameId) passt nicht zu Bild \(f.frameId)", -7) }
        return (f, t)
    }

    private func thumb(current: Bool) throws -> Thumb {
        let w = ScreenCapture.thumbWidth
        var buf = [UInt8](repeating: 0, count: w * w)
        var h: Int32 = 0
        var id: UInt64 = 0
        let r = buf.withUnsafeMutableBufferPointer {
            current ? ff_capture_thumb_current(Int32(w), $0.baseAddress, Int32($0.count), &h, &id)
                    : ff_capture_thumb(Int32(w), $0.baseAddress, Int32($0.count), &h, &id)
        }
        if r != 0 { throw CaptureError.native(String(cString: ff_last_error()), r) }
        return Thumb(pixels: Array(buf[0..<(w * Int(h))]), width: w, height: Int(h), frameId: id)
    }

}

/// Mean absolute difference of two thumbnails in a square around a screen point
/// (radius in thumbnail pixels). Without a point: whole image.
func thumbDiff(_ a: Thumb, _ b: Thumb, screen: ScreenRect, at point: (Int, Int)?, radius: Int = 6) -> Double {
    guard a.width == b.width, a.height == b.height else { return 255 }
    var x0 = 0, y0 = 0, x1 = a.width - 1, y1 = a.height - 1
    if let p = point {
        let tx = (p.0 - screen.x) * a.width / max(1, screen.w)
        let ty = (p.1 - screen.y) * a.height / max(1, screen.h)
        x0 = max(0, tx - radius); x1 = min(a.width - 1, tx + radius)
        y0 = max(0, ty - radius); y1 = min(a.height - 1, ty + radius)
    }
    var sum = 0, n = 0
    for y in y0...y1 {
        let row = y * a.width
        for x in x0...x1 {
            sum += abs(Int(a.pixels[row + x]) - Int(b.pixels[row + x]))
            n += 1
        }
    }
    return n == 0 ? 0 : Double(sum) / Double(n)
}
