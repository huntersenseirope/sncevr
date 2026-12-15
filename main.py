"""
main.py
=======
Entry point of QuantTradingSystem.

Starts a FastAPI server that exposes:
    GET  /                    -> web dashboard (bot status, signals, backtest, logs)
    GET  /health              -> health check (used by the deploy and by Docker)
    GET  /config.js           -> API address for the dashboard (empty: same server)
    GET  /api/status          -> bot status, last signal, account, strategy fitness (information only)
    POST /api/bot/start       -> starts the trading loop         (protected)
    POST /api/bot/stop        -> stops the trading loop          (protected)
    POST /api/bot/run-once    -> runs a single cycle             (protected; Idempotency-Key optional)
    POST /api/bot/flatten     -> sells the position, stops the bot, kill_switch (protected; Idempotency-Key optional)
    POST /api/bot/resume      -> clears the kill_switch, does not restart the bot (protected)
    POST /api/bot/unblock     -> removes a symbol from uncertain_symbols (?symbol=, protected)
    GET  /api/signals         -> history of the signals generated
    GET  /api/bot/equity      -> the bot account's equity curve, one row per cycle (limit=)
    GET  /api/bot/equity/monthly -> months of the bot's paper account, Buy & Hold and whole-month averages (reserve)
    GET  /api/trades          -> the bot's trades (round trips), newest first (limit=, offset=)
    GET  /api/profit          -> the bot's profit, fees, Buy & Hold and trade statistics
    GET  /api/daily           -> the bot's daily results (days=)
    GET  /api/backtest        -> strategy backtest (no parameters: the bot's configuration;
                                 engine=events: event-driven backtest with the PaperBroker)
    GET  /api/backtest/costs  -> same backtest with fees ×1/×2/×3 and slippage 0/5 bps
    GET  /api/backtest/holdout       -> parameters chosen on the training set, checked on the test set (503 if busy)
    GET  /api/backtest/monte-carlo   -> closed trades shuffled or resampled, bands     (503 if busy)
    GET  /api/backtest/signal-study  -> return 1/5/20 bars after each entry            (503 if busy)
    GET  /api/backtest/grid          -> in-sample SMA grid (≤ 400 cells) and Buy & Hold (503 if busy)
    GET  /api/backtest/multi         -> same backtest on 1–6 symbols, with Buy & Hold and average (503 if busy)
    GET  /api/backtest/gap-study     -> opening gaps (thresholds 2, 4, 6 %): open → close, interval=1d only
                                 (503 if busy)
    GET  /api/backtest/fitness-study -> the fitness rule applied day by day to the backtest, with the pause
                                 simulated (503 if busy)
                                 dataset=<fingerprint> (backtest, costs and studies except multi): same data as an
                                 earlier run, without downloading it; 404 if no longer available
    POST /api/jobs?kind=…     -> background calculation (same parameters as the GET), 202 with the id
    GET  /api/jobs/{id}       -> status, progress, error or result (JSON identical to the GET)
    POST /api/jobs/{id}/cancel -> cancels the calculation (stops the child process; the data download finishes first)
    GET  /api/jobs/stats      -> jobs enabled, runner, running and queued (no id)
    GET  /api/logs            -> latest application logs
    GET  /api/data-health     -> origin and age of the data (503 if fallback mock or stale)
    GET  /docs                -> interactive OpenAPI documentation (Swagger)

The "protected" endpoints require the `X-API-Key` header if the environment
variable CONTROL_API_KEY is set (strongly recommended in production,
since the service is publicly reachable).

The dashboard can also live on GitHub Pages: CORS_ORIGINS lists the origins
authorized to call the API from the browser.

Local start:
    uvicorn main:app --reload --port 10000
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import secrets
import time
from dataclasses import replace
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response

from config import settings
from core.engine import CycleBusy, TradingEngine
from core.standby import StandbyOptions, StandbyRelay
from core.telegram_bot import TelegramBot, TelegramClient   # outside PY_FILES (uses the network)
from strategy.quant_model import (
    DEFAULT_STRATEGY,
    resolve_position_size,
    strategy_from_params,
)
from utils.data_fetcher import (
    BACKTEST_INTERVALS,
    BACKTEST_PERIODS,
    backtest_bars_per_year,
    check_bar_count,
    max_period,
    resolve_backtest_range,
)
from utils.dataset_store import DatasetStore
from utils.logger import get_logger, memory_handler, setup_logging
from web.jobs import error_for
from web.report import (
    LENS_EMPTY_REASON,
    LENS_ERROR_CHARS,
    LENS_FETCH_REASON,
    LENS_INCOMPLETE_REASON,
    LENS_MOCK_REASON,
    DatasetUnavailableError,
    LensSpec,
    backtest_response,
    check_dataset,
    check_lens_request,
    dataset_sha256,
    lens_frame,
    lens_levels,
    lens_spec as make_lens_spec,
    parse_dataset,
    rating_daily_spec,
    parse_strategy_query,
    strategies_response,
)

__version__ = "1.0.0"

setup_logging(settings.log_level)
logger = get_logger("quant.main")

engine = TradingEngine(settings)


def make_relay(cfg, eng) -> StandbyRelay | None:
    """
    Relay only on the backup server: STANDBY_PRIMARY_URL set and bot not started at startup.
    The order gate (`eng.order_gate = relay.gate`) is wired by the lifespan, not by this function:
    so a relay that was created and never started (the tests do this with main.engine) does not touch the engine.
    """
    if not cfg.standby_primary_url:
        if cfg.render and not cfg.auto_start_bot:
            logger.warning("Backup server (Render) without STANDBY_PRIMARY_URL and with AUTO_START_BOT=false: "
                           "if the VM stops, the bot will not start here. Re-run the \"Bot relay on "
                           "Render\" workflow.")
        return None
    if cfg.auto_start_bot:
        logger.error("STANDBY_PRIMARY_URL ignored: with AUTO_START_BOT=true the bot already always runs here")
        return None
    opts = StandbyOptions.from_values(cfg.standby_check_seconds, cfg.standby_down_seconds, cfg.standby_up_seconds)
    return StandbyRelay(cfg.standby_primary_url, eng, opts)


relay = make_relay(settings, engine)


def make_telegram(cfg, eng, rel) -> TelegramBot | None:
    """
    Telegram channel of the approval: only with TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID, which stay in the
    environment variables (never in logs, messages or APIs). It connects `eng.notify`. The polling is started by the
    lifespan and only by the active bot (VM, or Render after taking over the relay).
    """
    if not (cfg.telegram_bot_token and cfg.telegram_chat_id):
        if cfg.bot_mode == "approval":
            logger.error("BOT_MODE=approval without TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID: no new strategy order "
                         "until Telegram is configured (protections and exits stay active)")
        elif cfg.telegram_bot_token or cfg.telegram_chat_id:
            logger.warning("Telegram not active: TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are needed together")
        return None
    tg = TelegramBot(TelegramClient(cfg.telegram_bot_token), cfg.telegram_chat_id, eng, relay=rel,
                     stop_all=lambda command_id: _flatten(command_id), ttl_minutes=cfg.approval_ttl_minutes)
    eng.notify = tg.notify
    logger.info("Telegram configured (BOT_MODE=%s, expiry %d minutes)", cfg.bot_mode, cfg.approval_ttl_minutes)
    return tg


telegram = make_telegram(settings, engine, relay)
# Data from the latest runs for `dataset=`: store in /tmp, not persistent.
dataset_store = DatasetStore.from_settings(settings)
logger.info(dataset_store.describe())
DASHBOARD_HTML = (Path(__file__).parent / "templates" / "dashboard.html").read_text(encoding="utf-8")


def read_commit(path: str | Path) -> str | None:
    """First 12 characters of the commit in the REVISION file (40 lowercase hex, one optional trailing newline).

    The deploy writes that file at the package root; without it (local run, tests) or with any other content the
    answer is None and /health simply has no ``commit`` key. Never raises."""
    try:
        file = Path(path)
        if not file.is_file():
            return None
        with file.open("rb") as f:
            text = f.read(64).decode("ascii")
    except (OSError, ValueError):
        return None
    text = text[:-1] if text.endswith("\n") else text
    if len(text) == 40 and all(c in "0123456789abcdef" for c in text):
        return text[:12]
    return None


# commit that is running, read once at startup: /health shows it and the deploy gate compares it with the one it deployed
COMMIT = read_commit(Path(__file__).parent / "REVISION")


FITNESS_TICK_SECONDS = 60.0     # how often the running bot's fitness is checked


async def _refresh_fitness() -> None:
    """Keeps /api/status["fitness"] up to date while the bot runs: no request ever computes or downloads it."""
    while True:
        await asyncio.sleep(FITNESS_TICK_SECONDS)
        if engine.is_running:
            await asyncio.to_thread(engine.results.refresh_fitness)


# ------------------------------------------------------------- Lifecycle
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Orderly start/stop: the bot stops cleanly when the container restarts."""
    logger.info(
        "Starting %s v%s (env=%s, broker=%s, data=%s, symbol=%s, candles=%s)",
        settings.app_name, __version__, settings.environment,
        settings.broker, settings.data_source, settings.symbol, settings.data_interval,
    )
    if not settings.control_api_key:
        logger.warning("CONTROL_API_KEY is not set: the control endpoints are public!")
        if settings.jobs_require_api_key:
            logger.error("JOBS_REQUIRE_API_KEY=true without CONTROL_API_KEY: background jobs stay "
                         "closed (503) until the key is set")
    if settings.auto_start_bot:
        await engine.start()
    gated = relay
    if gated is not None:
        logger.info("Backup server: the bot starts here only if the VM does not respond (relay)")
        # before every order a fresh probe of the VM: with the VM up the order does not go out
        engine.order_gate = gated.gate
        gated.start()
    if telegram is not None:
        await telegram.start()
    fitness_task = asyncio.create_task(_refresh_fitness())

    yield

    fitness_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await fitness_task

    if telegram is not None:
        await telegram.stop()
    if gated is not None:
        await gated.stop()
    # Background computations: cancels the queue and stops the child process before stopping the bot.
    await asyncio.to_thread(jobs.shutdown)
    await engine.stop()
    if gated is not None and engine.order_gate == gated.gate:
        engine.order_gate = None
    logger.info("Shutdown completed.")


