# Zuruf für Windows

Du kannst schon beim Sprechen sehen, wie Zuruf ein Fenster sucht oder dorthin wechselt. Sagst du „Ach nein …“, kann Zuruf den nächsten Schritt ändern. Eine bereits ausgeführte Aktion wird nicht rückgängig gemacht.

**Zuruf ist ein unabhängiges Open-Source-Projekt und eine experimentelle Alternative zu [OpenAI Skydive](https://openai.com/index/meet-skydive/).** Kein Produkt von OpenAI. Der [Trailer](media/launch.mp4) ist eine Animation, kein Live-Mitschnitt.

## So startest du

1. [Voraussetzungen und Build-Befehle](README.md#build-and-test) durchgehen. Für die Offline-Tests brauchst du weder API-Key noch Mikrofon.
2. Erst die [Hinweise zu Daten und Risiken](SECURITY.md) lesen. Nimm zum Ausprobieren ein separates Windows-Testkonto ohne private Daten. Starte **Zuruf.cmd** und bewege die Maus über die schwarze Insel am Bildschirmrand.
3. OpenAI-API-Key kopieren, auf das Schlüsselsymbol klicken. Danach Zwischenablage samt Verlauf leeren. Der Schlüssel liegt unter **Zuruf/OpenAI** in der Windows-Anmeldeinformationsverwaltung.
4. Tippe deine Aufgabe oder drücke kurz **Strg + linke Alt-Taste** zusammen. Noch einmal schaltet das Mikrofon aus. **Eine laufende Aufgabe geht dabei weiter.**
5. **Esc Esc** stoppt. Bei einer Freigabekarte: **Esc** lehnt ab, **Strg + Alt + Enter** bestätigt. Lass den Schutzmodus **Sicher** aktiv.

Unter **Zahnrad → Modell** wählst du z. B. Terra oder Gemini 4 Live (Beta). Für Google zusätzlich eine generische Windows-Anmeldeinformation **Zuruf/Google** mit beliebigem Benutzernamen und dem API-Key als Passwort anlegen. Auch im Google-Modus benötigt die Oberfläche den OpenAI-Key. Sprache wird über OpenAI transkribiert. API-Nutzung kostet Geld, es gibt kein eingebautes Ausgabenlimit.

Bildschirmfotos, Fensterinformationen, Aufgaben und je nach Modus Sprache können an Anbieter gehen. Zuruf speichert den Tagesverlauf als Text in `%LOCALAPPDATA%\Zuruf\sitzungen`. Logdateien unter `build\live` können private Daten enthalten. Nicht öffentlich teilen.

**Mitmachen:** [Erfinde einen Satz, der Zuruf aus dem Takt bringt.](CONTRIBUTING.md) Deutsch und Englisch sind willkommen.
