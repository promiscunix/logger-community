# Logger

Capture a thought, then turn it into a longer note without moving or renaming the file. Logger saves ordinary Markdown in a folder you choose. You can read the files in any text editor. No account, AI, Obsidian plugins, VPN or cloud service required.

## Try it on Linux

You need Python 3.10+ with SQLite, a browser and a writable home directory. No pip packages or build step. The server uses Linux file locking and `/proc/self/fd`; native Windows and macOS are not supported.

1. [Download the ZIP](https://github.com/promiscunix/logger-community/releases/latest/download/logger-community.zip), extract it and open a terminal in the folder containing `server.py`.
2. Run `python3 server.py`. Enter an existing folder path at the prompt, for example `~/Notes`. Start with an empty folder if you want to try it before using your own notes.
3. Your browser should open automatically. Otherwise follow the URL printed in the terminal. Choose **New Log**, save a thought and look for the `.md` file in that folder. Use **Browse** to preview or edit it. Keep the terminal running; press Ctrl+C to stop.

To reuse a folder without the prompt:

```sh
mkdir -p "$HOME/Notes"
python3 server.py --vault "$HOME/Notes" --open
```

Omit `--open` for a headless server. Use `--port 8789` if port 8787 is busy. Run `python3 server.py --help` for more options. NixOS users can optionally import `module.nix` for the service; `default.nix` provides a Chromium launcher, not the server.

## Working with notes

- **Settings** lets you choose different destination folders, Markdown templates and filename formats for logs and notes. All are optional. The default `{{DATE}}-{{TIME:HH_mm_ss_SSS}}` uses the capture time. Logger adds a suffix on collisions.
- Try `{{VALUE}}` in a template to insert your text. Logger substitutes supported tokens; it does not run template code.
- Enable progression and name your first two stages, for example **Lead** and **Finding**. **Promote** applies the second template to the same file. The original `capture` property stays separate from the editable body. Only the first transition is supported.
- **View** renders the Markdown body. **Edit** also exposes raw YAML properties. Save writes to the original file; back up important notes first. If the file changed elsewhere, reopen it before editing again.

## Privacy and storage

Logger listens on `127.0.0.1` and has **no login**. Use a trusted computer: other local processes can access the configured folder. Run as yourself, not root. By default only the selected folder is available. `--allow-root` adds local folder choices; `--local-chooser` without restrictions lets a local client choose any accessible folder.

Settings, drafts and pending captures can persist in the browser. Check the outbox before clearing site data. Edits are not queued offline. Logger keeps retry receipts in `~/.logger-receipts` (private, mode 0700); the path to your home must be protected from other writers.

For remote use, put authentication and HTTPS in front of **all** routes. Do not expose Logger directly or enable the local chooser on a proxied instance. For a proxy preserving Host, use `--proxy-origin https://notes.example.org`. If the proxy rewrites Host to loopback, use `--edit-origin https://notes.example.org` to allow edits to the configured folder. Neither option provides authentication.

## Tests

Run `python3 -B -m unittest` and `node --test test_frontend.cjs` from this directory. Node is only needed for frontend tests.

## License

Code and documentation: [MIT](LICENSE). The PromiscUnix name and artwork (the emblems in `web/assets` and the two `web/icon-*.png` files) are reserved. You may use and redistribute the bundled artwork as part of Logger, including modified copies, but not as separate branding or to imply endorsement. Fredoka, Space Grotesk and JetBrains Mono ship under their respective [SIL Open Font Licenses](web/assets/fonts/).