app = FastAPI(
    title=settings.app_name,
    version=__version__,
    description="Quantitative trading system with a monitoring dashboard.",
    lifespan=lifespan,
)

# Compressed responses when the browser accepts them: an intraday backtest (curve, trades and chart
# bars) reaches a few MB of JSON, which compressed becomes a fraction.
app.add_middleware(GZipMiddleware, minimum_size=1024)

# The dashboard published on GitHub Pages calls the API from another origin.
if settings.cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST"],
        # Idempotency-Key: the dashboard's «Run a cycle»; the origins stay those of CORS_ORIGINS.
        allow_headers=["X-API-Key", "Idempotency-Key"],
    )


async def run_job(job, what: str):
    """
    Runs a blocking computation in a thread and translates errors into HTTP responses.

    ValueError (invalid parameters or data) -> 422; any other exception -> 502
    with the error's name. A raw 500 would go out without CORS headers and the
    dashboard on GitHub Pages would see only "Failed to fetch".
    """
    try:
        return await asyncio.to_thread(job)
    except HTTPException:
        raise
    except Exception as exc:  # network, Yahoo, bug: the client must be told anyway
        # Same rules as the background computations (web/jobs.py): ValueError → 422, the rest → 502.
        code, detail = error_for(exc, what)
        if code == 502:
            logger.exception("%s failed", what)
        raise HTTPException(status_code=code, detail=detail) from exc


# ------------------------------------------------------------ Security
def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    """Dependency that protects the control endpoints."""
    expected = settings.control_api_key
    if not expected:
        return
    if not x_api_key or not secrets.compare_digest(x_api_key, expected):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing or invalid API key")


# ------------------------------------------------------------- Endpoints
@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def dashboard() -> str:
    return DASHBOARD_HTML


@app.get("/config.js", include_in_schema=False)
async def dashboard_config() -> Response:
    # On GitHub Pages this file sets window.QTS_API; here the API is on the same server.
    return Response("// API on the same server as the dashboard\n", media_type="text/javascript")


@app.get("/health", tags=["system"])
async def health() -> dict:
    out = {"status": "ok", "version": __version__, "bot_running": engine.is_running,
           # Render's relay reads it at the take (outside `standby`, which the sentinel reads)
           "kill_switch": bool(engine.kill_switch)}
    if relay is not None:
        # read by the sentinel and the dashboard: is the bot Render's because the VM is down?
        out["standby"] = {"active": relay.standby.active, "primary_ok": relay.primary_ok}
    if COMMIT:
        out["commit"] = COMMIT
    return out


def approval_block(eng, tg, cfg) -> dict | None:
    """
    /api/status["approval"]: mode, expiry, Telegram status and waiting orders. Never the token nor
    the chat id. None (key absent) with BOT_MODE=auto and Telegram not configured: the response stays as it always was.
    """
    if eng.approvals is None and tg is None:
        return None
    base = eng.approval_status() or {"mode": "auto", "ttl_minutes": cfg.approval_ttl_minutes, "pending": []}
    base["telegram"] = tg.status() if tg is not None else {
        "configured": False, "active_reader": False, "ok": None, "last_error": None, "last_ok_at": None}
    return {"mode": base["mode"], "ttl_minutes": base["ttl_minutes"], "telegram": base["telegram"],
            "pending": base["pending"]}


@app.get("/api/status", tags=["bot"])
async def get_status() -> dict:
    out = engine.status()
    out.update(engine.controls_status())       # blocked symbols (and kill_switch)
    out["fitness"] = engine.results.fitness_status()                     # the last computed value
    if relay is not None:
        out["standby"] = relay.status()
    block = approval_block(engine, telegram, settings)
    if block is not None:                      # only with BOT_MODE=approval or Telegram configured
        out["approval"] = block
    return out


RESERVE_BUSY_DETAIL = "Backup server: the bot runs on the VM; it starts here on its own only if the VM does not respond"


def _reserve_conflict() -> None:
    """409 on the backup server with the VM up: the bot runs there, a second bot would have its own account."""
    if relay is not None and not relay.standby.active:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=RESERVE_BUSY_DETAIL)


@app.post("/api/bot/start", tags=["bot"], dependencies=[Depends(require_api_key)])
async def start_bot() -> dict:
    _reserve_conflict()
    if relay is not None:
        relay.resume()                 # during the outage: removes the manual stop
    started = await engine.start()
    return {"started": started, "running": engine.is_running,
            "detail": "Bot started" if started else "Bot already running"}


@app.post("/api/bot/stop", tags=["bot"], dependencies=[Depends(require_api_key)])
async def stop_bot() -> dict:
    """
    Stops the bot. On the backup server during the VM's outage the stop counts as a manual stop: the relay
    does not restart it (it shows in /api/status["standby"]["manual_stop"]) until start arrives or the VM comes back.
    The manual stop lives in the process's memory: a Render restart (deploy on every push to main) loses it.
    """
    held = relay is not None and relay.standby.active
    if held:
        relay.hold()
    stopped = await engine.stop()
    detail = "Bot stopped" if stopped else "Bot not running"
    if held:
        detail += ("; backup server with the VM down: the relay will not restart it until you press Start, "
                   "the VM comes back or Render restarts (for example on every push to main)")
    return {"stopped": stopped, "running": engine.is_running, "detail": detail}


_SYMBOL_PATTERN = r"^[A-Za-z0-9.^=_-]+$"


@app.post("/api/bot/unblock", tags=["bot"], dependencies=[Depends(require_api_key)])
async def unblock_symbol(symbol: str = Query(..., min_length=1, max_length=32, pattern=_SYMBOL_PATTERN)) -> dict:
    """
    Removes `symbol` from `uncertain_symbols`: an order of uncertain outcome had blocked it and whoever
    unblocks has checked the broker by hand. The symbol goes in the query (not in the body: CORS does not allow
    `Content-Type`). 404 if the symbol is not blocked.
    """
    _reserve_conflict()
    try:
        out = engine.unblock(symbol)
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"{symbol} is not blocked because of an uncertain outcome") from None
    return out


# «Run a cycle» proof against double taps. The dashboard sends a new
# Idempotency-Key header with every command: a second request with the same key within 30 s
# of the cycle's end receives the first one's response (even a 502) without running another
# cycle, and if the first is still running it waits for its outcome instead of receiving 409. The cycle runs
# in a task detached from the request: if the request is cancelled (client closing) the
# cycle, which in its thread might send an order, stays tied to the key and whoever retries
# receives its real outcome. The 409 «cycle already running» has no effects and frees the key.
# Memory inside the process, at most 100 keys (the oldest already finished ones go out first).
# Without the header everything as before. The key is looked at only after the X-API-Key check.
IDEMPOTENCY_TTL_SECONDS = 30.0
IDEMPOTENCY_MAX_KEYS = 100
_IDEMPOTENCY_KEY = re.compile(r"[A-Za-z0-9-]{1,64}")
_clock = time.monotonic   # replaceable in the tests


class _OnceEntry:
    """A command with its key: the cycle's task and, when it is finished, the outcome (status, body)."""

    __slots__ = ("done_at", "task", "result")

    def __init__(self, task: asyncio.Future) -> None:
        self.done_at: float | None = None
        self.task = task
        self.result: tuple[int, dict] | None = None


_idempotency: OrderedDict[str, _OnceEntry] = OrderedDict()


async def _cycle() -> tuple[int, dict]:
    """A bot cycle as (HTTP status, body): 409 if a cycle is already running (`CycleBusy`), 502 if it fails."""
    try:
        return 200, await asyncio.to_thread(engine.run_cycle)
    except CycleBusy as exc:   # only «cycle already running»: NotImplementedError and other RuntimeErrors are 502
        return status.HTTP_409_CONFLICT, {"detail": str(exc)}
    except Exception as exc:
        return status.HTTP_502_BAD_GATEWAY, {"detail": f"Cycle failed: {exc}"}


def _forget_old_keys(now: float) -> None:
    """Removes the keys finished more than 30 s ago and, beyond the cap, the oldest finished ones."""
    expired = [k for k, e in _idempotency.items()
               if e.done_at is not None and now - e.done_at > IDEMPOTENCY_TTL_SECONDS]
    for key in expired:
        del _idempotency[key]
    done = [k for k, e in _idempotency.items() if e.done_at is not None]
    while len(_idempotency) >= IDEMPOTENCY_MAX_KEYS and done:
        del _idempotency[done.pop(0)]


