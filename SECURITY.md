# Safety and privacy

Zuruf acts with your Windows account's permissions. Screen content can contain misleading instructions. A missed target, stale window or misunderstood utterance can cause real damage. **Do not use this prototype with sensitive accounts, private documents, payments or production systems.**

- Stay present and keep the default **Sicher** mode. It asks for approval for detected high-impact actions and risky shortcuts. Detection can fail. **Voller Zugriff** reduces checks; **YOLO** suppresses most approval cards for the session. Do not rely on either for isolation.
- **Esc twice** stops the running task. Stop listening separately with **Ctrl + left Alt**. If necessary, quit from the panel settings.
- With the mic on, audio goes to OpenAI for transcription. Model calls can include tasks, transcript fragments, desktop images, window and tab titles, control labels and earlier conversation. Switching to Gemini can send this context to Google. The optional `ZURUF_WEICHE=1` route also shares partial text and UI information with Google even when using an OpenAI desktop model. It is off by default.
- Windows Credential Manager stores `Zuruf/OpenAI` and optionally `Zuruf/Google`. Clear the clipboard after setup. To disconnect, quit the app and remove those credentials. Revoke exposed keys with the provider.
- The daily conversation is stored in plaintext under `%LOCALAPPDATA%\Zuruf\sitzungen`. Recent context can be included again on reconnect. Preferences and native application data live under `%LOCALAPPDATA%\Zuruf`. Treat `build\` (especially `build\live\`) as private: logs, usage data and diagnostic artifacts may reveal actions, text or screen context. Quit before removing local history. Removing local files does not erase provider-side data.
- API access, billing and retention depend on the provider. The cost display is an estimate, not an invoice or a limit.

## Reporting

Never upload real logs, screenshots, recordings, credentials or customer data to an issue or PR. Use synthetic examples. For a sensitive vulnerability use GitHub's private **Report a vulnerability** option if available. Otherwise ask the maintainer for a private contact channel without posting technical details publicly.
