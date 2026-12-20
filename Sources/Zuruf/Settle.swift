import WinSDK
import Foundation

/// Rechteck in Vorschaubild-Pixeln (x1/y1 ausschließlich).
struct ThumbRect: Equatable { let x0: Int; let y0: Int; let x1: Int; let y1: Int }

/// Sichtbare Änderungen zwischen zwei Vorschaubildern, Kachel für Kachel (16x16 Vorschau-px ≈ 80x80 Bildschirm-px bei 1920).
/// Ein Mittelwert über den ganzen Bildschirm würde ein kleines neues Menü verschlucken, eine Kachel nicht.
enum TileDiff {
    static let tile = 16

    /// Bildschirmbereich (physische px) -> Vorschaubild-Pixel, auf das Vorschaubild beschnitten; nil = außerhalb.
    static func thumbRect(_ r: ScreenRect, screen: ScreenRect, width: Int, height: Int) -> ThumbRect? {
        let sw = max(1, screen.w), sh = max(1, screen.h)
        let x0 = max(0, (r.x - screen.x) * width / sw), y0 = max(0, (r.y - screen.y) * height / sh)
        let x1 = min(width, ((r.x + r.w - screen.x) * width + sw - 1) / sw)
        let y1 = min(height, ((r.y + r.h - screen.y) * height + sh - 1) / sh)
        return x1 > x0 && y1 > y0 ? ThumbRect(x0: x0, y0: y0, x1: x1, y1: y1) : nil
    }

    /// Kacheln (Index = Zeile * Spalten + Spalte), deren mittlere Grauwert-Abweichung in `region` über
    /// `threshold` liegt. Kacheln, die ein `skip`-Rechteck (Mauszeiger) berühren, zählen nicht.
    /// Unterschiedliche Bildgrößen = unklar = geändert.
    static func changed(_ a: Thumb, _ b: Thumb, region: ThumbRect? = nil, skip: [ThumbRect] = [],
                        threshold: Double) -> (tiles: Set<Int>, maxDiff: Double) {
        guard a.width == b.width, a.height == b.height, a.pixels.count == b.pixels.count,
              a.pixels.count >= a.width * a.height else { return ([-1], 255) }
        let r = region ?? ThumbRect(x0: 0, y0: 0, x1: a.width, y1: a.height)
        let cols = (a.width + tile - 1) / tile
        var out = Set<Int>()
        var maxDiff = 0.0
        var ty = (r.y0 / tile) * tile
        while ty < r.y1 {
            var tx = (r.x0 / tile) * tile
            while tx < r.x1 {
                let x0 = max(tx, r.x0), x1 = min(tx + tile, r.x1), y0 = max(ty, r.y0), y1 = min(ty + tile, r.y1)
                let hidden = skip.contains { $0.x0 < tx + tile && $0.x1 > tx && $0.y0 < ty + tile && $0.y1 > ty }
                if !hidden && x1 > x0 && y1 > y0 {
                    var sum = 0
                    for y in y0..<y1 {
                        let row = y * a.width
                        for x in x0..<x1 { sum += abs(Int(a.pixels[row + x]) - Int(b.pixels[row + x])) }
                    }
                    let d = Double(sum) / Double((x1 - x0) * (y1 - y0))
                    maxDiff = max(maxDiff, d)
                    if d > threshold { out.insert((ty / tile) * cols + tx / tile) }
                }
                tx += tile
            }
            ty += tile
        }
        return (out, maxDiff)
    }

    /// Fläche des Mauszeigers um seinen Hotspot (die Aufnahme zeigt den Zeiger mit).
    static func pointerBox(_ p: (Int, Int)) -> ScreenRect {
        let c = max(32, Int(GetSystemMetrics(SM_CXCURSOR)))
        return ScreenRect(x: p.0 - 16, y: p.1 - 16, w: 2 * c, h: 2 * c)
    }

    static func cursorPos() -> (Int, Int) { var p = POINT(); GetCursorPos(&p); return (Int(p.x), Int(p.y)) }
}

/// „settle MS“: warten, bis sich der Bildschirm sichtbar ändert oder das Vordergrundfenster, sein Rechteck
/// oder sein Fokus wechselt – frühestens nach 120 ms, spätestens nach MS. Billig: ein neues Vorschaubild
/// nur, wenn die Aufnahme ein neues Bild hat, kachelweise verglichen mit dem vom Start.
enum Settle {
    static let minMs = 120.0
    static let maxMs = 3000

    struct Result { let reason: String; let ms: Double; let diff: Double }