def _cycle_done(key: str, entry: _OnceEntry, task: asyncio.Future) -> None:
    """End of a key's cycle: outcome and end time (the 30 s count from here); with a 409 the key is freed."""
    result = (status.HTTP_503_SERVICE_UNAVAILABLE, {"detail": "Cycle interrupted: try again."}) if task.cancelled() \
        else task.result()
    if task.cancelled() or result[0] == status.HTTP_409_CONFLICT:
        if _idempotency.get(key) is entry:
            del _idempotency[key]
        return
    entry.result, entry.done_at = result, _clock()


async def _cycle_once(key: str, work=_cycle) -> tuple[int, dict]:
    """Runs `work` (a cycle; for «Close everything» the emergency sale) only once per `key`."""
    _forget_old_keys(_clock())
    entry = _idempotency.get(key)
    if entry is not None:
        logger.info("run-once repeated with the same Idempotency-Key: no new cycle")
        if entry.result is not None:
            return entry.result
    elif len(_idempotency) >= IDEMPOTENCY_MAX_KEYS:   # 100 cycles still running: it does not happen with a single bot
        return status.HTTP_503_SERVICE_UNAVAILABLE, {"detail": "Too many commands in progress: try again shortly."}
    else:
        task = asyncio.ensure_future(work())          # detached from the request: a cancellation does not stop it
        entry = _idempotency[key] = _OnceEntry(task)
        task.add_done_callback(lambda t, k=key, e=entry: _cycle_done(k, e, t))
    try:
        return await asyncio.shield(entry.task)
    except asyncio.CancelledError:
        logger.warning("run-once cancelled while the cycle was running: the cycle continues and a retry "
                       "with the same Idempotency-Key receives its outcome")
        raise


