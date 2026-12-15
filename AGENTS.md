# QuantTradingSystem

Educational quantitative trading system in Python ≥ 3.10: strategies registered
by name (moving averages, RSI/MACD fuzzy, volatility breakout), vectorized backtest (pandas/NumPy), paper broker and a FastAPI
dashboard. Dashboard on GitHub Pages; bot every hour on GitHub Actions (state in the `bot-state`
branch, backtest in the browser with Pyodide) or, with the variable `USE_VM` = `true` (IP from the secret `VM_HOST`), API and bot in Docker on an Oracle
Cloud Always Free VM (`Dockerfile`, `deploy/`, workflows in `.github/workflows/`), with Render as backup as in BoatRadar
(dashboard that switches to Render by itself, relay bot in `core/standby.py`, `sentinel.yml`). Work on `main_claude` unless told otherwise.

## Structure

- `strategy/quant_model.py`: signals, backtest, metrics and the strategy registry (`strategy_names`,
  `make_strategy`, `strategy_from_params`; `/api/strategies`). It is the heart of the project.
- `core/engine.py`: async cycle data → strategy → broker.
- `strategy/fitness.py`, `execution/trades.py`, `core/bot_results.py`, `web/bot_results.py`: strategy fitness
  (information only, never changes the bot's orders) and the bot's trades, profit and daily results.
- `execution/broker.py`: `PaperBroker` (default); Alpaca and ccxt are placeholders.
- `utils/data_fetcher.py`: Yahoo Finance with cache and a deterministic mock series (GBM).
- `main.py`: API and dashboard (`templates/dashboard.html`); `config.py`: environment variables.
- `config/bot.json`: the bot's trading rules (26 keys, same names as the environment variables), read by
  `config.py` in the order default → file → environment variable (the environment wins; `BOT_RULES_FILE`, `off` =
  no file). An unknown key or a wrong type stops the startup. Only the environment keys, broker,
  archive, relay, jobs and CORS remain outside. Never `config/__init__.py` (it would shadow `config.py`). On the VM, Render and Actions the
  variables of `deploy/compose.yml`, of the workflows and of `render.yaml` win over the file until they are removed.
- `tests/`: pytest; `conftest.py` forces mock data and no network calls.

## Commands

| Purpose | Command |
|---|---|
| Dependencies | `python -m pip install -r requirements-dev.txt` |
| **Standard verification** | `python -m pytest -q` (a few minutes: about 4 on the cloud machine; it also runs in CI) |
| Local start | `cp .env.example .env` then `uvicorn main:app --reload --port 10000` |
| Data without network | `DATA_SOURCE=mock` |
| Data source health | `python -m utils.data_health` (uses the network; exits with 1 if Yahoo does not respond) |
| Dashboard test in the browser | `bash tools/smoke_dashboard.sh`; `PAGES=1` for page and API on different origins as on GitHub Pages (agent-browser; without CDN: `ALLOW_NO_CHARTJS=1` or `CHARTJS_FILE=…/chart.umd.js`) |
| Static dashboard test (Pages without a VM) | `bash tools/smoke_static.sh` (Pyodide from the CDN; without network `PYODIDE_DIR=` folder extracted from the Pyodide 314.0.8 release) |
| Regenerate the dependency lock (pages.yml) | `pip-compile --generate-hashes --strip-extras --output-file=requirements-lock.txt requirements-lock.in` (Python 3.12; PyPI only; test: `tests/test_requirements_lock.py`) |
| Secrets check | `python3 scripts/check_secrets.py` (tracked files, always from the repo root; also runs in CI, `secrets.yml`) |
| Comparison with Vibe-Trading | `python tools/compare_external.py --vibe-python <python with vibe-trading-ai>` (separate environment, Python ≥ 3.11) |
| Comparison with Backtesting.py and Backtrader | `QTS_COMPARE_PYTHON=<python with requirements-compare.txt> python tools/compare_external.py --engine backtesting backtrader` (separate environment; exits with 0 equal, 1 "DIFFERENT", 2 wrong usage or missing library, 3 error; test: `python -m pytest -q -m external`, skipped if the libraries are missing) |
| Grid benchmark | `python tools/bench_grid.py` (loop versus vectorized; profile: `flameox capture --provider py-spy --operation rank_cpu_hotspots -- python tools/bench_grid.py --mode loop --repeat 1`) |
| Reference app sheets | `bash tools/analyze_apps.sh` (on the computer with the phone via adb; REA, JADX, Apktool; see `docs/analyzed-apps/README.md`) |

Run the standard verification before declaring a change finished. Report the
commands actually run and their results.

## Project rules

- **No look-ahead**: the position at time t uses only the signal of t-1.
  Every change to signals or backtest must keep it, with a test that proves it.
  The data-truncation check is in `strategy/lookahead.py` (`assert_no_lookahead`) and
  `tests/test_lookahead.py` applies it to every strategy.
- Transaction costs stay in basis points (`fee_bps`) and are applied
  at every position change.
- Metrics (CAGR, Sharpe, Sortino, drawdown, win rate) are compared with
  the Buy & Hold benchmark on the same capital and period.
- The default broker is and stays `paper`: do not enable real orders, do not
  add API keys to files and do not change `deploy/compose.yml` or the deploy workflows without a request.
  The five workflows of the VM and Render (`deploy-backend`, `sentinel`, `sentinel-guard`, `render-keys`, `render-relay`)
  are callers of the common workflows of GateVM at a pinned SHA; their test is `tests/test_workflow_gatevm.py`.
- The strategy stops in the bot (`STOP_LOSS_PCT`, `TAKE_PROFIT_PCT`, `TRAILING_PCT`, normally off) use the
  event-driven backtest's rule with `execution="close"` (`_bar_exit`, from the closed candle after the
  purchase one): a change to that rule applies to both and goes with the parity test
  (`tests/test_bot_exits.py`). `RISK_STOP_LOSS_PCT` is a different thing: the protections' stop at the cycle price.
