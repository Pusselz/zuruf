// Zuruf Island: schwarze Insel am Bildschirmrand, wie eine Notch, die aus dem Rahmen wächst.
// Zustände: ruhend (schmale Kapsel) → Vorschau (Text, Aktion, Diktat, Antwort) → offen (Gespräch
// oder Einstellungen). YOLO (Schutzabfragen aus) ist in jedem Zustand coral markiert.
// Die Oberkante bleibt fest (Kopf und Zahnrad unter dem Zeiger), die Insel wächst nach unten.
import QtQuick
import QtQuick.Shapes
import QtQuick.Controls.Basic
import QtQuick.Effects

Window {
    id: win
    flags: Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
    color: "transparent"
    visible: true
    title: "Zuruf Live"

    readonly property bool right: bridge.side === "right"
    readonly property color ink: "#000000"
    readonly property color mint: "#5EF0C4"
    readonly property color coral: "#FF6E5E"
    readonly property color text1: "#F5F5F7"
    readonly property color text2: "#98989F"
    readonly property color text3: "#5A5A60"
    readonly property color fill1: "#1C1C1E"
    readonly property string face: "Segoe UI Variable"
    readonly property string icons: "Segoe Fluent Icons"

    // ---------- Zustand ----------
    property bool hoverOpen: false
    property bool forceOpen: bridge.forceOpen
    property string toastText: ""
    property string answerText: ""      // Antwortblock (StyledText aus panel.styled, nur Text des Modells)
    property bool doneFlash: false      // Aufgabe erledigt ohne Inhalt: Zeichen kurz mint
    property bool settingsOpen: false
    property bool yoloAsk: false        // YOLO gewählt, zweite Bestätigung steht aus
    readonly property bool yolo: bridge.mode === "yolo"
    readonly property bool waiting: bridge.approval.id !== undefined
    readonly property bool pinned: input.activeFocus || input.text.length > 0
    readonly property bool expanded: (hoverOpen || pinned || forceOpen) && !bridge.busy && !dragH.active
    // Einklappen schließt die Einstellungen – aber nicht, weil eine Aufgabe startet (danach geht es dort weiter).
    onExpandedChanged: {
        if (expanded) lastOpenH = wantH
        else if (!bridge.busy) { settingsOpen = false; yoloAsk = false }
    }
    // Freigabe-Karte offen: Was genau? (Zeile „Aktion“, sonst die erste Zeile)
    readonly property string approvalLead: {
        const rs = bridge.approval.rows || []
        for (let i = 0; i < rs.length; i++) if (rs[i][0] === "Aktion") return String(rs[i][1])
        return rs.length ? String(rs[0][1]) : ""
    }
    readonly property string approvalPeek: {
        const t = String(bridge.approval.title || "Freigabe").replace(/^Freigabe:\s*/, "")
        const a = approvalLead.length > 90 ? approvalLead.slice(0, 89) + "…" : approvalLead
        return a.length ? t + ": " + a : t        // Tasten stehen als eigene Zeile darunter (peekKeys)
    }
    // Lesetext beim Sprechen: das ganze Diktat (S2), sonst das aktuelle Teilstück
    readonly property string dictText: bridge.dictation.length > 0 ? bridge.dictation : bridge.partial
    // Vorlauf D: ruhige Zeile unter dem Diktat („Outlook · links gefunden“). Nur zum Diktat, nie bei Karte oder Arbeit.
    readonly property string vorschauText: dictText.length > 0 && !waiting && !bridge.busy ? bridge.vorschau : ""
    readonly property bool answerShown: answerText.length > 0 && !waiting
    // Sofort-Rückmeldung: erster Laut bis erster Text (danach steht der Text selbst da). Ruhig: gedämpfte Farbe.
    readonly property bool hoertShown: bridge.hoert && bridge.listening && !bridge.busy && !waiting
                                       && dictText.length === 0
    readonly property string peekText: waiting ? approvalPeek
                                     : dictText.length > 0 ? dictText
                                     : bridge.busy ? bridge.action
                                     : hoertShown ? "Ich höre …"
                                     : toastText.length > 0 ? toastText
                                     : !bridge.hasKey ? "OpenAI-Key fehlt – kopieren, dann hier klicken" : ""
    readonly property bool peek: !expanded && (peekText.length > 0 || answerShown)
    readonly property string mode: !bridge.hasKey ? "error"
                                 : waiting ? "wait"
                                 : bridge.busy ? "busy"
                                 : doneFlash ? "news"
                                 : bridge.listening ? "listen"
                                 : toastText.length > 0 || answerShown ? "news" : "idle"

    readonly property real shoulder: 15
    // Diktat und Antwort: volle Breite 392; Karte: Platz für die Tastenzeile
    readonly property real wantW: expanded ? 392
                                : peek ? (waiting ? 356 : dictText.length > 0 || answerShown ? 392 : 316) : 30
    // offen: so hoch wie der Inhalt (Kopf, Gespräch, Eingabe), höchstens 600
    readonly property real fullH: 44 + 30 + 16 + Math.max(84, list.contentHeight) + 10 + live.height
                                  + (live.height > 0 ? 12 : 0) + 48 + 10 + 14
    readonly property real wantH: expanded ? (settingsOpen ? Math.min(win.height - 60, 44 + 30 + 18 + settingsCol.implicitHeight)
                                                           : Math.max(250, Math.min(600, fullH, win.height - 60)))
                                : peek ? Math.max(62, peekCol.height + 38) : 98
    // Oberkante fest: die eingeklappte Kapsel sitzt mittig am Anker, alles Weitere wächst nach unten
    readonly property real topY: Math.max(shoulder, Math.min(win.height - wantH - shoulder, bridge.anchor * win.height - 49))
    // Inhalt wird in Zielgröße gesetzt (nicht in der animierten): letzte Größe des jeweiligen Zustands
    property real peekW: 316
    property real lastOpenH: 250
    onPeekChanged: if (peek) peekW = wantW
    onWantWChanged: { if (peek) peekW = wantW; pushMask() }
    onWantHChanged: { if (expanded) lastOpenH = wantH; pushMask() }
    onTopYChanged: pushMask()
    onWidthChanged: pushMask()
    onHeightChanged: pushMask()
    property real chatShown: settingsOpen ? 0 : 1
    Behavior on chatShown { NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }

    Connections {
        target: bridge
        function onToast(t) { win.toastText = t; toastTimer.restart() }
        function onAnswer(t, ms) { win.answerText = t; answerTimer.interval = ms; answerTimer.restart() }
        function onDone() { win.doneFlash = true; doneTimer.restart() }
        function onPointerAt(px, py) {
            // Arbeit endet: bis eben gingen Klicks durch die Insel. Zeiger darüber -> sofort öffnen.
            const over = px >= island.x && px <= island.x + island.width
                         && py >= island.y - win.shoulder && py <= island.y + island.height + win.shoulder
            openTimer.stop()
            autoOpenTimer.stop()
            if (over) { closeTimer.stop(); autoOpenTimer.restart() }   // kurz warten: kommt eine Antwort, hat sie Vorrang
            else {
                win.hoverOpen = false
                if (!win.pinned && !win.forceOpen) { win.settingsOpen = false; win.yoloAsk = false }
            }
        }
        function onReset() { conv.clear() }
        function onMessageAdded(kind, t) {
            conv.append({ kind: kind, body: t })
            list.positionViewAtEnd()
        }
        function onChanged() { win.pushMask() }
    }
    Timer { id: toastTimer; interval: 7000; onTriggered: win.toastText = "" }
    Timer { id: answerTimer; interval: 6000; onTriggered: win.answerText = "" }
    Timer { id: doneTimer; interval: 1500; onTriggered: win.doneFlash = false }
    Timer { id: openTimer; interval: 180; onTriggered: if (!pressH.active) win.hoverOpen = true }
    Timer { id: autoOpenTimer; interval: 350; onTriggered: if (win.answerText.length === 0) win.hoverOpen = true }
    Timer { id: closeTimer; interval: 650; onTriggered: win.hoverOpen = false }

    ListModel { id: conv }

    // ---------- Insel ----------
    Item {
        id: island
        objectName: "island"
        width: win.wantW
        height: win.wantH
        x: win.right ? win.width - width : 0
        y: win.topY
        Behavior on width { NumberAnimation { duration: 180; easing.type: Easing.OutCubic; onRunningChanged: if (!running) win.pushMask() } }
        Behavior on height { NumberAnimation { duration: 180; easing.type: Easing.OutCubic; onRunningChanged: if (!running) win.pushMask() } }
        Behavior on y { enabled: !dragH.active; NumberAnimation { duration: 180; easing.type: Easing.OutCubic; onRunningChanged: if (!running) win.pushMask() } }

        // Zuruf hat die Kontrolle: Lichtkante läuft um die Insel (für das Modell unsichtbar).
        Item {
            id: glow
            transform: Scale { origin.x: glow.width / 2; xScale: win.right ? 1 : -1 }
            onVisibleChanged: win.pushMask()
            x: -3
            y: -win.shoulder - 3
            width: island.width + 6
            height: island.height + 2 * win.shoulder + 6
            opacity: bridge.busy ? 1 : 0
            visible: opacity > 0
            Behavior on opacity { NumberAnimation { duration: 420; easing.type: Easing.OutCubic } }
            Shape {
                id: rim
                anchors.fill: parent
                preferredRendererType: Shape.CurveRenderer
                ShapePath {
                    strokeColor: "transparent"
                    fillGradient: ConicalGradient {
                        centerX: rim.width / 2; centerY: rim.height / 2
                        angle: glow.spin
                        GradientStop { position: 0.00; color: "#5EF0C4" }
                        GradientStop { position: 0.30; color: "#4CC9F0" }
                        GradientStop { position: 0.55; color: "#8B7CFF" }
                        GradientStop { position: 0.80; color: "#FF8FB1" }
                        GradientStop { position: 1.00; color: "#5EF0C4" }
                    }
                    PathSvg { path: win.outline(rim.width - 3, island.height + 6, win.shoulder) }
                }
            }
            MultiEffect {
                source: rim
                anchors.fill: rim
                blurEnabled: true
                blur: 1.0
                blurMax: 28
                opacity: 0.85
            }
            property real spin: 0
            // dreht nur, solange Zuruf arbeitet und die Kante zu sehen ist
            NumberAnimation on spin { from: 0; to: 360; duration: 3200; loops: Animation.Infinite; running: bridge.busy && glow.visible }
        }

        Shape {
            id: body
            x: 0
            y: -win.shoulder
            width: island.width
            height: island.height + 2 * win.shoulder
            preferredRendererType: Shape.CurveRenderer
            transform: Scale { origin.x: body.width / 2; xScale: win.right ? 1 : -1 }
            ShapePath {
                fillColor: win.ink
                strokeColor: "transparent"
                PathSvg { path: win.outline(body.width, island.height, win.shoulder) }
            }
            // YOLO: coral Kante um die Insel, auch eingeklappt
            ShapePath {
                fillColor: "transparent"
                strokeColor: win.yolo ? win.coral : "transparent"
                strokeWidth: 2.75
                PathSvg { path: win.outline(body.width, island.height, win.shoulder).replace(" Z", "") }
            }
        }

        HoverHandler {
            onHoveredChanged: {
                // Antwort sichtbar: zum Lesen und Scrollen nicht aufklappen, Ablauf anhalten
                if (hovered) { closeTimer.stop(); if (win.answerShown) answerTimer.stop(); else openTimer.restart() }
                else { openTimer.stop(); closeTimer.restart(); if (win.answerShown) answerTimer.restart() }
            }
        }
        TapHandler {
            onTapped: {
                if (!bridge.hasKey) { bridge.saveKey(); return }
                if (win.answerShown && !win.expanded) { win.closeAnswer(); return }   // Klick/× schließt die Antwort
                win.hoverOpen = true
                input.forceActiveFocus()
            }
        }
        PointHandler { id: pressH }
        DragHandler {
            id: dragH
            target: null
            xAxis.enabled: false
            enabled: !win.expanded || active
            property real startAnchor: 0
            onActiveChanged: if (active) { startAnchor = bridge.anchor; openTimer.stop(); win.hoverOpen = false }
            onTranslationChanged: if (active) bridge.setAnchor(startAnchor + translation.y / win.height)
        }

        // ruhend: nur das Zeichen
        Glyph {
            anchors.centerIn: parent
            visible: opacity > 0
            opacity: !win.expanded && !win.peek && island.width < 60 ? 1 : 0
            Behavior on opacity { NumberAnimation { duration: 140 } }
        }

        // Vorschau: Zeichen + Text (+ Antwortblock)
        Item {
            id: peekBox
            anchors.fill: parent
            anchors.leftMargin: win.right ? 20 : 26
            anchors.rightMargin: win.right ? 26 : 20
            clip: true
            visible: opacity > 0
            opacity: win.peek ? 1 : 0
            Behavior on opacity { NumberAnimation { duration: 160 } }
            Item {   // Inhalt in Zielbreite, bündig an dem Rand, von dem die Insel wächst
                id: peekPane
                width: win.peekW - 46
                height: parent.height
                x: win.right ? peekBox.width - width : 0
                Glyph { id: peekGlyph; x: 0; y: peekCol.y + Math.min(peekCol.height, 22) / 2 - 10 }
                Column {
                    id: peekCol
                    x: 34
                    y: Math.max(19, (win.wantH - height) / 2)
                    width: parent.width - 34
                    spacing: 6
                    Row {
                        visible: win.yolo
                        spacing: 8
                        YoloPill { anchors.verticalCenter: parent.verticalCenter }
                        Text { text: "Schutzabfragen aus"; color: win.coral; font.family: win.face; font.pixelSize: 12 }
                    }
                    Text {
                        visible: win.waiting
                        text: "Wartet auf dich"
                        color: win.coral; font.family: win.face; font.pixelSize: 12; font.weight: Font.DemiBold
                    }
                    Text {   // Hinweis während der Karte, z. B. „Freigeben geht nur mit Strg+Alt+Enter“
                        visible: win.waiting && win.toastText.length > 0
                        width: parent.width
                        text: win.toastText
                        textFormat: Text.PlainText
                        color: win.text2; font.family: win.face; font.pixelSize: 12
                        wrapMode: Text.Wrap
                    }
                    // Antwort des Modells: groß, mint, bis zur halben Bildschirmhöhe, danach scrollbar
                    Item {
                        id: answerBox
                        objectName: "answerBox"
                        visible: win.answerShown
                        width: parent.width
                        height: visible ? Math.min(answerLabel.implicitHeight, win.height * 0.5) : 0
                        Flickable {
                            id: answerFlick
                            anchors.fill: parent
                            anchors.rightMargin: 22
                            contentWidth: width
                            contentHeight: answerLabel.implicitHeight
                            clip: true
                            interactive: contentHeight > height
                            boundsBehavior: Flickable.StopAtBounds
                            Text {
                                id: answerLabel
                                objectName: "answerLabel"
                                width: answerFlick.width
                                text: win.answerText
                                textFormat: Text.StyledText
                                color: win.mint
                                font.family: win.face
                                font.pixelSize: 18
                                font.weight: Font.Medium
                                lineHeight: 1.12
                                wrapMode: Text.Wrap
                                // scrollbare Antwort: die Flickable gibt den Klick nicht an die Insel weiter
                                TapHandler { enabled: answerFlick.interactive; onTapped: win.closeAnswer() }
                            }
                        }
                        Text {   // × (ein Klick irgendwo auf die Insel schließt die Antwort)
                            anchors.right: parent.right
                            anchors.top: parent.top
                            anchors.topMargin: 4
                            text: "\uE711"
                            font.family: win.icons
                            font.pixelSize: 11
                            color: win.text2
                        }
                    }
                    // Lesetext: Karte, Diktat, Aktion oder Hinweis. In ganzen Zeilen gekappt (kein halber Kopf);
                    // Diktat wächst bis etwa 60 % der Bildschirmhöhe, danach bleiben die neuesten Zeilen sichtbar.
                    Item {
                        id: peekClip
                        objectName: "peekClip"
                        visible: win.peekText.length > 0
                        width: parent.width
                        readonly property real lineH: peekLabel.lineCount > 0 ? peekLabel.implicitHeight / peekLabel.lineCount
                                                                              : peekLabel.font.pixelSize * 1.3
                        readonly property real room: win.dictText.length > 0 && !win.waiting
                                                     ? win.height * 0.6 - 38 - (answerBox.visible ? answerBox.height + 6 : 0)
                                                       - (vorschauLine.visible ? vorschauLine.height + 6 : 0)
                                                     : lineH * 6
                        height: Math.min(peekLabel.implicitHeight, Math.max(1, Math.floor(room / lineH)) * lineH)
                        clip: true
                        Text {
                            id: peekLabel
                            width: parent.width
                            anchors.bottom: parent.bottom
                            text: win.peekText
                            textFormat: Text.PlainText
                            color: win.hoertShown ? win.text2
                                 : !bridge.hasKey && win.toastText.length === 0 && win.dictText.length === 0 ? win.coral : win.text1
                            font.family: win.face
                            font.pixelSize: win.dictText.length > 0 ? 16 : 14
                            font.weight: win.dictText.length > 0 ? Font.Medium : Font.Normal
                            wrapMode: Text.Wrap
                            lineHeight: 1.12
                        }
                    }
                    Text {   // Vorlauf D: was Zuruf schon gefunden hat – ehrlich, ohne Titel, nie „erledigt“
                        id: vorschauLine
                        objectName: "vorschau"
                        visible: win.vorschauText.length > 0
                        width: parent.width
                        text: win.vorschauText
                        textFormat: Text.PlainText
                        color: win.text2
                        font.family: win.face
                        font.pixelSize: 12
                        elide: Text.ElideRight
                        maximumLineCount: 1
                    }
                    Row {   // Freigabe-Karte offen: welche Taste was tut
                        objectName: "peekKeys"
                        visible: win.waiting
                        spacing: 6
                        Keycap { label: bridge.approval.hotkey || "Strg+Alt+Enter"; anchors.verticalCenter: parent.verticalCenter }
                        Text { text: "freigeben"; color: win.text2; font.family: win.face; font.pixelSize: 12; anchors.verticalCenter: parent.verticalCenter }
                        Item { width: 4; height: 1 }
                        Keycap { label: "Esc"; anchors.verticalCenter: parent.verticalCenter }
                        Text { text: "abbrechen"; color: win.text2; font.family: win.face; font.pixelSize: 12; anchors.verticalCenter: parent.verticalCenter }
                    }
                }
            }
        }

        // offen: Gespräch
        Item {
            id: full
            anchors.fill: parent
            anchors.margins: 22
            anchors.leftMargin: win.right ? 22 : 26
            anchors.rightMargin: win.right ? 26 : 22
            clip: true
            visible: opacity > 0
            opacity: win.expanded ? 1 : 0
            Behavior on opacity { NumberAnimation { duration: 200; easing.type: Easing.OutCubic } }

            Item {   // Inhalt in Zielgröße (392 breit), bündig an dem Rand, von dem die Insel wächst
                id: pane
                width: 392 - 48
                height: win.lastOpenH - 44
                x: win.right ? full.width - width : 0

                Row {
                    id: head
                    width: parent.width
                    height: 30
                    spacing: 10
                    Glyph { anchors.verticalCenter: parent.verticalCenter }
                    Column {
                        anchors.verticalCenter: parent.verticalCenter
                        Row {
                            spacing: 8
                            Text { text: "Zuruf"; color: win.text1; font.family: win.face; font.pixelSize: 16; font.weight: Font.DemiBold }
                            YoloPill { visible: win.yolo; anchors.verticalCenter: parent.verticalCenter }
                        }
                        Row {
                            Text { text: bridge.status; color: win.text2; font.family: win.face; font.pixelSize: 12 }
                            Text {
                                visible: bridge.mode !== "sicher"
                                text: "  ·  " + (win.yolo ? "Schutzabfragen aus" : "Voller Zugriff")
                                color: win.yolo ? win.coral : win.text2
                                font.family: win.face; font.pixelSize: 12
                            }
                        }
                    }
                }
                Row {
                    anchors.right: parent.right
                    anchors.top: parent.top
                    spacing: 4
                    IconButton {
                        glyph: "\uE713"; tip: "Einstellungen"; active: win.settingsOpen
                        onClicked: { win.yoloAsk = false; win.settingsOpen = !win.settingsOpen }
                    }
                    IconButton { glyph: "\uE8AB"; tip: "Andere Seite"; onClicked: bridge.switchSide() }
                    IconButton { glyph: "\uE8D7"; tip: "OpenAI-Key aus Zwischenablage"; onClicked: bridge.saveKey() }
                }

                ListView {
                    id: list
                    anchors.top: head.bottom
                    anchors.topMargin: 16
                    anchors.bottom: live.top
                    anchors.bottomMargin: 10
                    width: parent.width
                    opacity: win.chatShown
                    visible: opacity > 0
                    clip: true
                    spacing: 10
                    model: conv
                    boundsBehavior: Flickable.StopAtBounds
                    onCountChanged: positionViewAtEnd()
                    delegate: Item {
                        required property string kind
                        required property string body
                        width: list.width
                        height: kind === "note" ? noteText.implicitHeight : bubble.height
                        readonly property bool mine: kind === "user" || kind === "steer"
                        Text {
                            id: noteText
                            visible: kind === "note"
                            width: parent.width
                            text: body
                            textFormat: Text.PlainText
                            color: win.text3
                            font.family: win.face
                            font.pixelSize: 12
                            wrapMode: Text.Wrap
                            horizontalAlignment: Text.AlignHCenter
                        }
                        Rectangle {
                            id: bubble
                            visible: kind !== "note"
                            readonly property real maxW: list.width * (parent.mine ? 0.82 : 1)
                            width: Math.min(maxW, msg.implicitWidth + (parent.mine ? 28 : 0))
                            height: msg.implicitHeight + (parent.mine ? 18 : 2)
                            anchors.right: parent.mine ? parent.right : undefined
                            radius: 15
                            color: parent.mine ? win.fill1 : "transparent"
                            border.width: kind === "steer" ? 1 : 0
                            border.color: "#2E4A42"
                            Text {
                                id: msg
                                objectName: "msg-" + kind
                                x: parent.parent.mine ? 14 : 0
                                y: parent.parent.mine ? 9 : 1
                                width: Math.min(implicitWidth, bubble.maxW - (parent.parent.mine ? 28 : 0))
                                text: body
                                // nur Text des Modells formatiert (panel.styled hat ihn sicher gemacht)
                                textFormat: kind === "agent" ? Text.StyledText : Text.PlainText
                                color: win.text1      // Nutzertext weiß
                                font.family: win.face
                                font.pixelSize: kind === "agent" ? 14 : 13.5
                                lineHeight: 1.14
                                wrapMode: Text.Wrap
                            }
                        }
                    }
                    Text {
                        anchors.centerIn: parent
                        visible: conv.count === 0
                        width: parent.width - 20
                        horizontalAlignment: Text.AlignHCenter
                        text: bridge.hasKey ? "Sag oder schreib, was passieren soll.\nZuruf findet App und Fenster selbst."
                                            : "Kopiere deinen OpenAI-Key und klicke oben auf den Schlüssel."
                        color: win.text3
                        font.family: win.face
                        font.pixelSize: 13
                        lineHeight: 1.25
                        wrapMode: Text.Wrap
                    }
                }

                // Live-Untertitel beim Sprechen: höchstens 3 ganze Zeilen, die neuesten bleiben sichtbar
                Item {
                    id: live
                    objectName: "live"
                    anchors.bottom: bar.top
                    anchors.bottomMargin: height > 0 ? 12 : 0
                    width: parent.width
                    readonly property real lineH: liveText.lineCount > 0 ? liveText.implicitHeight / liveText.lineCount : 17 * 1.4
                    height: win.dictText.length ? Math.min(liveText.implicitHeight, lineH * 3) : 0
                    opacity: win.chatShown
                    visible: opacity > 0
                    clip: true
                    Text {
                    id: liveText
                    width: parent.width
                    anchors.bottom: parent.bottom
                    text: win.dictText
                    textFormat: Text.PlainText
                    color: win.text1
                    font.family: win.face
                    font.pixelSize: 17
                    font.weight: Font.Medium
                    wrapMode: Text.Wrap
                    }
                }

                Rectangle {
                    id: bar
                    anchors.bottom: foot.top
                    anchors.bottomMargin: 10
                    width: parent.width
                    height: 48
                    radius: 24
                    color: win.fill1
                    opacity: win.chatShown
                    visible: opacity > 0
                    border.width: input.activeFocus ? 1 : 0
                    border.color: "#3A3A3F"
                    TextField {
                        id: input
                        anchors.left: parent.left
                        anchors.leftMargin: 18
                        anchors.right: micBtn.left
                        anchors.rightMargin: 8
                        anchors.verticalCenter: parent.verticalCenter
                        placeholderText: "Schreib Zuruf etwas …"
                        placeholderTextColor: win.text3
                        color: win.text1
                        font.family: win.face
                        font.pixelSize: 14
                        selectionColor: "#2D6B5A"
                        background: null
                        onAccepted: { if (text.trim().length && bridge.submit(text)) text = "" }
                        Keys.onEscapePressed: { if (bridge.busy) bridge.stop(); else { text = ""; focus = false; win.hoverOpen = false } }
                    }
                    Item {
                        id: micBtn
                        width: 36; height: 36
                        anchors.right: parent.right
                        anchors.rightMargin: 6
                        anchors.verticalCenter: parent.verticalCenter
                        Rectangle {
                            anchors.centerIn: parent
                            width: 36 + (bridge.listening ? bridge.level * 14 : 0)
                            height: width
                            radius: width / 2
                            color: win.mint
                            opacity: bridge.listening ? 0.22 : 0
                            Behavior on width { NumberAnimation { duration: 90 } }
                            Behavior on opacity { NumberAnimation { duration: 200 } }
                        }
                        Rectangle {
                            anchors.fill: parent
                            radius: 18
                            color: bridge.listening ? win.mint : (micHover.hovered ? "#2C2C2E" : "#262628")
                            Behavior on color { ColorAnimation { duration: 160 } }
                            Text {
                                anchors.centerIn: parent
                                text: "\uE720"
                                font.family: win.icons
                                font.pixelSize: 15
                                color: bridge.listening ? "#06231A" : win.text1
                            }
                        }
                        HoverHandler { id: micHover; cursorShape: Qt.PointingHandCursor }
                        TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: bridge.toggleListen() }
                    }
                }
                Item {
                    id: foot
                    anchors.bottom: parent.bottom
                    width: parent.width
                    height: 14
                    opacity: win.chatShown
                    visible: opacity > 0
                    Text {
                        text: "Strg+Alt  Zuhören   ·   Esc Esc  Stopp"
                        color: win.text3; font.family: win.face; font.pixelSize: 11
                    }
                    Text {
                        anchors.right: parent.right
                        text: bridge.model === "gemini-live" ? "Google separat" : bridge.cost
                        color: win.text3; font.family: win.face; font.pixelSize: 11
                    }
                }

                // Einstellungen: Schutzstufe, Agenten-Cursor, Freigabe-Tasten, Modell, Beenden.
                // Scrollbar (kleine Bildschirme). Auch während einer Aufgabe änderbar: gilt dann ab der nächsten
                // (strengere Schutzstufe sofort).
                Flickable {
                    id: settingsView
                    objectName: "settingsFlick"
                    anchors.top: head.bottom
                    anchors.topMargin: 18
                    anchors.bottom: parent.bottom
                    width: parent.width
                    contentWidth: width
                    contentHeight: settingsCol.implicitHeight
                    clip: true
                    interactive: contentHeight > height
                    boundsBehavior: Flickable.StopAtBounds
                    opacity: 1 - win.chatShown
                    visible: opacity > 0
                    enabled: win.settingsOpen

                    Column {
                        id: settingsCol
                        width: settingsView.width
                        spacing: 12

                        Text { text: "Schutz"; color: win.text2; font.family: win.face; font.pixelSize: 12; font.weight: Font.DemiBold }

                        Rectangle {
                            id: seg
                            width: parent.width
                            height: 36
                            radius: 18
                            color: win.fill1
                            readonly property var keys: ["sicher", "voll", "yolo"]
                            readonly property var names: ["Sicher", "Voller Zugriff", "YOLO"]
                            readonly property int sel: Math.max(0, keys.indexOf(bridge.mode))
                            readonly property real cell: (width - 6) / 3
                            Rectangle {
                                x: 3 + seg.sel * seg.cell
                                y: 3
                                width: seg.cell
                                height: 30
                                radius: 15
                                color: win.yolo ? win.coral : "#2E2E31"
                                Behavior on x { NumberAnimation { duration: 240; easing.type: Easing.OutCubic } }
                                Behavior on color { ColorAnimation { duration: 200 } }
                            }
                            Repeater {
                                model: 3
                                Item {
                                    required property int index
                                    readonly property bool on: seg.sel === index
                                    x: 3 + index * seg.cell
                                    y: 3
                                    width: seg.cell
                                    height: 30
                                    Text {
                                        anchors.centerIn: parent
                                        text: seg.names[parent.index]
                                        color: parent.on ? (parent.index === 2 ? "#1A0705" : win.text1)
                                                         : (parent.index === 2 && win.yoloAsk ? win.coral : win.text2)
                                        font.family: win.face
                                        font.pixelSize: 13
                                        font.weight: parent.on || (parent.index === 2 && win.yoloAsk) ? Font.DemiBold : Font.Normal
                                    }
                                    HoverHandler { cursorShape: Qt.PointingHandCursor }
                                    TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: win.pickMode(seg.keys[parent.index]) }
                                }
                            }
                        }

                        Text {
                            width: parent.width
                            text: bridge.mode === "yolo"
                                  ? "Zuruf sendet, löscht und kauft ohne Rückfrage. Nur Warnungen von OpenAI fragen noch. Esc Esc oder deine eigene Eingabe stoppt sofort."
                                  : bridge.mode === "voll"
                                  ? "Riskante Tasten wie Alt+F4 oder Win+R laufen ohne Rückfrage. Vor Senden, Löschen, Kaufen und Veröffentlichen fragt Zuruf weiter."
                                  : "Zuruf fragt vor Senden, Löschen, Kaufen und Veröffentlichen – und vor riskanten Tasten wie Alt+F4 oder Win+R."
                            color: win.yolo ? "#FFB3AA" : win.text2
                            font.family: win.face
                            font.pixelSize: 13
                            lineHeight: 1.18
                            wrapMode: Text.Wrap
                        }
                        Row {
                            objectName: "yoloUntil"
                            visible: win.yolo
                            spacing: 6
                            Text { text: "\uE823"; font.family: win.icons; font.pixelSize: 12; color: win.coral; anchors.verticalCenter: parent.verticalCenter }
                            Text { text: "Gilt bis zum Neustart."; color: win.coral; font.family: win.face; font.pixelSize: 12; font.weight: Font.DemiBold; anchors.verticalCenter: parent.verticalCenter }
                        }

                        // YOLO braucht eine zweite Bestätigung
                        Rectangle {
                            visible: win.yoloAsk
                            width: parent.width
                            height: askCol.implicitHeight + 28
                            radius: 16
                            color: Qt.rgba(1, 0.43, 0.37, 0.10)
                            border.width: 1
                            border.color: Qt.rgba(1, 0.43, 0.37, 0.55)
                            Column {
                                id: askCol
                                x: 14; y: 14
                                width: parent.width - 28
                                spacing: 10
                                Text { text: "YOLO einschalten?"; color: win.text1; font.family: win.face; font.pixelSize: 14; font.weight: Font.DemiBold }
                                Text {
                                    width: parent.width
                                    text: "Dann führt Zuruf auch unumkehrbare Aktionen ohne Rückfrage aus. Gilt bis zum Neustart."
                                    color: win.text2; font.family: win.face; font.pixelSize: 13; wrapMode: Text.Wrap
                                }
                                Row {
                                    spacing: 8
                                    PillButton { label: "Einschalten"; fill: win.coral; ink: "#1A0705"; onClicked: { win.yoloAsk = false; bridge.setMode("yolo") } }
                                    PillButton { label: "Abbrechen"; onClicked: win.yoloAsk = false }
                                }
                            }
                        }

                        Row {
                            spacing: 6
                            Keycap { label: "Strg+Alt+Enter" }
                            Text { text: "freigeben"; color: win.text2; font.family: win.face; font.pixelSize: 12; anchors.verticalCenter: parent.verticalCenter }
                            Item { width: 8; height: 1 }
                            Keycap { label: "Esc" }
                            Text { text: "abbrechen"; color: win.text2; font.family: win.face; font.pixelSize: 12; anchors.verticalCenter: parent.verticalCenter }
                        }

                        Rectangle { width: parent.width; height: 1; color: "#232326" }

                        Item {
                            width: parent.width
                            height: 38
                            Column {
                                anchors.verticalCenter: parent.verticalCenter
                                spacing: 2
                                Text { text: "Agenten-Cursor"; color: win.text1; font.family: win.face; font.pixelSize: 14 }
                                Text { text: "Zeigt, wohin Zuruf klickt."; color: win.text3; font.family: win.face; font.pixelSize: 12 }
                            }
                            Rectangle {
                                anchors.right: parent.right
                                anchors.verticalCenter: parent.verticalCenter
                                width: 40; height: 24; radius: 12
                                color: bridge.cursorOn ? win.mint : "#3A3A3F"
                                Behavior on color { ColorAnimation { duration: 160 } }
                                Rectangle {
                                    x: bridge.cursorOn ? 19 : 3
                                    anchors.verticalCenter: parent.verticalCenter
                                    width: 18; height: 18; radius: 9
                                    color: bridge.cursorOn ? "#06231A" : win.text1
                                    Behavior on x { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
                                }
                            }
                            HoverHandler { cursorShape: Qt.PointingHandCursor }
                            TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: bridge.setCursor(!bridge.cursorOn) }
                        }

                        Rectangle { width: parent.width; height: 1; color: "#232326" }

                        // Modell für die nächste Aufgabe (Schlüssel wie MODELS in openai_live.py)
                        Text { text: "Modell"; color: win.text2; font.family: win.face; font.pixelSize: 12; font.weight: Font.DemiBold }
                        Column {
                            objectName: "modelList"
                            width: parent.width
                            spacing: 2
                            Repeater {
                                model: [
                                    { key: "terra", name: "Terra", note: "OpenAI · schnell, ohne Denkzeit", cost: "1×" },
                                    { key: "gemini-live", name: "Gemini 4 Live", note: "Bild und Auftrag an Google", cost: "Beta" },
                                    { key: "terra-low", name: "Terra kurz", note: "Denkt kurz nach.", cost: "1×" },
                                    { key: "terra-standard", name: "Terra normal", note: "Langsamer, halber Preis.", cost: "½×" },
                                    { key: "sol", name: "Sol Ultrafast", note: "Schnellste Stufe, dreifacher Preis.", cost: "3×" },
                                    { key: "luna", name: "Luna", note: "Sehr günstig, ungetestet.", cost: "1/20×" }
                                ]
                                Rectangle {
                                    required property var modelData
                                    readonly property bool on: bridge.model === modelData.key
                                    width: parent.width
                                    height: 44
                                    radius: 12
                                    color: on ? win.fill1 : (hov.hovered ? Qt.rgba(1, 1, 1, 0.04) : "transparent")
                                    Rectangle {   // Auswahlpunkt
                                        x: 10
                                        anchors.verticalCenter: parent.verticalCenter
                                        width: 16; height: 16; radius: 8
                                        color: "transparent"
                                        border.width: parent.on ? 5 : 1.5
                                        border.color: parent.on ? win.mint : "#5A5A60"
                                    }
                                    Column {
                                        x: 36
                                        width: parent.width - 36 - 44
                                        anchors.verticalCenter: parent.verticalCenter
                                        spacing: 1
                                        Text { text: modelData.name; color: win.text1; font.family: win.face; font.pixelSize: 14
                                               font.weight: parent.parent.on ? Font.DemiBold : Font.Normal }
                                        Text { width: parent.width; text: modelData.note; color: win.text3; font.family: win.face
                                               font.pixelSize: 12; elide: Text.ElideRight }
                                    }
                                    Text {
                                        anchors.right: parent.right; anchors.rightMargin: 12
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: modelData.cost; color: win.text2; font.family: win.face; font.pixelSize: 12
                                    }
                                    HoverHandler { id: hov; cursorShape: Qt.PointingHandCursor }
                                    TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: bridge.setModel(modelData.key) }
                                }
                            }
                        }
                        Text {
                            width: parent.width
                            text: "Ab der nächsten Aufgabe. Preise relativ zu Terra. Google rechnet separat ab."
                            color: win.text3; font.family: win.face; font.pixelSize: 12; wrapMode: Text.Wrap
                        }

                        Rectangle { width: parent.width; height: 1; color: "#232326" }

                        PillButton {
                            objectName: "quitButton"
                            label: "Zuruf beenden"
                            onClicked: bridge.quit()
                        }
                    }
                }
            }
        }
    }

    function pickMode(m) {
        if (win.waiting) return               // Karte offen: Schutzstufe bleibt
        if (m === "yolo" && bridge.mode !== "yolo") { yoloAsk = true; return }
        yoloAsk = false
        bridge.setMode(m)
    }

    function closeAnswer() {
        answerTimer.stop()
        answerText = ""
    }

    // ---------- Bausteine ----------
    component IconButton: Item {
        id: ib
        property string glyph
        property string tip
        property bool active: false
        signal clicked()
        width: 30; height: 30
        Rectangle { anchors.fill: parent; radius: 15; color: ib.active ? "#2A2A2D" : ibHover.hovered ? "#1F1F22" : "transparent" }
        Text { anchors.centerIn: parent; text: ib.glyph; font.family: win.icons; font.pixelSize: 13; color: ib.active ? win.text1 : win.text2 }
        HoverHandler { id: ibHover; cursorShape: Qt.PointingHandCursor }
        TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: ib.clicked() }
        ToolTip.visible: ibHover.hovered
        ToolTip.delay: 500
        ToolTip.text: ib.tip
    }

    component YoloPill: Rectangle {
        height: 18
        width: yt.implicitWidth + 14
        radius: 9
        color: win.coral
        Text { id: yt; anchors.centerIn: parent; text: "YOLO"; color: "#1A0705"; font.family: win.face; font.pixelSize: 10; font.weight: Font.Bold; font.letterSpacing: 0.2 }
    }

    // gefüllter Blitz (dunkel auf coral), Grundgröße 10 × 12
    component Bolt: Shape {
        width: 10; height: 12
        preferredRendererType: Shape.CurveRenderer
        ShapePath {
            fillColor: "#1A0705"
            strokeColor: "transparent"
            PathSvg { path: "M 6.4 0 L 0.6 6.9 L 4.6 6.9 L 3.6 12 L 9.4 4.9 L 5.4 4.9 Z" }
        }
    }

    component PillButton: Rectangle {
        id: pb
        property string label
        property color fill: "#2A2A2D"
        property color ink: win.text1
        signal clicked()
        height: 32
        width: pbText.implicitWidth + 32
        radius: 16
        color: pbHover.hovered ? Qt.lighter(fill, 1.12) : fill
        Text { id: pbText; anchors.centerIn: parent; text: pb.label; color: pb.ink; font.family: win.face; font.pixelSize: 13; font.weight: Font.DemiBold }
        HoverHandler { id: pbHover; cursorShape: Qt.PointingHandCursor }
        TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: pb.clicked() }
    }

    component Keycap: Rectangle {
        property string label
        height: 22
        width: kt.implicitWidth + 14
        radius: 6
        color: win.fill1
        border.width: 1
        border.color: "#3A3A3F"
        Text { id: kt; anchors.centerIn: parent; text: parent.label; textFormat: Text.PlainText; color: win.text1; font.family: win.face; font.pixelSize: 11 }
    }

    // Zustandszeichen: Punkt (bereit), Balken nach Pegel (hört zu), Bogen (arbeitet), Punkt mint (neu/erledigt),
    // rot (Fehler), coral pulsierend (wartet auf Freigabe); YOLO: coral Scheibe mit Blitz (bereit groß, sonst als
    // Marke oben rechts). Animationen laufen nur, wenn das Zeichen sichtbar ist; im Leerlauf steht alles still.
    component Glyph: Item {
        id: gl
        width: 20; height: 20
        Rectangle {
            anchors.centerIn: parent
            visible: win.yolo && win.mode === "idle"
            width: 20; height: 20; radius: 10
            color: win.coral
            Bolt { anchors.centerIn: parent }
        }
        Rectangle {
            objectName: "yoloBadge"
            visible: win.yolo && win.mode !== "idle"
            x: 3.5; y: -18          // über dem Zeichen: am Rand nicht abgeschnitten, Wellen bleiben frei
            z: 2
            width: 13; height: 13; radius: 6.5
            color: win.coral
            border.width: 1.5
            border.color: win.ink
            Bolt { anchors.centerIn: parent; scale: 0.7 }
        }
        Rectangle {
            id: dot
            anchors.centerIn: parent
            visible: (win.mode === "idle" && !win.yolo) || win.mode === "news" || win.mode === "error" || win.mode === "wait"
            width: win.mode === "wait" ? 9 : 7; height: width; radius: width / 2
            color: win.mode === "news" ? win.mint : win.mode === "error" || win.mode === "wait" ? win.coral : "#5C5C62"
            SequentialAnimation {   // nur „wartet auf Freigabe“ pulsiert
                running: gl.visible && win.mode === "wait"
                loops: Animation.Infinite
                onRunningChanged: if (!running) dot.opacity = 1
                NumberAnimation { target: dot; property: "opacity"; to: 0.45; duration: 600; easing.type: Easing.InOutSine }
                NumberAnimation { target: dot; property: "opacity"; to: 1; duration: 600; easing.type: Easing.InOutSine }
            }
        }
        Row {
            anchors.centerIn: parent
            visible: win.mode === "listen"
            spacing: 2.5
            Repeater {
                model: 4
                Rectangle {
                    required property int index
                    width: 3
                    radius: 1.5
                    anchors.verticalCenter: parent.verticalCenter
                    color: win.mint
                    height: 4 + bridge.level * [9, 15, 12, 7][index]
                    Behavior on height { NumberAnimation { duration: 90 } }
                }
            }
        }
        Shape {
            anchors.centerIn: parent
            width: 18; height: 18
            visible: win.mode === "busy"
            preferredRendererType: Shape.CurveRenderer
            ShapePath {
                strokeColor: "#26302D"; strokeWidth: 2.2; fillColor: "transparent"
                PathAngleArc { centerX: 9; centerY: 9; radiusX: 7.5; radiusY: 7.5; startAngle: 0; sweepAngle: 360 }
            }
            ShapePath {
                strokeColor: win.mint; strokeWidth: 2.2; fillColor: "transparent"; capStyle: ShapePath.RoundCap
                PathAngleArc { centerX: 9; centerY: 9; radiusX: 7.5; radiusY: 7.5; startAngle: -90; sweepAngle: 110 }
            }
            RotationAnimator on rotation { from: 0; to: 360; duration: 900; loops: Animation.Infinite; running: gl.visible && win.mode === "busy" }
        }
    }

    // Umriss (rechte Seite; links wird gespiegelt): bündig am Rand, mit Notch-Schultern oben/unten.
    function outline(w, h, s) {
        if (w < 2 || h < 2) return ""
        const r = Math.max(1, Math.min(w, h / 2, 26))
        const t = s, b = s + h
        return "M " + w + " 0 Q " + w + " " + t + " " + (w - s) + " " + t +
               " L " + r + " " + t +
               " A " + r + " " + r + " 0 0 0 0 " + (t + r) +
               " L 0 " + (b - r) +
               " A " + r + " " + r + " 0 0 0 " + r + " " + b +
               " L " + (w - s) + " " + b +
               " Q " + w + " " + b + " " + w + " " + (b + s) + " Z"
    }
    function pushMask() {
        // Nicht pro Bild: bei Zustands- oder Größenwechsel die Vereinigung aus jetziger und Zielgröße,
        // nach dem Ende der Animation die Zielgröße. Arbeitet Zuruf, gehen Klicks ohnehin durch:
        // dann Platz für den Lichtschein lassen.
        const m = (bridge.busy || glow.visible) ? 34 : 6
        const w = Math.max(island.width, wantW)
        const top = Math.min(island.y, topY)
        const bottom = Math.max(island.y + island.height, topY + wantH)
        const x = right ? width - w : 0
        bridge.setMask(x - m, top - shoulder - m, w + 2 * m, bottom - top + 2 * shoulder + 2 * m)
    }
}