@app.post("/api/bot/run-once", tags=["bot"], dependencies=[Depends(require_api_key)])
async def run_once(idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> dict:
    # Before the Idempotency-Key: on the backup server with the VM up no cycle (and no order) here.
    _reserve_conflict()
    if idempotency_key is None:
        code, body = await _cycle()
    elif not _IDEMPOTENCY_KEY.fullmatch(idempotency_key):
        raise HTTPException(status_code=422,
                            detail="Idempotency-Key: 1 to 64 characters among letters, digits and hyphens.")
    else:
        code, body = await _cycle_once(idempotency_key)
    if code != 200:
        raise HTTPException(status_code=code, detail=body["detail"])
    return body


FLATTEN_LOCK_TIMEOUT = 60.0     # seconds to wait for a running cycle before giving up the sale


async def _flatten(command_id: str | None = None) -> tuple[int, dict]:
    """
    «Close everything and stop» as (HTTP status, body): kill_switch at once, bot stopped, then in a
    thread the sale (`engine.flatten`). On the backup server during the outage it counts as «Stop».
    """
    if relay is not None and relay.standby.active:
        relay.hold()
    engine.kill_switch = True          # at once: the cycle in progress or the next one do not buy
    was_running = await engine.stop()
    try:
        out = await asyncio.to_thread(engine.flatten, FLATTEN_LOCK_TIMEOUT, command_id)
    except Exception as exc:
        logger.exception("Close everything and stop failed")
        return status.HTTP_502_BAD_GATEWAY, {"detail": "Close everything and stop failed: the kill_switch is active, "
                                                       "check the position and the server logs"}
    if out["busy"]:
        return status.HTTP_409_CONFLICT, {"detail": f"{out['skipped']} (kill_switch already active, bot stopped)"}
    if out["order"] is not None:
        detail = f"Sold {out['order']['quantity']} {out['order']['symbol']}; bot stopped, kill_switch active"
    else:
        detail = f"No sale ({out['skipped']}); bot stopped, kill_switch active"
    return 200, {"stopped": was_running, "running": engine.is_running, "kill_switch": True, "order": out["order"],
                 "skipped": out["skipped"], "saved": out["saved"], "detail": detail}


@app.post("/api/bot/flatten", tags=["bot"], dependencies=[Depends(require_api_key)])
async def flatten_bot(idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> dict:
    """
    «Close everything and stop»: sells the whole position at the last cycle's price (reason
    `manual_flatten`), stops the bot and saves kill_switch = true in the state: no new BUYs, even after a
    restart or the relay's take, until POST /api/bot/resume removes it. Idempotency-Key as
    run-once (same memory, prefixed key): a double tap sells once. 409 on the backup server
    with the VM up, or if a cycle does not finish within the wait time (the kill_switch stays active).
    """
    _reserve_conflict()
    if idempotency_key is None:
        code, body = await _flatten()
    elif not _IDEMPOTENCY_KEY.fullmatch(idempotency_key):
        raise HTTPException(status_code=422,
                            detail="Idempotency-Key: 1 to 64 characters among letters, digits and hyphens.")
    else:
        code, body = await _cycle_once("flatten:" + idempotency_key, work=lambda: _flatten(idempotency_key))
    if code != 200:
        raise HTTPException(status_code=code, detail=body["detail"])
    return body


@app.post("/api/bot/resume", tags=["bot"], dependencies=[Depends(require_api_key)])
async def resume_bot() -> dict:
    """Removes the kill_switch: new BUYs become possible again. It does not restart the bot: Start is needed."""
    _reserve_conflict()
    out = engine.resume_buys()
    return {**out, "running": engine.is_running,
            "detail": "kill_switch cleared: new BUYs are possible again" +
                      ("" if engine.is_running else "; the bot is stopped, press Start")}


@app.get("/api/signals", tags=["bot"])
async def get_signals(limit: int = Query(50, ge=1, le=200)) -> list[dict]:
    return list(engine.signal_history)[-limit:]


@app.get("/api/bot/equity", tags=["bot"])
async def get_bot_equity(limit: int = Query(500, ge=1, le=5000)) -> dict:
    """
    The bot account's trend: one row per cycle on real data, from the oldest.
    `source` = "state_db" if read from the archive (STATE_DB_PATH), "state_db+memory" if the archive has failed
    writes completed from memory, otherwise "memory" (reset at restart).
    """
    return await run_job(lambda: engine.equity(limit), "Equity history")


@app.get("/api/bot/equity/monthly", tags=["bot"])
async def get_bot_equity_monthly() -> dict:
    """
    Months of the bot's paper account: return of each month (UTC) from the month's last cycle
    against the last one of the previous month with cycles, Buy & Hold from the price, partial and simulated months flagged, averages
    of the whole months only on real data (rule in `rule`, core/bot_months.py). `source` = "state_db" (all the archive's
    cycles) or "memory" (the process's last cycles); 60 s cache. `reserve` = this is the backup
    server (Render): the months are those of its account, not the VM's.
    """
    body = await run_job(engine.equity_months, "Bot months")
    return {**body, "reserve": relay is not None}


# Results of the bot: read-only, public like /api/bot/equity. `reserve` = this is the backup server.
@app.get("/api/trades", tags=["bot"])
async def get_trades(limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)) -> dict:
    """
    The bot's trades as round trips (BUY until the position is flat again), newest first, with the open one.
    `source` = "state_db" (every order of the archive) or "memory" (the account's orders, reset on restart).
    """
    return await run_job(lambda: engine.results.trades_view(limit, offset, relay is not None), "Trades")


@app.get("/api/profit", tags=["bot"])
async def get_profit() -> dict:
    """
    Profit of the paper account: equity, realized and unrealized, total return, Buy & Hold from the first
    recorded price (without costs), fees and the backtest's round-trip statistics.
    """
    return await run_job(lambda: engine.results.profit_view(relay is not None), "Profit")


@app.get("/api/daily", tags=["bot"])
async def get_daily(days: int = Query(30, ge=1, le=365)) -> dict:
    """
    Latest recorded days (UTC), oldest first: a day's return is its last equity against the previous recorded
    day's; days with simulated data are flagged, today is not complete.
    """
    return await run_job(lambda: engine.results.daily_view(days, relay is not None), "Daily results")


def _strategy_defaults() -> dict:
    """
    Defaults of the strategies' fields in the API: SHORT_WINDOW and
    LONG_WINDOW windows for the moving averages, STRATEGY_PARAMS for the bot's strategy if it is another one.
    """
    out = {DEFAULT_STRATEGY: {"short_window": settings.short_window, "long_window": settings.long_window}}
    if settings.strategy != DEFAULT_STRATEGY:
        out[settings.strategy] = dict(settings.strategy_params)
    return out


class BacktestRequest:
    """
    Parameters common to /api/backtest and /api/backtest/costs.

    What is missing in the request is taken from the bot's configuration
    (`settings`: symbol, windows, capital, fees and slippage), so the
    backtest without parameters is that of the strategy that is running. `position_size_pct`
    is the share of cash invested at each BUY: without it, the bot's `POSITION_SIZE_PCT`
    limited to [0, 100] applies; if the bot does not invest (0) it must be given (422).
    `stop_loss_pct`, `take_profit_pct` and `trailing_pct` (default: off) are the
    strategy's stops in the backtest; in the bot they apply only if set (STOP_LOSS_PCT,
    TAKE_PROFIT_PCT, TRAILING_PCT), from the closed candle after the purchase
    one with the event-driven backtest's `close` rule. `trailing_channel_bars` (2-200) is one more stop at the minimum of the last N bars, which rises and does not fall
    (in the bot TRAILING_CHANNEL_BARS). `strategy` chooses the
    strategy by name, with its fields in the query (list in /api/strategies); without it it is
    `moving_average_crossover` even if the bot uses another strategy, and another strategy's fields
    are a 422. Period and
    interval follow `resolve_backtest_range`: with neither, the bot's
    apply; with the period alone the candles are daily (as before
    `interval` existed); with the interval alone the period is the bot's,
    reduced to what the source gives for that interval. A combination
    explicitly requested and not valid is a 422 error.
    """

    def __init__(
        self,
        # The request (FastAPI injects it): used to read the chosen strategy's fields.
        request: Request,
        symbol: str | None = Query(None, min_length=1, max_length=20, description="Default: the bot's symbol"),
        short_window: int | None = Query(None, ge=1, le=400, description="Default: the bot's SHORT_WINDOW"),
        long_window: int | None = Query(None, ge=2, le=500, description="Default: the bot's LONG_WINDOW"),
        period: str | None = Query(None, max_length=10,
                                   description=f"One of {', '.join(BACKTEST_PERIODS)}. Default: the bot's period"
                                               " (shortened if too long for the interval)"),
        interval: str | None = Query(None, max_length=10,
                                     description=f"One of {', '.join(BACKTEST_INTERVALS)}. Default: 1d if"
                                                 " period is given, otherwise the bot's interval"),
        initial_capital: float | None = Query(None, ge=1, le=1e12, description="Default: the bot's capital"),
        fee_bps: float | None = Query(None, ge=0, le=500, description="Default: the bot's FEE_BPS"),
        execution: str = Query(default="next_open", pattern=r"^(next_open|close)$"),
        slippage_bps: float | None = Query(None, ge=0, le=500, description="Default: the bot's SLIPPAGE_BPS"),
        stop_loss_pct: float | None = Query(None, gt=0, lt=100, description="Stop loss in % from the executed"
                                            " entry price (in the bot only with STOP_LOSS_PCT)"),
        take_profit_pct: float | None = Query(None, gt=0, le=1000, description="Take profit in % from the executed"
                                              " entry price (in the bot only with TAKE_PROFIT_PCT)"),
        trailing_pct: float | None = Query(None, gt=0, lt=100, description="Trailing stop in % from the highest"
                                           " of the trade's previous bars (in the bot only with TRAILING_PCT)"),
        trailing_channel_bars: int | None = Query(None, ge=2, le=200, description="Channel trailing: stop at the"
                                                  " lowest of the last N bars, which rises and never falls (in the bot only"
                                                  " with TRAILING_CHANNEL_BARS)"),
        position_size_pct: float | None = Query(None, gt=0, le=100,
                                                description="Share of cash invested on each BUY, in %."
                                                            " Default: the bot's POSITION_SIZE_PCT"),
        # No pattern/max_length: the 422 must have the same text as the serverless site (parse_dataset).
        dataset: str | None = Query(None, description="Fingerprint assumptions.dataset_sha256 of an earlier run: redoes the"
                                                      " calculation on the same data (404 if no longer available)"),
        # No max_length: the 422 must have the same (truncated) text as the serverless site. The value is
        # read from `request.query_params` (parse_strategy_query, with the strategy's fields): here for the docs.
        strategy: str | None = Query(None, description="moving_average_crossover (default), rsi_macd_fuzzy or volatility_breakout:"
                                                                                                              " list and parameters in /api/strategies"),
    ) -> None:
        cfg = settings
        # Edge spaces removed, as on the serverless site (the response reports the clean symbol).
        self.symbol = (cfg.symbol if symbol is None else symbol).strip()
        try:
            if not self.symbol:
                raise ValueError("The symbol must be 1 to 20 characters long.")
            self.period, self.interval = resolve_backtest_range(period, interval, cfg.data_period, cfg.data_interval)
            common = {
                "initial_capital": cfg.initial_capital if initial_capital is None else initial_capital,
                "fee_bps": cfg.fee_bps if fee_bps is None else fee_bps,
                "execution": execution,
                "slippage_bps": cfg.slippage_bps if slippage_bps is None else slippage_bps,
                "position_size_pct": resolve_position_size(position_size_pct, cfg.position_size_pct),
                "stop_loss_pct": stop_loss_pct,
                "take_profit_pct": take_profit_pct,
                "trailing_pct": trailing_pct,
                "trailing_channel_bars": trailing_channel_bars,
            }
            # Chosen strategy and its fields, read from the query with the site's function; the
            # SMA windows already arrive converted by the Query. Without `strategy`: the usual moving averages.
            self.params = parse_strategy_query(dict(request.query_params), common,
                                               mapped={"short_window": short_window, "long_window": long_window},
                                               defaults=_strategy_defaults())
            # After the backtest parameters, like static_api._run (same order of errors).
            self.dataset = parse_dataset(dataset)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def load(self):
        """
        Data, bars per year and common fields of the response (to be called in the computation's thread).

        With `dataset`: 1) the archive's data with that fingerprint, same symbol,
        interval and period, without downloading anything; 2) otherwise today's data, if they have that fingerprint;
        3) otherwise 404. The loaded data is saved in the archive (one attempt: never an error).
        """
        symbol = self.symbol.upper()
        stored = dataset_store.load(self.dataset, symbol, self.interval, self.period) if self.dataset else None
        if stored is not None:
            data, meta = stored
            source = meta["data_source"]
            check_bar_count(len(data), self.period, self.interval)
        else:
            data, info = engine.fetcher.get_ohlcv_with_info(self.symbol, self.period, self.interval)
            source = info.source
            check_bar_count(len(data), self.period, self.interval)
            try:
                check_dataset(self.dataset, data, symbol, self.interval, self.period)
            except DatasetUnavailableError as exc:
                raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
            _save_dataset(data, {"symbol": symbol, "interval": self.interval, "period": self.period,
                                 "data_source": source})
        bpy = backtest_bars_per_year(self.symbol, self.interval, source)
        tail = {"symbol": symbol, "interval": self.interval, "period": self.period, "data_source": source}
        return data, bpy, tail


_dataset_save_errors: set[str] = set()      # types of save error already written to the log (one per type)


def _save_dataset(data, meta: dict) -> None:
    """Saves the run's data for `dataset=`; an error goes to the log (once per type), never into the response."""
    if not dataset_store.enabled:
        return
    try:
        dataset_store.save(data, dataset_sha256(data), meta)
    except Exception as exc:
        kind = type(exc).__name__
        if kind not in _dataset_save_errors:
            _dataset_save_errors.add(kind)
            logger.warning("Backtest data not saved for dataset= (%s: %s); the backtest continues "
                           "(further errors of the same type are not repeated in the log)", kind, str(exc)[:200])


def _bot_market(req: BacktestRequest) -> bool:
    """The request's symbol and candles are the bot's (2 BTC are not 2 SPY shares)."""
    return req.symbol.upper() == settings.symbol.strip().upper() and req.interval == settings.data_interval


def _backtest_quantity(req: BacktestRequest, engine: str, trade_quantity: float | None,
                       sizer: str | None = None) -> float:
    """
    The backtest's `trade_quantity`: without it, the bot's only with engine=events on the bot's symbol and candles,
    and only if the request does not ask for a sizing that excludes it (sizer=percent or volatility).
    """
    if trade_quantity is not None:
        return trade_quantity
    if sizer is not None and sizer not in ("auto", "fixed"):
        return 0.0
    return max(settings.trade_quantity, 0.0) if engine == "events" and _bot_market(req) else 0.0


def _backtest_sizing(req: BacktestRequest, engine: str, sizer: str | None, risk_pct: float | None,
                     atr_mult: float | None, atr_window: int | None, trade_quantity: float | None = None,
                     daily_loss_pct: float | None = None, daily_profit_pct: float | None = None) -> dict:
    """
    Requested sizing, to be checked with `web.report.check_sizing`. Without `sizer`:
    `volatility` only with engine=events on the bot's symbol and candles that uses SIZER=volatility (the rule of
    `_backtest_quantity`) and without a `trade_quantity` > 0 in the request, otherwise `auto`. It is the
    symmetric rule of `_backtest_quantity`: what the request says (quantity or sizer) wins over what the bot
    uses, so engine=events&trade_quantity=2 stays a fixed quantity even with a volatility bot. The missing
    numbers are the bot's SIZER_*. `daily_loss_pct` and `daily_profit_pct` enter only if
    requested: without them, the dictionary is the one from before.
    """
    if sizer is None:
        asked_quantity = trade_quantity is not None and trade_quantity > 0
        own = (engine == "events" and _bot_market(req) and settings.sizer == "volatility"
               and not asked_quantity)
        sizer = "volatility" if own else "auto"
    out = {"sizer": sizer,
           "risk_pct": settings.sizer_risk_pct if risk_pct is None else risk_pct,
           "atr_mult": settings.sizer_atr_mult if atr_mult is None else atr_mult,
           "atr_window": settings.sizer_atr_window if atr_window is None else atr_window}
    for name, value in (("daily_loss_pct", daily_loss_pct), ("daily_profit_pct", daily_profit_pct)):
        if value is not None:
            out[name] = value
    return out


def _check_lens(req: BacktestRequest, lens: str | None) -> None:
    """`check_lens_request` before loading the data: 422 with the same text as the serverless site."""
    try:
        check_lens_request(lens, req.interval, lens_levels(req.params))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _check_rating(rating_filter: str | None) -> str:
    """`check_rating_filter` before loading the data: 422 with the same text as the serverless site. Returns the mode."""
    from strategy.quant_model import check_rating_filter

    try:
        return check_rating_filter("off" if rating_filter is None else rating_filter)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _rating_spec(req: BacktestRequest, mode: str, data, tail: dict) -> dict | None:
    """
    `RatingSpec` of the consensus filter, in the computation's thread after `req.load()`: None with `off`; with
    daily, the same bars; with another interval the 1d candles (2 years) of the bot's consensus fetcher, like
    `RatingFilter`. Never an error: a failed download, the simulated series or unreadable candles leave the filter
    off, with the reason in `assumptions.rating_filter.reason`.
    """
    from strategy.rating import TIMEFRAME_PERIODS

    # Intraday candles (at most 60 days): the bot's 2 years are enough. 5d, 1wk and 1mo may cover years: the whole history.
    period = "max" if req.interval in ("5d", "1wk", "1mo") else TIMEFRAME_PERIODS["1d"]
    return rating_daily_spec(mode, req.interval, data, tail.get("data_source"),
                             fetch=lambda: engine.rating_fetcher.get_ohlcv_with_info(req.symbol, period, "1d"))


def _lens_spec(req: BacktestRequest, lens: str | None) -> LensSpec | None:
    """
    `LensSpec` of the requested lens, in the computation's thread after `req.load()`: None without a lens or with
    `off`; with a reason from `check_lens_request` (no bar can be ambiguous) the spec with the reason, without
    downloading anything; otherwise the lens's candles (`_load_lens`).
    """
    lens_interval, reason = check_lens_request(lens, req.interval, lens_levels(req.params))
    if lens_interval is None and reason is None:
        return None
    if lens_interval is None:
        return make_lens_spec(lens, max_period(req.period, lens), reason=reason)
    return _load_lens(req, lens_interval)


def _load_lens(req: BacktestRequest, lens_interval: str) -> LensSpec:
    """
    `lens_interval` candles of the request's symbol for the longest period the source gives within the
    backtest's (`max_period`). Even with `dataset=` they are downloaded today. Never an error: a failed
    download (`LENS_FETCH_REASON`), the simulated series (requested or fallback), no candle or candles
    downloaded without numeric high and low or with an unreadable date index (`lens_frame`;
    `LENS_INCOMPLETE_REASON`, without internal details) give the spec with the
    reason, and the backtest uses the prudent rule (stop). In the log symbol and error go with %r (no fake lines).
    """
    period = max_period(req.period, lens_interval)
    try:
        frame, info = engine.fetcher.get_ohlcv_with_info(req.symbol, period, lens_interval)
    except Exception as exc:  # noqa: BLE001 — network, Yahoo: the lens is not used
        error = f"{type(exc).__name__}: {exc}"[:LENS_ERROR_CHARS]
        logger.warning("Lens %s for %r not downloaded (%r): conservative rule", lens_interval, req.symbol, error)
        return make_lens_spec(lens_interval, period, reason=LENS_FETCH_REASON.format(lens=lens_interval, error=error))
    if info.source == "mock" or info.mock_fallback:
        return make_lens_spec(lens_interval, period, reason=LENS_MOCK_REASON.format(lens=lens_interval))
    if frame is None or not len(frame):
        return make_lens_spec(lens_interval, period, reason=LENS_EMPTY_REASON.format(lens=lens_interval))
    try:
        frame = lens_frame(frame)
    except ValueError as exc:
        logger.warning("Lens %s for %r: %s, conservative rule", lens_interval, req.symbol, exc)
        return make_lens_spec(lens_interval, period, reason=LENS_INCOMPLETE_REASON.format(lens=lens_interval))
    return make_lens_spec(lens_interval, period, frame, data_source=info.source)


@app.get("/api/backtest", tags=["strategy"])
async def run_backtest(
    req: BacktestRequest = Depends(),
    engine: str = Query("auto", max_length=20,
                        description="Engine: auto (default: events if trade_quantity > 0, otherwise "
                                    "vectorized), vectorized or events (real PaperBroker orders, like the bot; "
                                    "stops, targets and trailing included)"),
    trade_quantity: float | None = Query(None, description="Fixed quantity for each BUY (0 = share of cash; "
                                                           "> 0 not with engine=vectorized). Default with "
                                                           "engine=events: the bot's TRADE_QUANTITY, if symbol and "
                                                           "candles are the bot's; otherwise 0"),
    costs_breakdown: bool = Query(False, description="true: cost breakdown (gross, fees, slippage), "
                                                     "which costs up to two extra backtests; otherwise null"),
    # Sizing: no limit here, so the 422 has the same text as the serverless site.
    sizer: str | None = Query(None, max_length=20,
                              description="auto (default: fixed quantity with trade_quantity > 0, otherwise share "
                                          "of cash), percent, fixed or volatility (fixed risk per trade using "
                                          "the ATR of the signal candle; events engine only). Default "
                                          "with engine=events: the bot's SIZER, if symbol and candles are the "
                                          "bot's"),
    risk_pct: float | None = Query(None, description="Risk per trade in % of cash (0 < x <= 100). "
                                                     "Default: the bot's SIZER_RISK_PCT"),
    atr_mult: float | None = Query(None, description="Theoretical stop as a multiple of the ATR (0 < x <= 100). "
                                                     "Default: the bot's SIZER_ATR_MULT"),
    atr_window: int | None = Query(None, description="Wilder ATR candles (1-500). "
                                                     "Default: the bot's SIZER_ATR_WINDOW"),
    lens: str | None = Query(None, max_length=10,
                             description="Finer candles for ambiguous bars (stop and target in the same candle): "
                                         "off, 1m, 5m, 15m, 30m or 1h. Needs take profit and stop or trailing; without it, "
                                         "the conservative rule (stop)"),
    rating_filter: str | None = Query(None, description="1d technical-consensus filter on new BUYs, like the "
                                                        "bot's RATING_FILTER: off (default), not_sell or buy. "
                                                        "Backtest only; costs and studies ignore it"),
    daily_loss_pct: float | None = Query(None, description="Daily loss limit in % (0 or absent = "
                                                           "off, < 100): sells and stops BUYs until "
                                                           "the next day, and shrinks a BUY that would exceed the "
                                                           "limit (needs a stop). Events engine and "
                                                           "intraday candles only: auto switches to events, vectorized is a 422"),
    daily_profit_pct: float | None = Query(None, description="Daily profit limit in % (0 or absent = "
                                                             "off, < 100), like daily_loss_pct"),
) -> dict:
    """
    Backtest of the strategy; without parameters it uses the bot's configuration, even intraday.

    `engine` and `trade_quantity` apply only here: `/api/backtest/costs` and the studies stay
    vectorized. `engine=auto` (default) uses the event-driven engine only if the request carries a
    quantity > 0: without parameters everything as before, and the `params` of /api/status (which have
    `trade_quantity`) are a valid request. With `engine=events` without a quantity the bot's
    (`TRADE_QUANTITY`, <= 0 = share) applies only if symbol and candles are the bot's: 2 BTC are not
    2 shares. With `engine=vectorized` a quantity > 0 is a 422.

    `sizer`, `risk_pct`, `atr_mult`, `atr_window` (`web.report.check_sizing`): with
    sizer=volatility the event-driven backtest buys risking `risk_pct`% of the cash with a theoretical stop at
    `atr_mult` × ATR(`atr_window`) of the signal candle, at most `position_size_pct`% of the cash.

    `lens` (`web.report.check_lens_request`): finer candles (off, 1m, 5m, 15m, 30m, 1h) that
    decide only the bars in which a candle touches stop and target; without it, or with `off`, the earlier response. An
    unknown choice or a lens not finer than the candles is a 422, before loading the data. They are downloaded for the
    longest period the source gives within the backtest's; with the simulated series, a failed download, no candle
    or without take profit and stop (or trailing) the lens is not used: 200, prudent rule and reason in
    `assumptions.lens.reason`. The `costs_breakdown` variants use the same lens.

    `rating_filter`: like the bot's RATING_FILTER, a BUY passes only if the technical consensus of the closed
    day is allowed (`not_sell`: strong buy, buy or neutral; `buy`: strong buy or buy); a denied one is a skipped
    BUY, retried at every bar. Spaces and capitals tolerated, empty = `off`; an unknown value is a 422, before
    loading the data. With daily the consensus uses the same bars; with other intervals the 1d candles (2 years) of the
    bot's consensus fetcher. With the simulated series, a failed download or unreadable candles the filter stays off:
    200 and reason in `assumptions.rating_filter.reason`. Off, the earlier response. Costs and studies ignore it.
    """
    sizing = _backtest_sizing(req, engine, sizer, risk_pct, atr_mult, atr_window, trade_quantity,
                              daily_loss_pct, daily_profit_pct)
    trade_quantity = _backtest_quantity(req, engine, trade_quantity, sizer)
    _check_lens(req, lens)
    mode = _check_rating(rating_filter)

    def _job() -> dict:
        data, bpy, tail = req.load()
        lens_spec = _lens_spec(req, lens)      # None without a lens, otherwise LensSpec (download or reason)
        rating = _rating_spec(req, mode, data, tail)            # None when off
        # Engine, quantity, assumptions, data fingerprint, Buy & Hold and chart bars (web/report.py, like the static site).
        return backtest_response(strategy_from_params(replace(req.params, rating_filter=mode)), data, bpy, tail, engine,
                                 trade_quantity, costs_breakdown, sizing, lens=lens_spec, rating=rating)

    return await run_job(_job, "Backtest")


@app.get("/api/backtest/costs", tags=["strategy"])
async def backtest_costs(req: BacktestRequest = Depends()) -> dict:
    """Cost sensitivity: fees ×1/×2/×3 and slippage of 0 or 5 bps extra on the execution price."""
    from strategy.research import cost_sensitivity

    def _job() -> dict:
        data, bpy, tail = req.load()
        out = cost_sensitivity(strategy_from_params(req.params), data, bars_per_year=bpy)
        out.update(tail)
        return out

    return await run_job(_job, "Cost backtest")


# ------------------------------------------- Out-of-sample studies
# Same parameters as the backtest (BacktestRequest) plus the study's options, read from the query
# with the functions of web/studies.py, the same as the serverless site's: an invalid option, a
# parameter repeated with different values or an unknown one that resembles a known parameter give
# 422 with the same text (`studies.check_query`). Public and heavy endpoints on a 1 GB VM: besides the limits of
# web/studies.py (holdout 40 candidates, or with method=genetic and seed at most 176 evaluations on the
# training; Monte Carlo n ≤ 2000, bands only if n·(trades+1) ≤ 2,000,000; signal 5 horizons ≤ 250;
# grid ≤ 400 cells in blocks of 1,000,000 elements, ≤ 40 cells and 800,000 cells × bars with a share
# < 100% or exits, at least 30 bars evaluated; multi ≤ 6 symbols, downloaded inside the queue)
# one study at a time runs in the process; while one is in progress the others receive 503 «busy»
# with Retry-After. The lock is taken and released in the computation's thread: a cancelled request
# does not free it before the computation ends. Imported here to keep the lock separate from the rest.
import threading  # noqa: E402

from fastapi import Request  # noqa: E402

from web import studies  # noqa: E402

_STUDY_GATE = threading.Lock()
STUDY_BUSY_DETAIL = "Study busy: another one is already running, try again in a few seconds."


def _study_options(request: Request, parse) -> dict:
    """The study's options from the query (`studies.check_query` plus `parse`); 422 with the same text as the site."""
    try:
        return parse(studies.check_query(studies.query_items(request.query_params.multi_items())))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _check_study_strategy(kind: str, req: BacktestRequest, request: Request | None = None) -> None:
    """
    Training/test and grid only for the moving averages: 422 before the study's options. Training/test
    with `strategies` in the query chooses among the listed strategies and is not blocked.
    """
    query = studies.query_items(request.query_params.multi_items()) if request is not None else None
    try:
        studies.check_study_strategy(kind, req.params, query)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


async def _run_study(req: BacktestRequest, request: Request, parse, study, what: str, kind: str) -> dict:
    _check_study_strategy(kind, req, request)
    options = _study_options(request, parse)

    def _work() -> dict:
        data, bpy, tail = req.load()
        out = study(req.params, data, bpy, options)
        out.update(tail)
        return out

    return await run_job(lambda: _gated(_work), what)


def _gated(work):
    """
    Runs `work` (in the computation's thread) only if no other study is in progress and no background
    computation is waiting for the slot (fairness: repeated GETs do not starve the /api/jobs queue); otherwise 503.
    """
    if jobs.waiting() > 0 or not _STUDY_GATE.acquire(blocking=False):
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=STUDY_BUSY_DETAIL,
                            headers={"Retry-After": "5"})
    try:
        return work()
    finally:
        _STUDY_GATE.release()