    /// reason: change (Bildschirm), focus (Vordergrundfenster/Rechteck/Fokus), timeout, stopped (Esc Esc,
    /// neue Anweisung: stop() wahr). focus() = Kennung des Vordergrundzustands, pointer() = Mausposition.
    static func run(maxMs: Int, source: ScreenSource, threshold: Double, focus: () -> String,
                    pointer: () -> (Int, Int), stop: () -> Bool, pollMs: DWORD = 10,
                    reference: Thumb? = nil, region: ThumbRect? = nil) -> Result {
        let t0 = Clock.now()
        // Beim Beobachten zählt schon die Änderung WÄHREND der letzten Modellanfrage.
        let earliest = reference == nil ? min(minMs, Double(maxMs)) : 0
        let focus0 = focus()
        let pointer0 = pointer()
        let ref = reference ?? (try? source.thumb())
        var lastId = ref?.frameId
        var maxDiff = 0.0
        while true {
            if stop() { return Result(reason: "stopped", ms: Clock.since(t0), diff: maxDiff) }
            let elapsed = Clock.since(t0)
            if elapsed >= earliest {
                if focus() != focus0 { return Result(reason: "focus", ms: Clock.since(t0), diff: maxDiff) }
                if let ref, source.frameId != lastId, let now = try? source.thumb() {
                    lastId = now.frameId
                    let skip = [pointer0, pointer()].compactMap {
                        TileDiff.thumbRect(TileDiff.pointerBox($0), screen: source.rect, width: ref.width, height: ref.height)
                    }
                    let c = TileDiff.changed(ref, now, region: region, skip: skip, threshold: threshold)
                    maxDiff = max(maxDiff, c.maxDiff)
                    if !c.tiles.isEmpty { return Result(reason: "change", ms: Clock.since(t0), diff: c.maxDiff) }
                }
            }
            if elapsed >= Double(maxMs) { return Result(reason: "timeout", ms: Clock.since(t0), diff: maxDiff) }
            Sleep(pollMs)
        }
    }
}

/// Zaun vor der ersten Eingabe einer Runde (jede Runde): Haben sich Bildschirm oder Vordergrund seit dem
/// Bild geändert, das das Modell sah? Das Modell kann sekundenlang gedacht haben, oder der Live-Client hat
/// die Befehle zurückgehalten (Vorlauf). Dann wird die Runde verworfen, das Modell bekommt ein neues Bild.
enum ScreenFence {
    /// So lange werden Kacheln beobachtet, die sich noch bewegen (Video, Animation, Ladekreis), bevor sie als Animation gelten.
    static let settleBudgetMs = 300.0
    static let sampleMs: DWORD = 60

    /// Vordergrundfenster verschoben oder Größe geändert (alle Eingaben); bei Tasten auch: anderes Eingabefeld
    /// oder anderer Titel. nil = unverändert.
    static func contextChange(keyboard: Bool, rectAtFrame: ScreenRect?, rectNow: ScreenRect?,
                              focusAtFrame: String, focusNow: String) -> String? {
        let same = { (a: ScreenRect?, b: ScreenRect?) -> Bool in
            guard let a, let b else { return a == nil && b == nil }
            return a.x == b.x && a.y == b.y && a.w == b.w && a.h == b.h
        }
        if !same(rectAtFrame, rectNow) { return "Vordergrundfenster wurde seit der Aufnahme verschoben oder in der Größe geändert" }
        if keyboard && focusAtFrame != focusNow { return "Eingabefeld oder Titel des Vordergrundfensters hat sich seit der Aufnahme geändert" }
        return nil
    }

    struct Verdict { let stale: Bool; let persistent: Int; let moving: Int; let maxDiff: Double }

    /// samples: jetzt aufgenommene Vorschaubilder, ältestes zuerst. Geändert = weicht im letzten vom Bild ab;
    /// bewegt = weicht zwischen den letzten beiden noch ab (Animation). Veraltet, sobald eine geänderte
    /// Kachel stillsteht.
    static func verdict(reference: Thumb, samples: [Thumb], region: ThumbRect?, skip: [ThumbRect],
                        threshold: Double) -> Verdict {
        guard let last = samples.last else { return Verdict(stale: true, persistent: -1, moving: 0, maxDiff: -1) }
        let changed = TileDiff.changed(reference, last, region: region, skip: skip, threshold: threshold)
        var moving = Set<Int>()
        if samples.count >= 2 {
            moving = TileDiff.changed(samples[samples.count - 2], last, region: region, skip: skip, threshold: threshold).tiles
        }
        let persistent = changed.tiles.subtracting(moving)
        return Verdict(stale: !persistent.isEmpty, persistent: persistent.count,
                       moving: changed.tiles.intersection(moving).count, maxDiff: changed.maxDiff)
    }
}
