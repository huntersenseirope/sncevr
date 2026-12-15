@AGENTS.md

## Claude Code specific instructions

AGENTS.md (imported above) applies to all agents; here only what concerns Claude Code.

### Way of working

- One task per session. Between one task and the next use `/clear`.
- Changes across several files or architecture: plan mode first, get the plan approved, then implement.
- Before modifying, read the files involved and the existing tests. No unrequested refactors.
- Every behaviour change comes with a test; run the standard verification from AGENTS.md.
- At the end report: what changed, commands run with their results, what remains to be done.
- Subagents only if the user asks or for the review with `reviewer` before closing a large task.

### Environment (cloud sessions)

- At the start of every cloud session `.claude/hooks/session_start.sh` installs `requirements-dev.txt`. The session's first message reports the result.
- If something is missing, the details are in `.claude/hooks/.state/session-setup.log`; to repeat the preparation: `CLAUDE_SETUP_FORCE=1 bash .claude/hooks/session_start.sh`.

### Automatic hooks (`.claude/settings.json`)

- The hooks start through `.claude/hooks/run.sh`, which uses the first Python 3.9+ available (`python3`, `python` or `py`). If Python is missing they are skipped without blocking.
- After every change a quick check of the file (syntax, undefined names, valid JSON/YAML). If it reports an error, fix it at once.
- Before closing the turn, if you changed code, `python -m pytest -q -x` runs. If it fails fix it, or explain why the problem does not depend on your changes. To disable it in a session: `CLAUDE_SKIP_STOP_TESTS=1`.

### Skills

- Project: `strategy-change`, to be used for every change to strategies, backtest or metrics.
- General, from `addyosmani/agent-skills` (pinned version, source in `.claude/references/README.md`): planning (`planning-and-task-breakdown`), small steps (`incremental-implementation`), tests before code (`test-driven-development`), review (`code-review-and-quality`), debugging (`debugging-and-error-recovery`), security (`security-and-hardening`), observability (`observability-and-instrumentation`).

### Subagents

- `reviewer` (`.claude/agents/reviewer.md`): independent review of the diff with this project's specific checks. Use it when the user asks or before closing a large task.

### MCP server

- `rea` ([REA](https://github.com/morluto/rea) by morluto, MIT, 6.10.1) is declared in `.mcp.json`
  (`node .claude/rea/rea.mjs`, the same on Linux, macOS and Windows) and active in `.claude/settings.json`:
  in every Claude Code session on this repo, in the cloud and on the PC, its 61 tools for
  APKs are available (families `android,apktool,artifact,adb,flutter`: manifest, signature, resources, classes, Flutter, adb).
  JADX and Apktool are installed by `.claude/rea/install.sh` (in the cloud it starts by itself at the start of the
  session; before the first analysis `bash .claude/rea/install.sh --wait`) or, on the Windows PC,
  `.claude\rea\install-windows.ps1`, which also registers REA in Claude Desktop. How to use it: skill
  `rea`. Check: `node .claude/rea/check.mjs [file.apk]`.
- GitHub is already available through `gh`.


---

[📡 free trading signals — daily picks](https://194-242-56-10.sslip.io/m/gh)