@app.get("/api/backtest/holdout", tags=["strategy"])
async def backtest_holdout(request: Request, req: BacktestRequest = Depends()) -> dict:
    """
    A training/test split: candidates `short_windows` × `long_windows` (short < long, max 40)
    chosen on the training only, checked on the test. Options: train_frac (0.5–0.9; 0.7), objective
    (jesse|sharpe|total_return), degrade_threshold (0.5), method (grid|genetic; grid). With method=genetic
    the lists give the min–max ranges and the genetic search chooses on the training only
    (16 individuals × 10 generations, at most 176 evaluations; seed 0–4294967295, default 12345);
    the response has "method" and "genetic". `min_round_trips` (0–500; 0 = off): minimum closed trades on the
    training to be eligible (the other rows stay, with "excluded"; none reaching it: 422 «No combination has at least
    N closed trades in the training»). Every row has "sample_warning" (fewer than 30 closed trades). `strategies`
    (1 to 4 registered names separated by commas, grid only): also chooses between strategies, each with its default
    parameters (the moving averages with the usual pairs; at most 40 candidates in total); the request is no longer
    limited to the moving averages and `strategy` only gives the common fields. `select` (score|eb; score): with eb
    the best is the one with the average return per trade corrected with Empirical Bayes, still on the training only
    (response with "select" and "eb"). One study at a time (503 if busy). Rerunning it after having seen the test is
    equivalent to choosing on the test.
    """
    return await _run_study(req, request, studies.parse_holdout_options, studies.run_holdout, "Holdout study",
                            "holdout")