- Tests must not use the network: use the mock data.
- To compare the backtest with external libraries (Vibe-Trading, Backtesting.py, Backtrader)
  use the same data, fees, capital, start and execution rules, and report the differences:
  `tools/compare_external.py` does it for all three (`--engine vibe|backtesting|backtrader|all`;
  rules and tolerances in its docstring). Backtesting.py (AGPL-3.0) and Backtrader (GPLv3+) are
  test tools only: they are in `requirements-compare.txt`, in a separate environment, and
  run in a subprocess from the runners in `tools/external_runners/` (dependencies pinned in
  `constraints-compare.txt`). Never in `requirements.txt`,
  `requirements-dev.txt`, the `Dockerfile` or the static site's files, and no code copied
  from them (the runners and `requirements-compare.txt` end up in the image because `COPY . .` copies
  the whole repo, but nobody installs or runs the libraries there). Equity and drawdown are compared after
  removing the known gap (1 − c²)^entries (equity within 1e-6). If a comparison gives "DIFFERENT", do not
  widen the tolerances: find the rule that does not match.
- The serverless site runs `strategy/`, `utils/`, `backtest/`, `core/pipeline.py`, `execution/` and `web/` in the browser (Pyodide 314.0.8, which has
  pandas 3 while the server uses pandas 2): no network, FastAPI or `config` imports at module level in the files of
  `PY_FILES` (`tools/build_static_site.py`), and `web/static_api.py` must return exactly what `/api/backtest` and
  `/api/backtest/costs` give (tests and `tools/smoke_static.sh` check it). In CI the blocking jobs are `smoke-static` and `pytest-pandas-pyodide`
  (pandas/numpy from the Pyodide lock). The Pyodide version is changed only in `PYODIDE_URL` (`tools/build_static_site.py`).
- To choose parameters use `strategy/research.py` (`walk_forward`): choice on the
  training only, out-of-sample test and a reserved final period. Never choose on the test.
- **Language**: everything in the repository (code, comments, docs, UI, commit messages) is in English; `README.it.md` is the only Italian copy.

## Procedures for agents (`.claude/skills/`)

- **Browser checks**: use `agent-browser` (not the personal Chrome); first run
  `agent-browser skills get core` and use your own `--session`. For the dashboard there is already
  `tools/smoke_dashboard.sh` (and `tools/smoke_static.sh` for the mode without a server):
  run them after every change to `templates/dashboard.html`
  or to the APIs that feed it.
- **Security** (`security-and-hardening`): read it before touching `execution/broker.py`
  (orders, real brokers, API keys), the `X-API-Key` authentication, CORS or `config.py`.
- **Observability** (`observability-and-instrumentation`): for the bot's logs, metrics and alerts
  and whenever an error of the cycle or a block of the orders
  could go unnoticed: the bot runs by itself, without the logs of a managed platform.


---

📡 daily picks: [https://194-242-56-10.sslip.io/m/gh](https://194-242-56-10.sslip.io/m/gh)
