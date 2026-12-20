// Overlay eines Bildschirms: Agenten-Cursor mit Bewegungsspur, Klick-Wellen, Markierungen
// (Rahmen, Pfeil, Text, Spotlight), die Turn-Pille oben und darunter die Freigabe-Karte.
// Eingaben gehen durch, Aufnahmen sehen nichts.
// Alles kommt in physischen Pixeln; lx()/ly() rechnen in dieses Fenster um.
import QtQuick
import QtQuick.Shapes
import QtQuick.Effects

Item {
    id: root
    clip: true          // nichts über den Fensterrand: sonst lehnt Windows Teil-Updates ab
    required property var ov
    required property real originX
    required property real originY
    required property real dpr
    property real bottomInset: 0        // Taskleiste unten (logische Pixel), für die Karte unten

    readonly property color mint: "#5EF0C4"
    readonly property color coral: "#FF6E5E"
    readonly property color cyan: "#4CC9F0"
    readonly property color lilac: "#8B7CFF"
    readonly property color fill1: "#1C1C1E"
    readonly property color line1: "#3A3A3F"
    readonly property color text1: "#F5F5F7"
    readonly property color text2: "#98989F"
    readonly property color text3: "#6E6E75"
    readonly property string face: "Segoe UI Variable"
    readonly property string icons: "Segoe Fluent Icons"
    readonly property string mono: "Cascadia Mono"
    readonly property bool yolo: ov.mode === "yolo"
    readonly property bool voll: ov.mode === "voll"
    readonly property bool waiting: ov.approval.id !== undefined     // Freigabe-Karte offen

    function lx(px) { return (px - originX) / dpr }
    function ly(py) { return (py - originY) / dpr }
    function holds(px, py) { const x = lx(px), y = ly(py); return x >= 0 && y >= 0 && x < width && y < height }

    // ================= Agenten-Cursor =================
    // Bewegung als Segmente in physischen Pixeln: Bogen (Gleiten) und Linienzug (Ziehen).
    property var segs: []
    property real restX: 0
    property real restY: 0
    property real liveUntil: 0
    property bool shown: false
    readonly property bool cursorInFrame: shown && cursor.opacity > .05 && cursor.x >= 0 && cursor.y >= 0
                                          && cursor.x < width && cursor.y < height
    readonly property int trailMs: 120
    readonly property int trailN: 22

    function ease(t) { return t < .5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2 }
    function posAt(t) {
        if (segs.length === 0 || t <= segs[0].t0) return segs.length ? segs[0].a : { x: restX, y: restY }
        for (let i = 0; i < segs.length; i++) {
            const s = segs[i]
            if (t > s.t0 + s.dur && i < segs.length - 1) continue
            const u = s.dur > 0 ? Math.min(1, Math.max(0, (t - s.t0) / s.dur)) : 1
            if (s.type === "curve") {
                const e = ease(u), m = 1 - e
                return { x: m * m * s.a.x + 2 * m * e * s.c.x + e * e * s.b.x,
                         y: m * m * s.a.y + 2 * m * e * s.c.y + e * e * s.b.y }
            }
            const want = u * s.total
            let k = 1
            while (k < s.cum.length - 1 && s.cum[k] < want) k++
            const l0 = s.cum[k - 1], l1 = s.cum[k], f = l1 > l0 ? (want - l0) / (l1 - l0) : 1
            const p0 = s.pts[k - 1], p1 = s.pts[k]
            return { x: p0[0] + (p1[0] - p0[0]) * f, y: p0[1] + (p1[1] - p0[1]) * f }
        }
        return { x: restX, y: restY }
    }
    function pressedAt(t) {
        for (const s of segs) if (s.type === "poly" && t >= s.t0 && t <= s.t0 + s.dur) return true
        return false
    }

    Connections {
        target: root.ov
        function onPointer(ev) {
            const now = Date.now()
            if (ev.kind === "move" || ev.kind === "drag") {
                const from = root.shown && cursor.opacity > .05 ? root.posAt(now) : { x: ev.cx, y: ev.cy }
                const to = { x: ev.x, y: ev.y }
                const dx = to.x - from.x, dy = to.y - from.y, d = Math.hypot(dx, dy)
                // leichter Bogen statt Lineal: wirkt wie eine Hand, nie mehr als 12 % Ausschlag
                const bend = Math.min(.12 * d, 90) * (dx >= 0 ? -1 : 1)
                const c = { x: (from.x + to.x) / 2 - dy / Math.max(d, 1) * bend, y: (from.y + to.y) / 2 + dx / Math.max(d, 1) * bend }
                const list = [{ type: "curve", t0: now, dur: ev.ms || 0, a: from, b: to, c: c }]
                if (ev.path && ev.path.length > 1) {
                    const cum = [0]
                    for (let i = 1; i < ev.path.length; i++)
                        cum.push(cum[i - 1] + Math.hypot(ev.path[i][0] - ev.path[i - 1][0], ev.path[i][1] - ev.path[i - 1][1]))
                    list.push({ type: "poly", t0: now + (ev.ms || 0), dur: Math.max(60, ev.pathMs || 0), pts: ev.path, cum: cum, total: cum[cum.length - 1] })
                }
                const last = list[list.length - 1]
                root.restX = last.type === "curve" ? to.x : ev.path[ev.path.length - 1][0]
                root.restY = last.type === "curve" ? to.y : ev.path[ev.path.length - 1][1]
                root.segs = list
                root.liveUntil = last.t0 + last.dur + root.trailMs + 80
                // Nur das Fenster zeichnet, durch das der Weg führt (jedes zeichnende Fenster kostet Bildrate).
                const xs = [from.x, to.x, c.x], ys = [from.y, to.y, c.y]
                if (ev.path) for (const q of ev.path) { xs.push(q[0]); ys.push(q[1]) }
                const pad = 80 * root.dpr
                const x0 = root.lx(Math.min(...xs) - pad), x1 = root.lx(Math.max(...xs) + pad)
                const y0 = root.ly(Math.min(...ys) - pad), y1 = root.ly(Math.max(...ys) + pad)
                root.shown = x1 >= 0 && y1 >= 0 && x0 < root.width && y0 < root.height
                frames.running = root.shown
            } else {
                const p = root.posAt(now)
                if (!root.shown) return
                const color = ev.kind === "rightclick" ? root.lilac : root.mint
                ripples.fire(p.x, p.y, color, 0)
                if (ev.kind === "double") ripples.fire(p.x, p.y, color, 110)
                if (ev.kind !== "scroll") cursor.tap()
                root.liveUntil = Math.max(root.liveUntil, now + 450)
                frames.running = root.shown
            }
        }
    }

    FrameAnimation {
        id: frames
        running: false
        property real vx: 0
        onTriggered: {
            const now = Date.now()
            const head = root.posAt(now)
            const hx = root.lx(head.x), hy = root.ly(head.y)
            vx = vx * .7 + (hx - cursor.x) * .3
            cursor.x = hx
            cursor.y = hy
            cursor.press = root.pressedAt(now)
            cursor.tilt = Math.max(-14, Math.min(14, vx * .9))
            // Spur: Positionen der letzten 150 ms, vorne breit, hinten spitz
            const pts = []
            for (let k = 0; k <= root.trailN; k++) {
                const p = root.posAt(now - k * root.trailMs / root.trailN)
                pts.push({ x: root.lx(p.x), y: root.ly(p.y) })
            }
            let len = 0
            for (let k = 1; k < pts.length; k++) len += Math.hypot(pts[k].x - pts[k - 1].x, pts[k].y - pts[k - 1].y)
            trail.update(pts, len)
            if (now > root.liveUntil) {
                trail.update([], 0)
                running = false
            }
        }
    }

    // Die Spur liegt in ihrem eigenen kleinen Rahmen: nur dieser Bereich wird je Bild neu gezeichnet.
    Shape {
        id: trail
        preferredRendererType: Shape.CurveRenderer
        visible: root.shown
        opacity: cursor.opacity
        property real hx: 0
        property real hy: 0
        property real tx: 0
        property real ty: 0
        function ribbon(pts, w, ox, oy) {
            const n = pts.length, left = [], right = []
            for (let k = 0; k < n; k++) {
                const a = pts[Math.max(0, k - 1)], b = pts[Math.min(n - 1, k + 1)]
                let nx = -(b.y - a.y), ny = b.x - a.x
                const l = Math.hypot(nx, ny) || 1
                const half = w * Math.pow(1 - k / (n - 1), 1.35) / 2
                nx = nx / l * half; ny = ny / l * half
                left.push(Qt.point(pts[k].x + nx - ox, pts[k].y + ny - oy))
                right.unshift(Qt.point(pts[k].x - nx - ox, pts[k].y - ny - oy))
            }
            return left.concat(right)
        }
        function update(pts, len) {
            if (pts.length < 2 || len < 3) { glowPath.path = []; corePath.path = []; width = 0; height = 0; return }
            let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9
            for (const p of pts) { x0 = Math.min(x0, p.x); y0 = Math.min(y0, p.y); x1 = Math.max(x1, p.x); y1 = Math.max(y1, p.y) }
            x0 = Math.floor(x0 - 12); y0 = Math.floor(y0 - 12)
            x = x0; y = y0; width = Math.ceil(x1 + 12 - x0); height = Math.ceil(y1 + 12 - y0)
            hx = pts[0].x - x0; hy = pts[0].y - y0; tx = pts[pts.length - 1].x - x0; ty = pts[pts.length - 1].y - y0
            const k = Math.min(1, len / 60)          // kurze Wege: dünnere Spur
            glowPath.path = ribbon(pts, 18 * k, x0, y0)
            corePath.path = ribbon(pts, 5 * k, x0, y0)
        }
        ShapePath {
            strokeColor: "transparent"
            fillGradient: LinearGradient {
                x1: trail.hx; y1: trail.hy; x2: trail.tx; y2: trail.ty
                GradientStop { position: 0; color: Qt.rgba(0.37, 0.94, 0.77, 0.30) }
                GradientStop { position: 1; color: Qt.rgba(0.30, 0.79, 0.94, 0.0) }
            }
            PathPolyline { id: glowPath }
        }
        ShapePath {
            strokeColor: "transparent"
            fillGradient: LinearGradient {
                x1: trail.hx; y1: trail.hy; x2: trail.tx; y2: trail.ty
                GradientStop { position: 0; color: Qt.rgba(0.37, 0.94, 0.77, 0.85) }
                GradientStop { position: 1; color: Qt.rgba(0.30, 0.79, 0.94, 0.0) }
            }
            PathPolyline { id: corePath }
        }
    }

    // Klick-Wellen (kleiner Vorrat, reihum benutzt)
    Item {
        id: ripples
        anchors.fill: parent
        property int next: 0
        function fire(px, py, color, delay) {
            const r = pool.itemAt(next)
            next = (next + 1) % pool.count
            r.cx = root.lx(px); r.cy = root.ly(py); r.tint = color
            r.go.delay = delay
            r.go.restart()
        }
        Repeater {
            id: pool
            model: 6
            Rectangle {
                id: ring
                property real cx: 0
                property real cy: 0
                property color tint: root.mint
                property real s: 0
                property alias go: go
                x: cx - width / 2
                y: cy - height / 2
                width: 12 + 46 * s
                height: width
                radius: width / 2
                color: "transparent"
                border.width: 2.5
                border.color: tint
                opacity: 0
                SequentialAnimation {
                    id: go
                    property int delay: 0
                    PauseAnimation { duration: go.delay }
                    ParallelAnimation {
                        NumberAnimation { target: ring; property: "s"; from: 0; to: 1; duration: 420; easing.type: Easing.OutCubic }
                        NumberAnimation { target: ring; property: "opacity"; from: .95; to: 0; duration: 420; easing.type: Easing.InQuad }
                    }
                }
            }
        }
    }

    // Der Zeiger selbst: Spitze = Klickpunkt. Mint statt Weiß, damit man ihn vom echten unterscheidet.
    Item {
        id: cursor
        width: 1; height: 1
        visible: root.shown
        opacity: root.ov.cursorAlive ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: root.ov.cursorAlive ? 120 : 420 } }
        property bool press: false
        property real tilt: 0
        property real squish: 1
        function tap() { tapAnim.restart() }
        SequentialAnimation {
            id: tapAnim
            NumberAnimation { target: cursor; property: "squish"; to: .78; duration: 70; easing.type: Easing.OutQuad }
            NumberAnimation { target: cursor; property: "squish"; to: 1; duration: 220; easing.type: Easing.OutBack }
        }
        Item {
            id: arrow
            width: 24; height: 26
            transform: [
                Scale { xScale: cursor.squish * (cursor.press ? .86 : 1); yScale: xScale },
                Rotation { angle: cursor.tilt }
            ]
            Shape {
                id: arrowShape
                anchors.fill: parent
                preferredRendererType: Shape.CurveRenderer
                ShapePath {
                    strokeColor: "#0B0B0C"
                    strokeWidth: 1.6
                    joinStyle: ShapePath.RoundJoin
                    fillGradient: LinearGradient {
                        x1: 0; y1: 0; x2: 14; y2: 22
                        GradientStop { position: 0; color: root.mint }
                        GradientStop { position: 1; color: root.cyan }
                    }
                    PathSvg { path: "M 1 1 L 1 19.5 L 6 15 L 9.4 22.6 L 13 21 L 9.6 13.6 L 16.2 13.6 Z" }
                }
            }
            MultiEffect {
                source: arrowShape
                anchors.fill: arrowShape
                shadowEnabled: true
                shadowColor: "#99000000"
                shadowBlur: .5
                shadowVerticalOffset: 2
                z: -1
            }
        }
    }

    // ================= Markierungen =================
    Repeater {
        model: root.ov.marks
        delegate: Loader {
            id: mark
            required property var modelData
            readonly property var m: modelData
            active: root.holds(m.x + (m.w || 0) / 2, m.y + (m.h || 0) / 2)
            sourceComponent: m.kind === "arrow" ? arrowMark : m.kind === "text" ? textMark : boxMark
        }
    }

    // Spotlight: der Rest dieses Bildschirms wird gedimmt (nur der erste „highlight“).
    Shape {
        id: spot
        anchors.fill: parent
        readonly property var h: { const l = root.ov.marks.filter(m => m.kind === "highlight"); return l.length ? l[0] : null }
        visible: opacity > 0
        opacity: h && root.holds(h.x + h.w / 2, h.y + h.h / 2) ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: 280 } }
        z: -1
        ShapePath {
            fillColor: "#6B000000"
            fillRule: ShapePath.OddEvenFill
            strokeColor: "transparent"
            PathSvg {
                path: {
                    const W = root.width, H = root.height
                    if (!spot.h) return `M0 0 H${W} V${H} H0 Z`
                    const x = root.lx(spot.h.x) - 8, y = root.ly(spot.h.y) - 8, w = spot.h.w / root.dpr + 16, hh = spot.h.h / root.dpr + 16
                    const r = Math.min(12, hh / 2)
                    return `M0 0 H${W} V${H} H0 Z M${x + r} ${y} H${x + w - r} Q${x + w} ${y} ${x + w} ${y + r} V${y + hh - r} Q${x + w} ${y + hh} ${x + w - r} ${y + hh} H${x + r} Q${x} ${y + hh} ${x} ${y + hh - r} V${y + r} Q${x} ${y} ${x + r} ${y} Z`
                }
            }
        }
    }

    component Label: Rectangle {
        property string text: ""
        height: 30
        width: Math.min(360, row.implicitWidth + 26)
        radius: 15
        color: root.fill1
        border.width: 1
        border.color: root.line1
        visible: text.length > 0
        Row {
            id: row
            anchors.verticalCenter: parent.verticalCenter
            x: 12
            spacing: 8
            Rectangle { width: 6; height: 6; radius: 3; color: root.mint; anchors.verticalCenter: parent.verticalCenter }
            Text {
                text: parent.parent.text
                color: root.text1
                font.family: root.face
                font.pixelSize: 13
                elide: Text.ElideRight
                width: Math.min(implicitWidth, 320)
            }
        }
    }

    Component {
        id: boxMark
        Item {
            readonly property var m: parent ? parent.m : ({})
            readonly property bool round: m.kind === "circle"
            x: root.lx(m.x) - 6
            y: root.ly(m.y) - 6
            width: m.w / root.dpr + 12
            height: m.h / root.dpr + 12
            opacity: 0
            scale: 1.08
            Component.onCompleted: { opacity = 1; scale = 1 }
            Behavior on opacity { NumberAnimation { duration: 220 } }
            Behavior on scale { NumberAnimation { duration: 320; easing.type: Easing.OutBack } }
            Rectangle {   // dunkler Hof: sichtbar auf hellen und dunklen Oberflächen
                anchors.fill: parent; anchors.margins: -2
                radius: parent.round ? height / 2 : 12
                color: "transparent"; border.width: 6; border.color: "#59000000"
            }
            Rectangle {
                id: glowRing
                anchors.fill: parent; anchors.margins: -5
                radius: parent.round ? height / 2 : 14
                color: "transparent"; border.width: 4; border.color: root.mint
                opacity: .25
                SequentialAnimation on opacity {
                    loops: 4
                    NumberAnimation { to: .7; duration: 520; easing.type: Easing.InOutSine }
                    NumberAnimation { to: .2; duration: 520; easing.type: Easing.InOutSine }
                }
            }
            Rectangle {
                anchors.fill: parent
                radius: parent.round ? height / 2 : 10
                color: Qt.rgba(0.37, 0.94, 0.77, 0.08)
                border.width: 3; border.color: root.mint
            }
            Label {
                text: m.label || ""
                x: Math.max(-parent.x + 8, Math.min(0, root.width - parent.x - width - 8))
                y: parent.y > 46 ? -height - 10 : parent.height + 10
            }
        }
    }

    Component {
        id: textMark
        Label {
            readonly property var m: parent ? parent.m : ({})
            text: m.label || ""
            x: Math.min(root.width - width - 8, root.lx(m.x))
            y: root.ly(m.y)
            opacity: 0
            Component.onCompleted: opacity = 1
            Behavior on opacity { NumberAnimation { duration: 220 } }
        }
    }

    Component {
        id: arrowMark
        Item {
            id: am
            readonly property var m: parent ? parent.m : ({})
            width: root.width; height: root.height
            readonly property real bx: root.lx(m.x)
            readonly property real by: root.ly(m.y)
            readonly property real ax: root.lx(m.x2 !== undefined ? m.x2 : m.x - 170 * root.dpr)
            readonly property real ay: root.ly(m.y2 !== undefined ? m.y2 : m.y - 110 * root.dpr)
            // Kontrollpunkt: leichter Bogen
            readonly property real cx: (ax + bx) / 2 + (by - ay) * .18
            readonly property real cy: (ay + by) / 2 - (bx - ax) * .18
            property real grow: 0
            NumberAnimation on grow { from: 0; to: 1; duration: 420; easing.type: Easing.OutCubic }
            function pt(t) { const m1 = 1 - t; return Qt.point(m1 * m1 * ax + 2 * m1 * t * cx + t * t * bx, m1 * m1 * ay + 2 * m1 * t * cy + t * t * by) }
            readonly property var line: { const l = []; for (let i = 0; i <= 28; i++) l.push(pt(i / 28 * grow)); return l }
            readonly property real ang: Math.atan2(by - cy, bx - cx)
            Shape {
                anchors.fill: parent
                preferredRendererType: Shape.CurveRenderer
                ShapePath {
                    strokeColor: "#59000000"; strokeWidth: 9; fillColor: "transparent"
                    capStyle: ShapePath.RoundCap; joinStyle: ShapePath.RoundJoin
                    PathPolyline { path: am.line }
                }
                ShapePath {
                    strokeColor: root.mint; strokeWidth: 4.5; fillColor: "transparent"
                    capStyle: ShapePath.RoundCap; joinStyle: ShapePath.RoundJoin
                    PathPolyline { path: am.line }
                }
                ShapePath {
                    strokeColor: "#59000000"; strokeWidth: 2.5
                    fillColor: root.mint
                    joinStyle: ShapePath.RoundJoin
                    PathPolyline {
                        path: {
                            const a = am.ang, L = 20 * am.grow, Wd = 11 * am.grow
                            return [Qt.point(am.bx, am.by),
                                    Qt.point(am.bx - L * Math.cos(a) + Wd * Math.sin(a), am.by - L * Math.sin(a) - Wd * Math.cos(a)),
                                    Qt.point(am.bx - L * Math.cos(a) - Wd * Math.sin(a), am.by - L * Math.sin(a) + Wd * Math.cos(a)),
                                    Qt.point(am.bx, am.by)]
                        }
                    }
                }
            }
            Label {
                text: am.m.label || ""
                x: Math.max(8, Math.min(root.width - width - 8, am.ax - width / 2))
                y: am.ay < am.by ? am.ay - height - 6 : am.ay + 6
                opacity: am.grow
            }
        }
    }

    // ================= Turn-Pille oben =================
    Rectangle {
        id: pill
        readonly property var r: root.ov.rect
        readonly property bool here: r.length === 4 && r[2] > 0 ? root.holds(r[0] + r[2] / 2, r[1] + 4) : root.originX === 0 && root.originY === 0
        visible: opacity > 0
        opacity: root.ov.pill && here ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: 240 } }
        x: (here && r[2] > 0 ? root.lx(r[0] + r[2] / 2) : root.width / 2) - width / 2
        y: (here && r[2] > 0 ? root.ly(r[1]) : 0) + (root.ov.pill ? 10 : -6)
        Behavior on y { NumberAnimation { duration: 260; easing.type: Easing.OutCubic } }
        height: 30
        width: pillRow.implicitWidth + pillRow.x + 12
        radius: 15
        color: root.fill1
        border.width: 1
        border.color: root.yolo ? Qt.rgba(1, 0.43, 0.37, 0.55) : "#2C2C2F"
        Row {
            id: pillRow
            anchors.verticalCenter: parent.verticalCenter
            x: root.yolo || root.voll ? 6 : 12
            spacing: 8
            Rectangle {   // YOLO: Schutzabfragen aus
                visible: root.yolo
                anchors.verticalCenter: parent.verticalCenter
                width: yoloText.implicitWidth + 14; height: 18; radius: 9
                color: root.coral
                Text { id: yoloText; anchors.centerIn: parent; text: "YOLO"; color: "#1A0705"; font.family: root.face; font.pixelSize: 10; font.weight: Font.Bold; font.letterSpacing: 0.6 }
            }
            Rectangle {   // Voller Zugriff: neutrale Marke
                objectName: "pillVoll"
                visible: root.voll
                anchors.verticalCenter: parent.verticalCenter
                width: vollText.implicitWidth + 14; height: 18; radius: 9
                color: "transparent"; border.width: 1; border.color: root.text2
                Text { id: vollText; anchors.centerIn: parent; text: "Voll"; color: root.text2; font.family: root.face; font.pixelSize: 10; font.weight: Font.Bold; font.letterSpacing: 0.6 }
            }
            Item {   // läuft = Bogen dreht sich, fertig = Punkt, Karte offen = coral Punkt
                width: 12; height: 12
                anchors.verticalCenter: parent.verticalCenter
                Shape {
                    anchors.fill: parent
                    visible: root.ov.busy && !root.waiting
                    preferredRendererType: Shape.CurveRenderer
                    RotationAnimation on rotation { from: 0; to: 360; duration: 900; loops: Animation.Infinite; running: root.ov.busy && !root.waiting && pill.visible }
                    ShapePath {
                        strokeColor: root.mint; strokeWidth: 2; fillColor: "transparent"; capStyle: ShapePath.RoundCap
                        PathAngleArc { centerX: 6; centerY: 6; radiusX: 5; radiusY: 5; startAngle: 0; sweepAngle: 270 }
                    }
                }
                Rectangle {
                    objectName: "pillDot"
                    visible: !root.ov.busy || root.waiting
                    anchors.centerIn: parent
                    width: root.waiting ? 9 : 7; height: width; radius: width / 2
                    color: root.waiting ? root.coral : root.mint
                }
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: "Turns"
                color: root.text2; font.family: root.face; font.pixelSize: 12
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: root.ov.turns
                color: root.text1; font.family: root.face; font.pixelSize: 13; font.weight: Font.DemiBold
                font.features: { "tnum": 1 }
            }
            Rectangle { width: 1; height: 14; color: "#3A3A3F"; anchors.verticalCenter: parent.verticalCenter }
            Text {
                objectName: "pillText"
                anchors.verticalCenter: parent.verticalCenter
                text: root.waiting ? "Wartet auf dich" : root.ov.busy ? root.ov.pillText : "Fertig"
                textFormat: Text.PlainText
                color: root.waiting ? root.text1 : root.text2; font.family: root.face; font.pixelSize: 12
                font.weight: root.waiting ? Font.DemiBold : Font.Normal
                width: Math.min(implicitWidth, 260)
                elide: Text.ElideRight
            }
            Rectangle {
                objectName: "pillEsc"
                visible: root.ov.busy && !root.waiting
                anchors.verticalCenter: parent.verticalCenter
                width: escText.implicitWidth + 12; height: 18; radius: 5
                color: "transparent"; border.width: 1; border.color: "#3A3A3F"
                Text { id: escText; anchors.centerIn: parent; text: "Esc Esc"; color: root.text3; font.family: root.face; font.pixelSize: 11 }
            }
        }
    }

    // ================= Freigabe-Karte =================
    // Auf dem Bildschirm, auf dem Zuruf arbeitet, auf der Seite des Zielpunkts mit mehr Platz (Ziel
    // unten -> Karte oben unter der Turn-Pille, Ziel oben -> Karte unten über der Taskleiste). Die Karte
    // bleibt immer mindestens gap vom Zielpunkt weg: wenig Platz -> kleineres Bild, sonst ohne Bild,
    // sonst neben dem Punkt. Bewusst ohne Knöpfe (der Agent könnte sie anklicken): freigeben nur per
    // Taste, Esc bricht ab. Alle Texte als PlainText: Fenstertitel und Modelltext dürfen die Vorschau
    // nicht als HTML verfälschen.
    Item {
        id: card
        objectName: "card"
        readonly property bool open: root.waiting
        property var shown: ({ rows: [] })      // Inhalt bleibt beim Ausblenden stehen
        property string lastId: ""              // leer, sobald keine Karte offen ist: dieselbe id kommt dann neu
        property real t0: 0
        property int secs: 0
        readonly property int total: shown.timeout || 120
        Connections {
            target: root.ov
            function onChanged() {
                const c = root.ov.approval
                if (c.id === undefined) card.lastId = ""
                else if (String(c.id) !== card.lastId) { card.lastId = String(c.id); card.t0 = Date.now(); card.shown = c; card.tick() }
            }
        }
        function tick() { secs = Math.max(0, Math.ceil(total - (Date.now() - t0) / 1000)) }
        Timer { interval: 1000; repeat: true; running: card.open && card.visible; onTriggered: card.tick() }
        // Zeile „Aktion“ (laut Schnittstelle die erste) groß unter dem Titel, die übrigen darunter
        readonly property var rows: shown.rows || []
        readonly property int leadAt: {
            for (let i = 0; i < rows.length; i++) if (rows[i][0] === "Aktion") return i
            return rows.length ? 0 : -1
        }
        readonly property string lead: leadAt >= 0 ? String(rows[leadAt][1]) : ""
        // Zeile „Bild“ (z. B. „Stand vor diesem Schritt“) gehört zum Bild: klein darunter, nicht in die Liste
        readonly property int noteAt: {
            for (let i = 0; i < rows.length; i++) if (rows[i][0] === "Bild" && i !== leadAt) return i
            return -1
        }
        readonly property string note: noteAt >= 0 ? String(rows[noteAt][1]) : ""
        readonly property var rest: rows.filter((x, i) => i !== leadAt && i !== noteAt)
        readonly property string thumb: shown.thumb ? String(shown.thumb) : ""
        readonly property var point: shown.point && shown.point.length === 2 ? shown.point : null
        readonly property var r: root.ov.rect
        readonly property bool ranged: r.length === 4 && r[2] > 0
        readonly property bool here: pill.here
        // Platz: unter der Turn-Pille bis über die Taskleiste bzw. den Rand des Arbeitsbereichs
        readonly property real areaTop: (ranged && here ? root.ly(r[1]) : 0) + 50
        readonly property real areaBottom: Math.min(root.height - root.bottomInset, ranged && here ? root.ly(r[1] + r[3]) : root.height) - 16
        readonly property int gap: 28            // 24 px plus der dunkle Hof (4 px) um die Karte
        readonly property bool hasPoint: point !== null && root.holds(point[0], point[1])
        readonly property real px: hasPoint ? root.lx(point[0]) : 0
        readonly property real py: hasPoint ? root.ly(point[1]) : 0
        readonly property real roomAbove: hasPoint ? py - gap - areaTop : areaBottom - areaTop
        readonly property real roomBelow: hasPoint ? areaBottom - py - gap : 0
        readonly property bool below: roomBelow > roomAbove
        // Höhe ohne Bild; passt die Karte auch so weder über noch unter den Punkt -> neben den Punkt
        readonly property real baseH: head.implicitHeight + foot.implicitHeight + col.spacing + 34
        readonly property var sideX: {
            if (!hasPoint) return null
            const side = 96                       // seitlich mehr: Knöpfe sind breiter als hoch
            const l = px - side - width, rr = px + side
            const lOk = l >= 12, rOk = rr + width <= root.width - 12
            if (lOk && (!rOk || px > root.width / 2)) return l
            return rOk ? rr : null
        }
        readonly property bool beside: hasPoint && Math.max(roomAbove, roomBelow) < baseH && sideX !== null
        readonly property real room: beside ? areaBottom - areaTop : Math.max(roomAbove, roomBelow)
        // So hoch darf das Bild sein (samt Hinweis darunter); zu wenig Platz -> ohne Bild
        readonly property real thumbMax: Math.floor(Math.min(240, room - Math.ceil(baseH) - col.spacing
                                                             - (note.length ? Math.ceil(thumbNote.implicitHeight) + thumbPart.spacing : 0)))
        visible: opacity > 0
        opacity: open && here ? 1 : 0
        scale: open ? 1 : 0.97
        Behavior on opacity { NumberAnimation { duration: 200 } }
        Behavior on scale { NumberAnimation { duration: 260; easing.type: Easing.OutCubic } }
        width: Math.min(440, root.width - 24)
        height: col.implicitHeight + 34
        x: Math.round(beside ? sideX : (ranged && here ? root.lx(r[0] + r[2] / 2) : root.width / 2) - width / 2)
        y: Math.round(beside ? Math.max(areaTop, Math.min(areaBottom - height, py - height / 2))
                             : below ? Math.max(areaTop, areaBottom - height) : areaTop)

        Rectangle {   // dunkler Hof: hebt die Karte von hellen Fenstern ab
            anchors.fill: parent; anchors.margins: -4
            radius: 24; color: "transparent"
            border.width: 4; border.color: "#26000000"
        }
        Rectangle {
            anchors.fill: parent
            radius: 20
            color: root.fill1
            border.width: 1
            border.color: Qt.rgba(1, 0.43, 0.37, 0.6)
        }
        Column {
            id: col
            x: 18; y: 17
            width: card.width - 36
            spacing: 12
            Column {   // Kopf, Aktion, Zeilen: Höhe ohne Bild (für den Platz)
                id: head
                width: parent.width
                spacing: 12
                Item {
                    width: parent.width
                    height: 32
                    Rectangle {
                        id: badge
                        width: 32; height: 32; radius: 16
                        color: Qt.rgba(1, 0.43, 0.37, 0.16)
                        Text { anchors.centerIn: parent; text: "\uE72E"; textFormat: Text.PlainText; font.family: root.icons; font.pixelSize: 14; color: root.coral }
                    }
                    Column {
                        anchors.left: badge.right; anchors.leftMargin: 12
                        anchors.right: timeLeft.left; anchors.rightMargin: 8
                        anchors.verticalCenter: parent.verticalCenter
                        Text {
                            objectName: "cardTitle"
                            width: parent.width
                            text: card.shown.title || "Freigabe"
                            textFormat: Text.PlainText
                            color: root.text1; font.family: root.face; font.pixelSize: 15; font.weight: Font.DemiBold
                            elide: Text.ElideRight
                        }
                        Text {
                            objectName: "cardSubtitle"
                            width: parent.width
                            text: card.shown.subtitle || ({ modell: "Zuruf fragt vor dem Ausführen", klick: "Erkannt vor der Eingabe",
                                                             regel: "Riskante Eingabe", api: "Sicherheitsprüfung von OpenAI" })[card.shown.source] || ""
                            textFormat: Text.PlainText
                            color: root.text2; font.family: root.face; font.pixelSize: 12
                            elide: Text.ElideRight
                        }
                    }
                    Text {
                        id: timeLeft
                        objectName: "cardCountdown"
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        text: card.secs + " s"
                        textFormat: Text.PlainText
                        color: card.secs <= 15 ? root.coral : root.text2
                        font.family: root.face; font.pixelSize: 12
                        font.weight: card.secs <= 15 ? Font.DemiBold : Font.Normal
                        font.features: { "tnum": 1 }
                    }
                }
                Text {   // Was genau passiert (Zeile „Aktion“)
                    objectName: "cardLead"
                    visible: card.lead.length > 0
                    width: parent.width
                    text: card.lead
                    textFormat: Text.PlainText
                    color: root.text1; font.family: root.face; font.pixelSize: 15; font.weight: Font.Medium
                    lineHeight: 1.12
                    wrapMode: Text.Wrap
                    maximumLineCount: 3
                    elide: Text.ElideRight
                }
                Rectangle { visible: card.rest.length > 0; width: parent.width; height: 1; color: "#2C2C2F" }
                Repeater {
                    model: card.rest
                    Row {
                        required property var modelData
                        spacing: 12
                        readonly property bool code: String(modelData[0]).startsWith("Befehl")
                        Text {
                            width: 78
                            text: parent.modelData[0]
                            textFormat: Text.PlainText
                            color: root.text2; font.family: root.face; font.pixelSize: 12
                            topPadding: 1
                            wrapMode: Text.Wrap
                            maximumLineCount: 2
                            elide: Text.ElideRight
                        }
                        Text {
                            width: col.width - 90
                            text: parent.modelData[1]
                            textFormat: Text.PlainText
                            color: root.text1; font.family: parent.code ? root.mono : root.face; font.pixelSize: parent.code ? 12 : 13
                            font.weight: Font.Medium
                            wrapMode: Text.Wrap
                            maximumLineCount: 3
                            elide: Text.ElideRight
                        }
                    }
                }
            }
            // Bildausschnitt um das Ziel: unabhängiger Beleg, was wirklich zu sehen ist
            Column {
                id: thumbPart
                width: parent.width
                spacing: 6
                visible: thumbBox.ok
                Item {
                    id: thumbBox
                    objectName: "cardThumb"
                    readonly property real sw: shot.sourceSize.width
                    readonly property real sh: shot.sourceSize.height
                    readonly property real k: sw > 0 && sh > 0 ? Math.min(1, col.width / sw, Math.max(0, card.thumbMax) / sh) : 0
                    // kleiner als 72 px (bzw. als das Bild selbst) sagt das Bild nichts mehr: dann weglassen
                    readonly property bool ok: card.thumb.length > 0 && shot.status === Image.Ready
                                               && card.thumbMax >= Math.min(72, sh)
                    x: Math.round((col.width - width) / 2)
                    width: Math.round(sw * k)
                    height: Math.floor(sh * k)           // abrunden: nie über den Platz hinaus
                    Image {
                        id: shot
                        anchors.fill: parent
                        source: card.thumb.length > 0 ? "data:image/jpeg;base64," + card.thumb : ""
                        cache: false
                        smooth: true
                        mipmap: true
                    }
                    Shape {   // runde Ecken (geht auch mit Software-Rendering): Ecken in Kartenfarbe übermalen
                        anchors.fill: parent
                        ShapePath {
                            fillColor: root.fill1
                            fillRule: ShapePath.OddEvenFill
                            strokeColor: "transparent"
                            PathSvg {
                                path: {
                                    const W = thumbBox.width, H = thumbBox.height, q = 10
                                    if (W < 2 * q || H < 2 * q) return ""
                                    return `M0 0 H${W} V${H} H0 Z M${q} 0 H${W - q} Q${W} 0 ${W} ${q} V${H - q} Q${W} ${H} ${W - q} ${H} H${q} Q0 ${H} 0 ${H - q} V${q} Q0 0 ${q} 0 Z`
                                }
                            }
                        }
                    }
                    Rectangle { anchors.fill: parent; radius: 10; color: "transparent"; border.width: 1; border.color: root.line1 }
                }
                Text {   // z. B. „Stand vor diesem Schritt“: das Bild ist nicht frisch
                    id: thumbNote
                    objectName: "cardThumbNote"
                    visible: card.note.length > 0
                    x: thumbBox.x
                    width: col.width - 2 * thumbBox.x
                    text: card.note
                    textFormat: Text.PlainText
                    color: root.coral; font.family: root.face; font.pixelSize: 11
                    elide: Text.ElideRight
                }
            }
            Column {   // Countdown und Tasten
                id: foot
                width: parent.width
                spacing: 12
                // Trennlinie = Countdown: der coral Teil schrumpft bis zur Zeitgrenze
                Rectangle {
                    width: parent.width; height: 2; radius: 1; color: "#2C2C2F"
                    Rectangle {
                        height: 2; radius: 1; color: root.coral
                        width: parent.width * card.secs / Math.max(1, card.total)
                        Behavior on width { NumberAnimation { duration: 900 } }
                    }
                }
                Row {
                    spacing: 8
                    Keycap { label: card.shown.hotkey || "Strg+Alt+Enter"; hot: true }
                    Text { text: "Freigeben"; textFormat: Text.PlainText; color: root.text1; font.family: root.face; font.pixelSize: 13; font.weight: Font.DemiBold; anchors.verticalCenter: parent.verticalCenter }
                    Item { width: 14; height: 1 }
                    Keycap { label: "Esc" }
                    Text { text: "Abbrechen"; textFormat: Text.PlainText; color: root.text2; font.family: root.face; font.pixelSize: 13; anchors.verticalCenter: parent.verticalCenter }
                }
            }
        }
    }

    // Zielpunkt der Karte: pulsierender coral Ring, solange die Karte offen ist
    Item {
        id: target
        objectName: "pointRing"
        readonly property var p: card.point
        readonly property bool on: card.open && p !== null && root.holds(p[0], p[1])
        visible: on
        x: on ? Math.round(root.lx(p[0])) : 0
        y: on ? Math.round(root.ly(p[1])) : 0
        Repeater {
            model: 2
            Rectangle {
                id: wave
                required property int index
                property real s: 0
                x: -width / 2; y: -height / 2
                width: 34 + 52 * s; height: width; radius: width / 2
                color: "transparent"
                border.width: 3; border.color: root.coral
                opacity: (1 - s) * .9
                SequentialAnimation {
                    running: target.on
                    PauseAnimation { duration: wave.index * 650 }
                    SequentialAnimation {
                        loops: Animation.Infinite
                        NumberAnimation { target: wave; property: "s"; from: 0; to: 1; duration: 1300; easing.type: Easing.OutCubic }
                    }
                }
            }
        }
        // fester Ring mit dunklem Hof (auf hellen und dunklen Flächen sichtbar), innen frei: das Ziel bleibt lesbar
        Rectangle {
            x: -19; y: -19; width: 38; height: 38; radius: 19
            color: "transparent"; border.width: 7; border.color: "#59000000"
        }
        Rectangle {
            x: -17; y: -17; width: 34; height: 34; radius: 17
            color: "transparent"; border.width: 3; border.color: root.coral
        }
        Rectangle {   // genauer Zielpunkt
            x: -3; y: -3; width: 6; height: 6; radius: 3
            color: root.coral; border.width: 1; border.color: "#99000000"
        }
    }

    component Keycap: Rectangle {
        property string label
        property bool hot: false
        height: 24
        width: kt.implicitWidth + 16
        radius: 7
        color: hot ? Qt.rgba(1, 0.43, 0.37, 0.14) : "#232326"
        border.width: 1
        border.color: hot ? Qt.rgba(1, 0.43, 0.37, 0.7) : root.line1
        Text { id: kt; anchors.centerIn: parent; text: parent.label; textFormat: Text.PlainText; color: parent.hot ? "#FFD2CC" : root.text1; font.family: root.face; font.pixelSize: 12; font.weight: Font.Medium }
    }
}