@app.get("/api/backtest/monte-carlo", tags=["strategy"])
async def backtest_monte_carlo(request: Request, req: BacktestRequest = Depends()) -> dict:
    """
    Monte Carlo on the backtest's closed trades: n (1–2000; 1000), seed (12345), method
    (shuffle|bootstrap), bands (true): percentiles of the equity after each trade, at most 200 points.
    """
    return await _run_study(req, request, studies.parse_mc_options, studies.run_monte_carlo, "Monte Carlo",
                            "monte-carlo")


@app.get("/api/backtest/signal-study", tags=["strategy"])
async def backtest_signal_study(request: Request, req: BacktestRequest = Depends()) -> dict:
    """
    Fixed-horizon return after each signal entry: horizons (max 5, ≤ 250;
    1,5,20), entry (close|next_open; default: execution). Signal quality, not a return.
    """
    return await _run_study(req, request, studies.parse_signal_options, studies.run_signal_study,
                            "Signal study", "signal-study")


@app.get("/api/backtest/grid", tags=["strategy"])
async def backtest_grid(request: Request, req: BacktestRequest = Depends()) -> dict:
    """
    In-sample SMA grid: `short_windows` × `long_windows` (short < long pairs,
    at most 400 cells, otherwise 422) with `metric` (sharpe|total_return|cagr|max_drawdown). All the
    cells over the same period, with that period's Buy & Hold; the best one is an in-sample choice,
    to be checked in «Training and test» (/api/backtest/holdout).
    """
    return await _run_study(req, request, studies.parse_grid_options, studies.run_grid, "Grid", "grid")


def _multi_load(req: BacktestRequest, symbol: str):
    """Like BacktestRequest.load, for one symbol of multi: same data, bar check and annualization."""
    data, info = engine.fetcher.get_ohlcv_with_info(symbol, req.period, req.interval)
    check_bar_count(len(data), req.period, req.interval)
    return data, backtest_bars_per_year(symbol, req.interval, info.source), info.source


def _log_symbol_error(symbol: str, exc: Exception) -> None:
    """Only the error's type in the response; the detail with the traceback stays in the server's log."""
    logger.exception("Multi-symbol backtest: %s failed", symbol)


@app.get("/api/backtest/multi", tags=["strategy"])
async def backtest_multi(request: Request, req: BacktestRequest = Depends()) -> dict:
    """
    Same backtest on several symbols: `symbols` (1–6, comma-separated) with the
    backtest's parameters (`symbol` does not count). One row per symbol with the metrics of /api/backtest, its
    Buy & Hold and the gap, plus the simple average; a symbol that fails has `error` and does not stop the others.
    """
    _check_study_strategy("multi", req)
    options = _study_options(request, studies.parse_multi_options)

    def _work() -> dict:
        out = studies.run_multi(req.params, options, lambda symbol: _multi_load(req, symbol),
                                on_error=_log_symbol_error)
        out.update({"interval": req.interval, "period": req.period})
        return out

    return await run_job(lambda: _gated(_work), "Multi-symbol backtest")


@app.get("/api/backtest/gap-study", tags=["strategy"])
async def backtest_gap_study(request: Request, req: BacktestRequest = Depends()) -> dict:
    """
    Opening-gap study: after an opening beyond ±2, 4 and 6 % relative to the previous close,
    open → close outcome of the same day with the backtest's costs, against all days.
    Only `interval=1d` (otherwise 422). `symbols` (1–6, optional: without it `symbol` applies); fixed thresholds.
    Numbers to verify, not to use. The bot does not change.
    """
    try:
        studies.check_gap_interval(req.interval)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    options = _study_options(request, studies.parse_gap_options)
    options = {"symbols": options["symbols"] or (req.symbol,)}

    def _work() -> dict:
        out = studies.run_gap_study(req.params, options, lambda symbol: _multi_load(req, symbol),
                                    on_error=_log_symbol_error)
        out.update({"interval": req.interval, "period": req.period})
        return out

    return await run_job(lambda: _gated(_work), "Gap study")


@app.get("/api/backtest/fitness-study", tags=["strategy"])
async def backtest_fitness_study(request: Request, req: BacktestRequest = Depends()) -> dict:
    """
    Verification of the strategy fitness rule: applied day by day to the backtest, each day with the
    previous days only; a "not suitable" day is paused. Equity with the rule, without it and Buy & Hold.
    Needs at least 61 evaluated days; `interval` 1wk and 1mo are a 422. The bot never pauses.
    """
    try:
        studies.check_fitness_interval(req.interval)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return await _run_study(req, request, studies.parse_fitness_options, studies.run_fitness_study,
                            "Fitness study", "fitness-study")


