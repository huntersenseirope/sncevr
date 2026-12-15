---
name: rea
description: Analyses Android apps from their APKs with REA (morluto/rea) directly from the chat - manifest, permissions, components, signature, resources, libraries, Flutter, classes - and, with the phone connected, pulls the APKs via adb. Use it when the user sends or points to an APK (.apk, .apks, .xapk, .apkm), asks to use REA, to study a reference app from its APK, to take an app from the phone or to fill in the sheets of the analysed apps.
---

# REA from the chat

The user does everything from the chat: they give you the APKs (or the connected phone) and you run every
command, without asking them to launch anything. Cost: €0 (REA, JADX, Apktool and adb are free).

## 1. Prepare REA

- **Claude Code in the cloud**: the SessionStart hook has already started the installation in the background.
  Before the first analysis: `bash .claude/rea/install.sh --wait`.
- **Claude Code on Linux or macOS**: `bash .claude/rea/install.sh` (once per machine).
- **Claude Code or Claude Desktop on the Windows PC**: if `node .claude/rea/check.mjs` says JADX
  is missing, run `powershell -ExecutionPolicy Bypass -File .claude\rea\install-windows.ps1 -NoPrompt`
  (once per PC; it registers REA in Claude Desktop too) and ask the user to restart Claude.
- **Claude chat with a Linux computer but without Claude Code** (no MCP server): clone the repo,
  `bash .claude/rea/install.sh`, then use the terminal commands of point 3.
- Check: `node .claude/rea/check.mjs [file.apk]` (MCP server, tools, and with an APK
  a real analysis). If it fails, report the error to the user instead of working around it.

The tools live in `~/.cache/rea-tools` (Windows: `%LOCALAPPDATA%\rea`), shared by all
the repos; nothing is written in the repo.

## 2. Find the APKs

- Attachments in the chat: `/mnt/user-data/uploads/` or the path the user gives.
- Folder on the PC: the one the user says.
- Phone via USB (USB debugging on, adb installed): `list_adb_devices`, `resolve_adb_packages`
  (search by name), `pull_adb_package` (copies the whole APK with the SHA-256).
- `.xapk`, `.apkm`, `.apks` are ZIPs: extract and analyse the `base.apk` (the language or
  density splits are usually not needed). An encrypted `.apkm` cannot be opened: tell the user.
- Copy the APKs **outside the repo** (e.g. `~/apk/<app>/`): they must never be committed.

## 3. Analyse

With the `rea` MCP server (declared in `.mcp.json`, active in `.claude/settings.json`) call the
tools directly. Without MCP use the same commands from the terminal, with hyphens:
`node .claude/rea/rea.mjs <command> ...` (in the cloud also `rea <command> ...`).

| What you need | MCP tool | From the terminal |
|---|---|---|
| Package, version, SDK, permissions, components | `inspect_android_package` (`detail: "summary"`) | `inspect-android-package app.apk --detail summary --evidence_output out.json` |
| Signature and certificate | `inspect_apk_signature` | `inspect-apk-signature app.apk` |
| Readable manifest, strings, resources | `decode_android_resources` | `decode-android-resources app.apk` |
| Flutter app? Engine version | `identify_flutter_build` | `identify-flutter-build app.apk` |
| Classes and libraries (map, weather, ML SDKs…) | `search_android_classes` (empty query = inventory) | `search-android-classes app.apk <text>` |
| A class or a method | `inspect_android_class`, `inspect_android_method` | `inspect-android-class`, `inspect-android-method` |
| Who calls what | `trace_android_references` | `trace-android-references` |
| Content of the archive | `inspect_artifact` | `inspect-artifact app.apk` |

- `--evidence_output` never overwrites: use a new file outside the repo.
- The full answers are long: prefer `detail: "summary"` and read only what you need.
- If a tool answers that JADX or Apktool are missing, go back to point 1.

## 4. Rules

- Static analysis to understand functions and interoperability, never to bypass protections, licences or
  services (see REA's DISCLAIMER). Analyse only APKs that the user gives you or that are on their phone.
- Only declarations (libraries, permissions, components, domains) and counts go in the repo, with
  the app's version, the date and the engine used. No code, text or image copied from the app.
- Do not write as tried on the phone what the user did not see happen.
- Commit according to AGENTS.md (author, possible `[skip ci]`), push on the working branch (`main_claude`).

## 5. In this repo

- Trading apps: TradingView `com.tradingview.tradingviewapp`,
  BTS – Backtest Strategy `com.backtest`, TradeTracer `ai.tradetracer.app`, Replay Trader
  `nl.buqe.chartreplay`. Table and rules in `docs/analyzed-apps/README.md`.
- With the phone connected `bash tools/analyze_apps.sh [app]` (uses `rea` from the PATH). With the APKs
  given in the chat use the MCP tools and write `docs/analyzed-apps/<app>.md` in the same format;
  update the «Sheet» column.