# ------------------------------------------------ Background computations
# POST /api/jobs with `kind` and the same parameters as the corresponding GET: same validation and same
# messages (BacktestRequest, `studies.check_query` and the `parse_*`), then the computation runs in a child process
# (web/jobs.py, web/job_worker.py), one at a time, on the same slot as the GET studies. The name of the
# function to run never comes from the request: JOB_KINDS maps kind → (text, preparation).
# Parameters in the query and no body: from the dashboard on GitHub Pages it is a CORS «simple request».
import json  # noqa: E402
from typing import Annotated  # noqa: E402

from fastapi.encoders import jsonable_encoder  # noqa: E402
from fastapi.exceptions import RequestValidationError  # noqa: E402
from pydantic import Field, TypeAdapter, ValidationError  # noqa: E402

from web import jobs as jobs_api  # noqa: E402
from web.jobs import JobManager, JobsFull, JobsOff, JobSpec  # noqa: E402

def _encode_result(result) -> str:
    """The result as FastAPI encodes it for the GET (jsonable_encoder plus JSONResponse), only once."""
    return json.dumps(jsonable_encoder(result), ensure_ascii=False, allow_nan=False, indent=None,
                      separators=(",", ":"))


jobs = JobManager(gate=_STUDY_GATE, runner=settings.jobs_runner, timeout_seconds=settings.job_timeout_seconds,
                  max_queued=settings.jobs_max_queued, enabled=settings.jobs_enabled,
                  encode_result=_encode_result)


def _with_tail(state: dict):
    """`finish` of the jobs that add the common fields (symbol, interval, period, source) like the GETs."""
    def finish(out: dict) -> dict:
        out.update(state["tail"])
        return out
    return finish


def _prepare_backtest(req: BacktestRequest, request: Request, bt: dict) -> JobSpec:
    from web.report import check_sizing

    sizing = _backtest_sizing(req, bt["engine"], bt["sizer"], bt["risk_pct"], bt["atr_mult"], bt["atr_window"],
                              bt["trade_quantity"], bt["daily_loss_pct"], bt["daily_profit_pct"])
    quantity = _backtest_quantity(req, bt["engine"], bt["trade_quantity"], bt["sizer"])
    _check_lens(req, bt["lens"])                           # like the GET: before the sizing and the data
    mode = _check_rating(bt["rating_filter"])
    try:
        check_sizing(bt["engine"], quantity, **sizing)     # same 422 as the GET, but before loading the data
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    def load(ctx):
        data, bpy, tail = req.load()
        lens_spec = _lens_spec(req, bt["lens"])            # the lens candles go to the child by pickle
        rating = _rating_spec(req, mode, data, tail)       # like the lens: the daily candles go by pickle
        return (strategy_from_params(replace(req.params, rating_filter=mode)), data, bpy, tail, bt["engine"], quantity,
                bt["costs_breakdown"]), {"sizing": sizing, "lens": lens_spec, "rating": rating}

    return JobSpec(what="Backtest", func="web.report:backtest_response", load=load)


def _prepare_costs(req: BacktestRequest, request: Request, bt: dict) -> JobSpec:
    state: dict = {}

    def load(ctx):
        data, bpy, state["tail"] = req.load()
        return (strategy_from_params(req.params), data), {"bars_per_year": bpy}

    return JobSpec(what="Cost backtest", func="strategy.research:cost_sensitivity", load=load,
                   finish=_with_tail(state))


def _study_kind(parse, func: str, what: str, kind: str):
    def prepare(req: BacktestRequest, request: Request, bt: dict) -> JobSpec:
        _check_study_strategy(kind, req, request)  # synchronous 422, no work queued
        options = _study_options(request, parse)
        state: dict = {}

        def load(ctx):
            data, bpy, state["tail"] = req.load()
            return (req.params, data, bpy, options), {}

        return JobSpec(what=what, func=func, load=load, finish=_with_tail(state))
    return prepare


def _prepare_multi(req: BacktestRequest, request: Request, bt: dict) -> JobSpec:
    from web.job_worker import preloaded_error

    _check_study_strategy("multi", req)
    options = _study_options(request, studies.parse_multi_options)

    def load(ctx):
        # The data is loaded here, one symbol at a time (progress in `progress`); the child only does the computations.
        symbols, frames = options["symbols"], {}
        for i, symbol in enumerate(symbols):
            ctx.check()
            ctx.progress(i, len(symbols))
            try:
                frames[symbol] = _multi_load(req, symbol)
            except Exception as exc:  # noqa: BLE001 — like run_multi: a symbol that fails does not stop the others
                if not isinstance(exc, ValueError):
                    _log_symbol_error(symbol, exc)
                frames[symbol] = preloaded_error(exc)
        ctx.progress(len(symbols), len(symbols))
        return (req.params, options, frames), {}

    def finish(out: dict) -> dict:
        out.update({"interval": req.interval, "period": req.period})
        return out

    return JobSpec(what="Multi-symbol backtest", func="web.job_worker:run_multi_preloaded", load=load,
                   finish=finish)


JOB_KINDS = {
    "backtest": _prepare_backtest,
    "costs": _prepare_costs,
    "holdout": _study_kind(studies.parse_holdout_options, "web.studies:run_holdout", "Holdout study", "holdout"),
    "monte-carlo": _study_kind(studies.parse_mc_options, "web.studies:run_monte_carlo", "Monte Carlo",
                               "monte-carlo"),
    "signal-study": _study_kind(studies.parse_signal_options, "web.studies:run_signal_study", "Signal study",
                                "signal-study"),
    "grid": _study_kind(studies.parse_grid_options, "web.studies:run_grid", "Grid", "grid"),
    "multi": _prepare_multi,
}


def _jobs_key(x_api_key: str | None = Header(default=None)) -> None:
    """
    X-API-Key to create and cancel jobs only with JOBS_REQUIRE_API_KEY=true (default: public).
    With the key required but CONTROL_API_KEY empty the jobs stay closed (503), not open to everyone.
    """
    if settings.jobs_require_api_key:
        if not settings.control_api_key:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=jobs_api.KEY_MISSING_DETAIL)
        require_api_key(x_api_key)


def _jobs_on() -> None:
    if not jobs.enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=jobs_api.JOBS_OFF_DETAIL)


# Like the Query of GET /api/backtest (engine and sizer max 20 characters, trade_quantity, risk_pct and atr_mult float,
# costs_breakdown bool, atr_window int, lens max 10 characters), in the same order: same validation as FastAPI (pydantic in
# python mode) and same 422 body.
_BACKTEST_EXTRAS = {
    "engine": (TypeAdapter(Annotated[str, Field(max_length=20)]), "auto"),
    "trade_quantity": (TypeAdapter(float | None), None),
    "costs_breakdown": (TypeAdapter(bool), False),
    "sizer": (TypeAdapter(Annotated[str, Field(max_length=20)]), None),
    "risk_pct": (TypeAdapter(float | None), None),
    "atr_mult": (TypeAdapter(float | None), None),
    "atr_window": (TypeAdapter(int | None), None),
    "lens": (TypeAdapter(Annotated[str, Field(max_length=10)]), None),
    "rating_filter": (TypeAdapter(str), None),
    "daily_loss_pct": (TypeAdapter(float | None), None),
    "daily_profit_pct": (TypeAdapter(float | None), None),
}


def _backtest_extras(engine: str | None, trade_quantity: str | None, costs_breakdown: str | None,
                     sizer: str | None = None, risk_pct: str | None = None, atr_mult: str | None = None,
                     atr_window: str | None = None, lens: str | None = None, rating_filter: str | None = None,
                     daily_loss_pct: str | None = None, daily_profit_pct: str | None = None) -> dict:
    """The backtest-only parameters, read as text and converted as FastAPI does for the GET (identical 422)."""
    raw = {"engine": engine, "trade_quantity": trade_quantity, "costs_breakdown": costs_breakdown,
           "sizer": sizer, "risk_pct": risk_pct, "atr_mult": atr_mult, "atr_window": atr_window, "lens": lens,
           "rating_filter": rating_filter, "daily_loss_pct": daily_loss_pct, "daily_profit_pct": daily_profit_pct}
    out, errors = {}, []
    for name, (adapter, default) in _BACKTEST_EXTRAS.items():
        if raw[name] is None:
            out[name] = default
            continue
        try:
            out[name] = adapter.validate_python(raw[name], from_attributes=True)
        except ValidationError as exc:
            errors += [{**err, "loc": ("query", name, *err.get("loc", ()))} for err in exc.errors(include_url=False)]
    if errors:
        raise RequestValidationError(errors)
    return out


def _kind_text(kind: str | None) -> str:
    return repr(kind if kind is None or len(kind) <= 40 else kind[:40] + "…")


@app.post("/api/jobs", tags=["jobs"], status_code=status.HTTP_202_ACCEPTED,
          dependencies=[Depends(_jobs_on), Depends(_jobs_key)])
async def submit_job(
    request: Request,
    req: BacktestRequest = Depends(),
    kind: str | None = Query(None, description="backtest, costs, holdout, monte-carlo, signal-study, grid or multi"),
    engine: str | None = Query(None, description="kind=backtest only, like GET /api/backtest (default auto)"),
    trade_quantity: str | None = Query(None, description="kind=backtest only, like GET /api/backtest"),
    costs_breakdown: str | None = Query(None, description="kind=backtest only, like GET /api/backtest"),
    sizer: str | None = Query(None, description="kind=backtest only, like GET /api/backtest"),
    risk_pct: str | None = Query(None, description="kind=backtest only, like GET /api/backtest"),
    atr_mult: str | None = Query(None, description="kind=backtest only, like GET /api/backtest"),
    atr_window: str | None = Query(None, description="kind=backtest only, like GET /api/backtest"),
    lens: str | None = Query(None, description="kind=backtest only, like GET /api/backtest"),
    rating_filter: str | None = Query(None, description="kind=backtest only, like GET /api/backtest"),
    daily_loss_pct: str | None = Query(None, description="kind=backtest only, like GET /api/backtest"),
    daily_profit_pct: str | None = Query(None, description="kind=backtest only, like GET /api/backtest"),
) -> JSONResponse:
    """
    Background computation: 202 with the id, then GET /api/jobs/{id} until done, failed or
    cancelled; the result is the corresponding GET's JSON. 503 with Retry-After if the queue is full.
    `engine`, `trade_quantity`, `costs_breakdown` and the sizing (`sizer`, `risk_pct`, `atr_mult`,
    `atr_window`), the lens (`lens`) and the consensus filter (`rating_filter`) arrive as text and are checked only with kind=backtest, with the GET's rules and errors;
    the other kinds ignore them, like their GETs.
    """
    prepare = JOB_KINDS.get(kind) if isinstance(kind, str) else None
    if prepare is None:
        raise HTTPException(status_code=422, detail=jobs_api.KIND_DETAIL.format(received=_kind_text(kind)))
    bt = (_backtest_extras(engine, trade_quantity, costs_breakdown, sizer, risk_pct, atr_mult, atr_window, lens,
                           rating_filter, daily_loss_pct, daily_profit_pct)
          if kind == "backtest" else {})
    spec = prepare(req, request, bt)
    try:
        view = jobs.submit(kind, spec)
    except JobsOff as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except JobsFull as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
                            headers={"Retry-After": "5"}) from exc
    return JSONResponse(view, status_code=status.HTTP_202_ACCEPTED)


@app.get("/api/jobs/stats", tags=["jobs"])
async def jobs_stats() -> dict:
    """Jobs on, runner, running and queued, limits; no id (there is no list of jobs)."""
    return jobs.stats()


@app.get("/api/jobs/{job_id}", tags=["jobs"])
def job_status(job_id: str) -> Response:
    """
    Status of the computation; every request counts as interest (without one for 120 s the computation is cancelled).
    Synchronous (in the threadpool) and with the result already encoded at the end of the job: a result of
    a few MB does not block the bot's event loop at every query.
    """
    body = jobs.status_json(job_id)
    if body is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=jobs_api.JOB_UNKNOWN_DETAIL)
    return Response(body, media_type="application/json")


@app.post("/api/jobs/{job_id}/cancel", tags=["jobs"], dependencies=[Depends(_jobs_key)])
async def job_cancel(job_id: str) -> dict:
    """
    Cancels the computation (idempotent). During the computation it stops the child process; during the data
    download it answers at once with status "running" and the job becomes "cancelled" as soon as the download ends:
    the client keeps querying GET /api/jobs/{id}. On a finished job cancelled=false.
    """
    out = await asyncio.to_thread(jobs.cancel, job_id)
    if out is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=jobs_api.JOB_UNKNOWN_DETAIL)
    return out


# Technical consensus: every request may download three series in the same thread pool as the bot. At most
# RATING_MAX_CONCURRENT together; beyond that, 503 with Retry-After (slot taken and left in the computation's thread,
# like the studies: a cancelled request does not free it before the downloads finish).
from web.rating import RATING_BUSY_DETAIL, RATING_MAX_CONCURRENT  # noqa: E402

_RATING_GATE = threading.BoundedSemaphore(RATING_MAX_CONCURRENT)
_rating_errors: set[str] = set()     # types of consensus download errors already written to the log (one per type)


@app.get("/api/rating", tags=["strategy"])
async def technical_rating(
    symbol: str | None = Query(None, description="Symbol (1-20 characters). Default: the bot's symbol"),
    timeframes: str | None = Query(None, description="15m, 1h and/or 1d separated by commas. Empty: all"),
) -> dict:
    """
    Technical summary by consensus: 21 indicators vote on the last closed
    candle of each timeframe, plus the pivots from the last closed daily candle. Light computation:
    outside the studies' lock, but at most 2 requests together (beyond that: 503 with Retry-After). The data
    comes from a separate fetcher (`engine.rating_fetcher`, 5-minute cache), so the source
    of the bot's last download does not change. A timeframe that is not downloaded stays `available: false`
    with the reason; invalid parameters → 422 with the same text as the serverless site (`web/rating.py`).
    """
    from strategy.rating import TIMEFRAME_PERIODS
    from web.rating import download_reason, parse_rating_query, rating_response

    def _job() -> dict:
        sym, wanted = parse_rating_query(symbol, timeframes, settings.symbol)
        if not _RATING_GATE.acquire(blocking=False):
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=RATING_BUSY_DETAIL,
                                headers={"Retry-After": "5"})
        try:
            return _rate(sym, wanted)
        finally:
            _RATING_GATE.release()

    def _rate(sym: str, wanted: list) -> dict:
        now = engine._now()
        frames: dict = {}
        for tf in wanted:
            period = TIMEFRAME_PERIODS[tf]
            try:
                data, info = engine.rating_fetcher.get_ohlcv_with_info(sym, period, tf)
                frames[tf] = (data, info.source, period, info.fetched_at)
            except Exception as exc:       # network, Yahoo, unreadable data: only that timeframe is missing
                kind = type(exc).__name__
                if kind not in _rating_errors:
                    # One WARNING per type (public endpoint, the page asks for it every 5 minutes); symbol and
                    # message with %r: a newline in the symbol does not create fake lines in /api/logs.
                    _rating_errors.add(kind)
                    logger.warning("Technical consensus: %r %s not available (%s: %r); further errors of the same "
                                   "type are not repeated in the log", sym.upper(), tf, kind, str(exc)[:200])
                frames[tf] = download_reason(exc)
        return rating_response(sym, frames, now)

    return await run_job(_job, "Technical consensus")


@app.get("/api/strategies", tags=["strategy"])
async def list_strategies() -> dict:
    """
    Strategies that the backtest, the studies and the bot can use: name for the
    `strategy` parameter, label, description, studies that accept it and parameters with type, limits and default
    (the bot's: SHORT_WINDOW and LONG_WINDOW, STRATEGY_PARAMS for the bot's strategy). No computation.
    """
    return strategies_response(_strategy_defaults())


@app.get("/api/data-health", tags=["system"])
async def data_health() -> JSONResponse:
    """
    Where the bot's data comes from and how recent it is.

    Answers 503 when the bot would not send orders: mock series instead of
    Yahoo, no data, last candle too old, insufficient data
    (fewer than `engine.bars_needed` closed candles, counted on the same data with
    the engine's rule, `TradingEngine.data_readiness`) or unreadable bot
    archive (`engine.store_block`). The check after the deploy can therefore
    use `curl -f`, which fails in those cases.
    """
    from utils.data_fetcher import bar_age, max_bar_age, order_block_reason

    def _job() -> dict:
        data, info = engine.fetcher.get_ohlcv_with_info(
            settings.symbol, settings.data_period, settings.data_interval
        )
        age = bar_age(info.last_bar)
        closed, short = data.iloc[0:0], None
        if len(data):                     # without data the reason is already given by order_block_reason
            try:
                # Same rule as the cycle (TradingEngine.data_readiness): index, closed candles, minimum.
                closed, short = engine.data_readiness(data, info)
            except ValueError as exc:     # invalid index: the bot would not evaluate this data
                short = str(exc)
        # Candle quality: suspends the orders only with DATA_QUALITY_BLOCK, as in the cycle.
        quality = engine.candle_quality(data, closed, info.source)
        # An unreadable archive (STATE_DB_PATH) also suspends the orders: same reason as the cycle.
        blocked = "; ".join(r for r in (order_block_reason(info), short, engine.store_block,
                                        engine.quality_block(quality)) if r) or None
        return {
            **info.to_dict(),
            "age_seconds": round(age.total_seconds()) if age is not None else None,
            "max_age_seconds": round(max_bar_age(info.interval).total_seconds()),
            "closed_bars": int(len(closed)),
            "bars_needed": engine.bars_needed,
            "orders_blocked": blocked,
            "ok": blocked is None,
            "quality": quality,
        }

    body = await run_job(_job, "Data check")
    return JSONResponse(body, status_code=200 if body["ok"] else 503)


@app.get("/api/logs", tags=["system"])
async def get_logs(
    limit: int = Query(100, ge=1, le=500),
    level: str | None = Query(None, pattern=r"^(DEBUG|INFO|WARNING|ERROR|CRITICAL)$"),
) -> list[dict]:
    return memory_handler.get_logs(limit=limit, level=level)


if __name__ == "__main__":  # direct start: `python main.py`
    import os

    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=int(os.getenv("PORT", "10000")))
