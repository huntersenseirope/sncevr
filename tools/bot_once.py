# free signals: https://194-242-56-10.sslip.io/m/gh
"""
tools/bot_once.py
=================
One bot cycle with state on disk: it is the bot when it runs on GitHub Actions
(without a VM), once an hour.

    python -m tools.bot_once --state-dir state

Reads from `state/` the paper broker's ledger and the previous state, runs one
`TradingEngine` cycle (data -> signal -> order), then rewrites:

* `broker.json`  full state of the PaperBroker (verified on load)
* `status.json`  like `/api/status`, plus `mode` and the total number of cycles
* `logs.json`    latest logs, like `/api/logs`
* `equity.csv`   one row per cycle: time, price, equity, position, action

The dashboard on GitHub Pages publishes these files. With `BOT_ENABLED=false` the
cycle is skipped but the state is rewritten (STOPPED badge). Exits with 1 if the cycle
fails, after saving the state with the error.

Long-suspended orders: `blocked_cycles` in status.json counts the consecutive cycles
with suspended orders (fallback or old mock data, insufficient data) and
goes back to 0 at the first valid cycle. When it reaches `BLOCKED_CYCLES_LIMIT` (6), and then
every `BLOCKED_REPEAT_EVERY` (24) cycles, once the state is saved the program writes an
`::error::` line and exits with `BLOCKED_EXIT_CODE` (3), so the run turns red and GitHub
sends the e-mail; in the other still-suspended cycles it writes only `::warning::`. An error
(1) takes precedence. An invalid `blocked_cycles` restarts from 0 with a warning.

Protections (`RISK_*`): their state (peak, pause, stop triggered) passes from one run
to the next in `status.json` (`risk_state`, only if on). An unreadable `risk_state` does not
stop the bot: the protections restart from zero (peak from the current equity, no pause) with a
`::warning::` in the run and a notice in the logs. A pause never counts among the suspended cycles.

Blocking new BUYs for candle quality (`DATA_QUALITY_BLOCK=true`): how long it has lasted
(`quality_blocked_since`) and the last alert (`quality_alerted_at`) pass from one run to the next in
`status.json`, like `entry_await_cross`, and are there only with the block on. If new BUYs stay suspended
for more than 2 hours the bot writes a `::warning::` (yellow notice, not a red run), then every 2 hours. It never counts
among the suspended cycles (`blocked_cycles`): exits go through. Unreadable values restart from zero with a
`::warning::`.

Everything the cycle writes to stdout (logs included) sits between `::stop-commands::`
and the token that re-enables GitHub Actions commands: text in the logs cannot
become a command. The bot's annotations are written afterwards.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils.logger import InMemoryLogHandler, get_logger, setup_logging  # noqa: E402

# `config.py` validates the configuration already at import (`settings = Settings()`): a wrong
# value (for example SLIPPAGE_BPS=abc) must not kill the process before the error has been
# written to status.json, otherwise the page shows the last good state.
# Only the `config` error is an «invalid configuration»: a ValueError that arises while importing
# the engine or the broker is a code defect and must surface as it is.
_CONFIG_ERROR: Exception | None = None
try:
    from config import Settings  # noqa: E402
except ValueError as _exc:
    Settings = TradingEngine = PaperBroker = strategy_log_line = parse_uncertain_symbols = None  # type: ignore[assignment,misc]
    _CONFIG_ERROR = _exc
if _CONFIG_ERROR is None:
    from core.engine import TradingEngine, strategy_log_line  # noqa: E402
    from core.pipeline import parse_uncertain_symbols  # noqa: E402
    from execution.broker import PaperBroker  # noqa: E402

logger = get_logger("bot_once")
MAX_LOGS = 300
BLOCKED_CYCLES_LIMIT = 6      # 6 consecutive hourly cycles with suspended orders = 6 hours without trading
BLOCKED_EXIT_CODE = 3
BLOCKED_REPEAT_EVERY = 24     # after the first, a red run (and an e-mail) per day for as long as it lasts
EQUITY_FIELDS = ["timestamp", "price", "cash", "equity", "position", "action", "data_source", "orders_blocked"]
# Reason of the executed order when it is not the signal (protections stop, "risk_stop_loss"):
# a column at the end, added to the file only the first time it is needed (with protections off the file
# stays the usual one).
EQUITY_REASON = "order_reason"


def _append_equity(path: Path, row: dict) -> None:
    """
    Appends a row to equity.csv. The columns are the file's (or `EQUITY_FIELDS` for a new
    file); if the row has an `order_reason` and the file does not have the column yet, the file is rewritten
    once with the column at the end (empty in the earlier rows).
    """
    reason = row.get(EQUITY_REASON) or ""
    fields = list(EQUITY_FIELDS)
    rows: list[dict] | None = None
    if path.exists():
        with path.open(newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            fields = list(reader.fieldnames or EQUITY_FIELDS)
            if reason and EQUITY_REASON not in fields:
                rows = list(reader)
    if reason and EQUITY_REASON not in fields:
        fields.append(EQUITY_REASON)
    if rows is not None:                                   # migration: only once
        tmp = path.with_suffix(path.suffix + ".tmp")
        with tmp.open("w", newline="", encoding="utf-8") as fh:
            # extrasaction="ignore": a row longer than the header (None key) does not block.
            w = csv.DictWriter(fh, fieldnames=fields, restval="", extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        tmp.replace(path)
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, restval="", extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow({**row, EQUITY_REASON: reason})


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def _read_logs(state_dir: Path) -> tuple[list, str | None]:
    """
    Saved logs and, if `logs.json` is unreadable or not a list, the reason:
    in that case it restarts from an empty ledger (logs are only a diary).
    """
    try:
        logs = _read_json(state_dir / "logs.json", [])
        if not isinstance(logs, list):
            raise ValueError(f"a list was expected, found {type(logs).__name__}")
        return logs, None
    except ValueError as exc:      # JSONDecodeError and UnicodeDecodeError are ValueError
        return [], f"{type(exc).__name__}: {exc}"


def _count(prev: dict, name: str) -> int:
    """Non-negative counter of status.json (0 if missing: state from an earlier version)."""
    value = prev.get(name, 0)
    if not (isinstance(value, int) and not isinstance(value, bool) and value >= 0):
        raise ValueError(f"status.json: {name} must be a non-negative integer, found {value!r}")
    return value


def _saved_quality_reasons(prev: dict) -> tuple[list | None, str | None]:
    """
    Latest reasons of the quality block (`data.quality.block_reasons`) saved in status.json and, if the shape
    is wrong, the problem. Absent fields (earlier state or no cycle) are not a problem.
    """
    from core.engine import QUALITY_BLOCK_REASONS

    data = prev.get("data")
    if data is None:
        return None, None
    if not isinstance(data, dict):
        return None, f"data must be an object, found {type(data).__name__}"
    quality = data.get("quality")
    if quality is None:
        return None, None
    if not isinstance(quality, dict):
        return None, f"data.quality must be an object, found {type(quality).__name__}"
    reasons = quality.get("block_reasons")
    if reasons is None:
        return None, None
    if not (isinstance(reasons, list) and all(r in QUALITY_BLOCK_REASONS for r in reasons)):
        return None, f"data.quality.block_reasons not valid ({reasons!r})"
    return reasons, None


def _annotation(text: str) -> str:
    """Safe text for a GitHub Actions command (`::error::`): no raw newlines or `%`."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _saved_exits_status(engine, saved) -> dict | None:
    """
    `strategy_exits` of /api/status recomputed from the exits state that stays on disk (`saved`, the
    `strategy_exit` of the last saved signal), when broker.json is not rewritten and the in-memory state
    (an exit never saved) does not count.
    """
    from core.pipeline import StrategyExits

    exits = StrategyExits.from_params(engine.strategy.params)
    if exits is None:
        return None
    state = saved.get("state") if isinstance(saved, dict) else None
    if state is not None:
        try:
            exits.load_state(state)
        except ValueError as exc:
            exits.note = f"state of the strategy exits unreadable ({exc}): it is rebuilt"
    return exits.status()


def _write_json(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, default=str, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def _fail_before_cycle(state_dir: Path, handler: InMemoryLogHandler, error: str) -> int:
    """
    Cycle not run (invalid configuration or state): the account is not
    touched, the error goes to status.json and the page's logs, the run exits with 1.
    """
    logger.error(error)
    logging.getLogger().removeHandler(handler)
    try:
        prev = json.loads((state_dir / "status.json").read_text(encoding="utf-8"))
        assert isinstance(prev, dict)
    except Exception:
        prev = {}
    prev.update({"mode": "github-actions", "running": False, "last_error": error,
                 "written_at": datetime.now(timezone.utc).isoformat()})
    _write_json(state_dir / "status.json", prev)
    logs, _ = _read_logs(state_dir)
    _write_json(state_dir / "logs.json", (logs + handler.get_logs(limit=MAX_LOGS))[-MAX_LOGS:])
    return 1


def run(state_dir: Path, enabled: bool, annotations: list | None = None) -> int:
    """
    One cycle with state on disk; returns the exit code. The annotations for GitHub
    Actions (level, text) go to `annotations` if present (`main` writes them), otherwise to stdout.
    """
    state_dir.mkdir(parents=True, exist_ok=True)
    handler = InMemoryLogHandler(capacity=MAX_LOGS)
    try:
        if _CONFIG_ERROR is not None:
            raise _CONFIG_ERROR
        cfg = Settings()
    except ValueError as exc:  # invalid environment variable (FEE_BPS, SLIPPAGE_BPS)
        setup_logging("INFO")      # not LOG_LEVEL: that one might be wrong too
        logging.getLogger().addHandler(handler)
        return _fail_before_cycle(state_dir, handler, f"Invalid configuration, cycle not run: {exc}")
    try:
        setup_logging(cfg.log_level)
        bad_level = None
    except (ValueError, TypeError):
        setup_logging("INFO")
        bad_level = cfg.log_level
    logging.getLogger().addHandler(handler)
    if bad_level is not None:
        logger.warning("Invalid LOG_LEVEL=%r: using INFO.", bad_level)

    try:
        prev = _read_json(state_dir / "status.json", {})
        # valid JSON but of the wrong shape ([1, 2], "cycles": "abc", "last_rejection": 5):
        # it is an invalid state like the others, to be written on the page, not an error further on.
        if not isinstance(prev, dict):
            raise ValueError(f"status.json must contain an object, found {type(prev).__name__}")
        prev_cycles = _count(prev, "cycles")
        try:
            prev_blocked = _count(prev, "blocked_cycles")
        except ValueError as exc:    # the counter is only a warning: it must not stop the bot
            logger.warning("%s: blocked_cycles restarts from 0.", exc)
            prev_blocked = 0
        # Symbols blocked by an uncertain outcome: wrong shape = invalid state, cycle not run.
        prev_uncertain = parse_uncertain_symbols(prev.get("uncertain_symbols"))
        prev_kill = prev.get("kill_switch", False)      # absent = off, non-boolean = error
        if not isinstance(prev_kill, bool):
            raise ValueError(f"status.json: kill_switch must be true or false, found {prev_kill!r}")
        prev_rejection = prev.get("last_rejection") or None
        if prev_rejection is not None and not isinstance(prev_rejection, (list, tuple)):
            raise ValueError(f"status.json: last_rejection must be a list, found {prev_rejection!r}")
        # New account only if broker.json does not exist: a file that exists is always loaded, and an
        # «empty» one ({}, null, "") is an invalid state, not a restart from the initial capital.
        broker_path = state_dir / "broker.json"
        if broker_path.exists():
            broker = PaperBroker.from_state(json.loads(broker_path.read_text(encoding="utf-8")))
        else:
            broker = PaperBroker(initial_cash=cfg.initial_capital, fee_bps=cfg.fee_bps,
                                 slippage_bps=cfg.slippage_bps)
        loaded_state = broker.to_state()   # the account as it is on disk (or new), before the cycle
        # For the next orders the configuration's commission and slippage apply, even if
        # the state was born with other values: the saved orders do not change (see set_costs).
        for name, (old, new) in broker.set_costs(fee_bps=cfg.fee_bps, slippage_bps=cfg.slippage_bps).items():
            logger.info("Paper broker: %s from %s to %s bps for the next orders (%s).",
                        name, old, new, name.upper())
    except Exception as exc:  # unreadable JSON, altered or inconsistent ledger
        # The account is not touched (no restart from zero): the error goes on the page and the run fails.
        return _fail_before_cycle(
            state_dir, handler, f"Invalid saved state, cycle not run: {type(exc).__name__}: {exc}")
    try:
        engine = TradingEngine(cfg, broker=broker)
    except Exception as exc:  # inconsistent windows, unknown DATA_SOURCE, ...
        return _fail_before_cycle(
            state_dir, handler,
            f"Invalid configuration, cycle not run: {type(exc).__name__}: {exc}")
    # Like the continuous cycle's `_loop`: the logs of the no-VM mode also say which strategy is running.
    logger.info("%s", strategy_log_line(engine))
    warnings: list[str] = []      # ::warning:: annotations to write at the end (commands re-enabled)
    risk_prev = prev.get("risk_state")
    if engine.protection is not None and risk_prev is not None:
        try:
            engine.protection.load_state(risk_prev)
        except (ValueError, TypeError) as exc:
            # Only a diary of the protections: restarting from zero is prudent (no pause in progress
            # gets lost silently: the warning and the logs say so), stopping the bot does not.
            note = f"status.json: risk_state unreadable ({exc}): the protections restart from zero."
            logger.warning("%s", note)
            warnings.append(note)
    engine.executor.uncertain_symbols = prev_uncertain
    engine.kill_switch = prev_kill
    if engine.approvals is not None:
        # Waiting orders from the previous cycle (status.json); there is no Telegram polling here, so no
        # tap can arrive: the expired ones are closed (and the first cycle does it), none goes out by itself.
        engine.approvals.load_state(prev.get("approvals"))
        logger.warning("BOT_MODE=approval: the bot on GitHub Actions has no Telegram polling, so no "
                       "new strategy order (BUY and sales) is proposed; protections and the protections' "
                       "exits stay active. Approval works only on the VM or on Render.")
    engine.cycles = prev_cycles
    engine.started_at = prev.get("started_at") or datetime.now(timezone.utc).isoformat()
    engine.last_run_at = prev.get("last_run_at")
    engine.last_signal = prev.get("last_signal")
    if prev_rejection:
        engine._last_rejection = tuple(prev_rejection)
    if cfg.entry_after_new_cross:
        # ENTRY_AFTER_NEW_CROSS: every run is a new process, but not a «start» of the bot. The wait for
        # the cross passes through status.json; in an earlier state, without the field, it is inferred from the last
        # saved signal (a 0 on good data has already armed the cross). Without state it is the first start.
        saved = prev.get("entry_await_cross")
        if isinstance(saved, bool):
            engine._await_cross = saved
        elif isinstance(prev.get("last_signal"), dict):
            last = prev["last_signal"]
            engine._await_cross = not (last.get("signal") == 0 and not last.get("orders_blocked"))
    if cfg.data_quality_block:
        # Candle quality block: since when it lasts, last alert and last reasons, from status.json.
        # Values of the wrong shape do not stop the bot: it restarts from zero with a warning.
        reasons, problem = _saved_quality_reasons(prev)
        try:
            note = engine.restore_quality_block(prev.get("quality_blocked_since"), prev.get("quality_alerted_at"),
                                                reasons)
        except Exception as exc:     # defense: the state is only a diary of the block
            engine.restore_quality_block(None, None)
            note = f"{type(exc).__name__}: {exc}"
        note = "; ".join(n for n in (problem, note) if n)
        if note:
            note = f"status.json: {note}: the candle quality block restarts from zero."
            logger.warning("%s", note)
            warnings.append(note)
    # Read before the cycle, with the log collector still active: if logs.json is damaged
    # the warning ends up in the new ledger and the run does not fail after having already traded.
    old_logs, logs_problem = _read_logs(state_dir)
    if logs_problem:
        logger.warning("logs.json not readable (%s): the log record restarts empty.", logs_problem)

    code, error = 0, None
    try:
        if enabled:
            engine.run_cycle()
        else:
            logger.info("Bot disabled (BOT_ENABLED=false): cycle skipped.")
    except Exception as exc:
        code, error = 1, f"{type(exc).__name__}: {exc}"
        logger.error("Cycle failed: %s", error)
    # Consecutive cycles with suspended orders: it changes only if the cycle really ran (not with the bot
    # disabled or with a failed cycle, which say nothing about the data).
    blocked_cycles, blocked_alert, red = prev_blocked, None, False
    if enabled and engine.cycles > prev_cycles:
        # Only real suspensions: the candle quality block (DATA_QUALITY_BLOCK) stops only
        # new BUYs and lets exits through, so the bot trades and it is not a «suspended» cycle.
        reason = getattr(engine, "last_hard_block", (engine.last_signal or {}).get("orders_blocked"))
        blocked_cycles = prev_blocked + 1 if reason else 0
        if reason and blocked_cycles >= BLOCKED_CYCLES_LIMIT:
            # Red run (GitHub e-mail) at the sixth cycle and then every 24; in the others only a warning.
            red = (blocked_cycles - BLOCKED_CYCLES_LIMIT) % BLOCKED_REPEAT_EVERY == 0
            blocked_alert = (f"Orders suspended for {blocked_cycles} cycles in a row: the bot is not trading "
                                                          f"({reason}). See “Bot status” on the page.")
            (logger.error if red else logger.warning)("%s", blocked_alert)
    if enabled and engine.cycles > prev_cycles and getattr(engine, "quality_alert", None):
        # New BUYs suspended for more than 2 hours (DATA_QUALITY_BLOCK): yellow notice, the bot trades (exits go through).
        warnings.append(f"{engine.quality_alert}. See “Bot status” on the page.")
    # Last defense before overwriting the account: the state to save must reload. If
    # it does not reload, broker.json stays as before and the run fails with the error on the page.
    broker_state = None
    try:
        try:
            broker_state = broker.to_state()
            PaperBroker.from_state(json.loads(json.dumps(broker_state)))
        except Exception as exc:
            broker_state = None
            code = 1
            problem = f"Broker state not saved (it would not reload): {type(exc).__name__}: {exc}"
            sig = engine.last_signal if engine.cycles > prev_cycles else None
            order = (sig or {}).get("order")
            if order:
                # This cycle's order exists only in memory: the page must not present it as done.
                outcome = {"filled": "executed", "rejected": "rejected"}.get(order.get("status"), "sent")
                note = (f"{order.get('side')} {order.get('quantity')} {order.get('symbol')} "
                                                f"{outcome} in memory but not saved: invalid broker state")
                problem += f"; this cycle's order not saved: {note}"
                # No order on the page (it does not exist on disk); `order_saved` says why it is missing.
                engine.last_signal = {**sig, "action": "HOLD", "skipped": note, "order": None,
                                      "order_saved": False}
            logger.error("%s", problem)
            error = f"{error}; {problem}" if error else problem
            # The state is built on the account left on disk (with the configuration's costs,
            # as in the cycle), not on the in-memory one that was never saved.
            try:
                saved = PaperBroker.from_state(loaded_state)
                saved.set_costs(fee_bps=cfg.fee_bps, slippage_bps=cfg.slippage_bps)
                engine.broker = saved
            except Exception as exc2:  # should not happen: the loaded state was valid
                logger.error("Account on disk cannot be reloaded for the page: %s: %s", type(exc2).__name__, exc2)

        try:
            status = engine.status()
        except Exception as exc:  # status.json and logs.json are written anyway
            code = 1
            problem = f"Bot status cannot be computed: {type(exc).__name__}: {exc}"
            logger.error("%s", problem)
            error = f"{error}; {problem}" if error else problem
            status = {k: v for k, v in prev.items() if k not in {"last_error", "written_at"}}
            status.update({"cycles": engine.cycles, "last_run_at": engine.last_run_at,
                           "last_signal": engine.last_signal})
            try:
                status["account"] = PaperBroker.from_state(broker_state or loaded_state).get_account()
            except Exception:
                status["account"] = prev.get("account")
    finally:
        logging.getLogger().removeHandler(handler)

    # The rejected BUY's memory goes with the account: if broker.json is not rewritten the earlier
    # one stays, otherwise the next cycle would skip a BUY never rejected by the on-disk account (or it would
    # repeat one, if a BUY executed only in memory had cleared it).
    rejection = engine._last_rejection if broker_state is not None else prev_rejection
    # The protections' state goes with the account, like the rejection memory: if broker.json is not
    # rewritten (order only in memory, for example a stop) the earlier one stays.
    status.pop("risk_state", None)
    if engine.protection is not None:
        risk_state = engine.protection.to_state() if broker_state is not None else risk_prev
        if risk_state is not None:
            status["risk_state"] = risk_state
    # Blocked symbols: always the engine's, they do not go with the account: more blocking, never less.
    status.update(engine.controls_status())
    if engine.approvals is not None:
        status["approvals"] = engine.approvals.to_state()      # as in the archive
    status.update({
        "running": enabled,
        "mode": "github-actions",
        "schedule": os.getenv("BOT_SCHEDULE", "every hour"),
        "last_error": error or status.get("last_error"),
        "last_rejection": list(rejection) if rejection else None,
        "blocked_cycles": blocked_cycles,
        "written_at": datetime.now(timezone.utc).isoformat(),
    })
    # The strategy exits' state also goes with the account: with broker.json rewritten it is the engine's
    # real one, even if the cycle failed after an exit; without it, the last saved signal's stays.
    sig = status.get("last_signal")
    if getattr(engine, "exits", None) is not None:
        if broker_state is not None:
            if engine.cycles == prev_cycles or not isinstance(sig, dict):
                # Cycle failed (or not run): the engine's state, even if last_signal was null (status.json
                # lost). So a state rebuilt in this cycle is not rebuilt again skipping a candle.
                engine._load_exits()
                base = sig if isinstance(sig, dict) else {}
                status["last_signal"] = {**base, "strategy_exit": {"state": engine.exits.to_state(), "fired": None}}
        else:
            old = prev.get("last_signal")
            old = old.get("strategy_exit") if isinstance(old, dict) else None
            if isinstance(sig, dict):
                sig = {k: v for k, v in sig.items() if k != "strategy_exit"}
                if old is not None:
                    sig["strategy_exit"] = old
                status["last_signal"] = sig
            # `strategy_exits` at the top also says the state that is saved, not the in-memory one (exit never saved).
            status["strategy_exits"] = _saved_exits_status(engine, old)
    status.pop("entry_await_cross", None)
    status.pop("quality_blocked_since", None)
    status.pop("quality_alerted_at", None)
    if cfg.data_quality_block:
        status["quality_blocked_since"] = engine._quality_blocked_since
        status["quality_alerted_at"] = engine._quality_alerted_at
    if cfg.entry_after_new_cross:
        status["entry_await_cross"] = bool(engine._await_cross)
    if status.get("data") is None and prev.get("data"):
        status["data"] = prev["data"]          # cycle skipped: the last known provenance stays
    # False: broker.json was not rewritten and `account` is the account left on disk.
    status["broker_saved"] = broker_state is not None
    if broker_state is not None:
        _write_json(state_dir / "broker.json", broker_state)
    _write_json(state_dir / "status.json", status)
    logs = old_logs + handler.get_logs(limit=MAX_LOGS)
    _write_json(state_dir / "logs.json", logs[-MAX_LOGS:])

    # One row per cycle succeeded on real data: with the fallback mock series the price is fake.
    fallback = bool(engine.last_data_info and engine.last_data_info.mock_fallback)
    if enabled and not error and not fallback:
        acct, sig = status["account"], status["last_signal"] or {}
        order = sig.get("order") or {}
        try:
            _append_equity(state_dir / "equity.csv", {
                "timestamp": status["last_run_at"], "price": sig.get("close"), "cash": acct.get("cash"),
                "equity": acct.get("equity"), "position": acct.get("positions", {}).get(cfg.symbol, 0),
                "action": sig.get("action"), "data_source": sig.get("data_source"),
                "orders_blocked": sig.get("orders_blocked") or "",
                # Only the reason of an executed order (a rejection's is an error message).
                EQUITY_REASON: order.get("reason") if order.get("status") == "filled" else "",
            })
        except (OSError, ValueError, csv.Error) as exc:   # UnicodeDecodeError is a ValueError
            # Account and state are already saved: the equity history is only a diary. No row
            # (nor order_reason column) in this run, a warning in the run instead of a red run.
            note = (f"equity.csv unreadable ({type(exc).__name__}: {exc}): this run's row not written; "
                                        "account and state are saved. Check or rename the file.")
            logger.warning("%s", note)
            warnings.append(note)
    notes = [("warning", text) for text in warnings]
    if code == 0 and blocked_alert:
        # GitHub Actions shows it in the run; with code 3 the run turns red.
        notes.append(("error" if red else "warning", blocked_alert))
    for note in notes:
        if annotations is None:
            print(f"::{note[0]}::{_annotation(note[1])}", flush=True)
        else:
            annotations.append(note)
    if code == 0 and blocked_alert:
        return BLOCKED_EXIT_CODE if red else 0
    return code


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="One bot cycle with state on disk (GitHub Actions).")
    ap.add_argument("--state-dir", type=Path, default=Path("state"))
    args = ap.parse_args(argv)
    enabled = os.getenv("BOT_ENABLED", "true").strip().lower() not in {"false", "0", "no", "off"}
    # GitHub Actions commands off while the cycle writes the logs: a reason with «\n::error::»
    # stays text. The token is random, so no log can re-enable them early.
    token = secrets.token_hex(16)
    annotations: list = []
    print(f"::stop-commands::{token}", flush=True)
    try:
        code = run(args.state_dir, enabled, annotations)
    except Exception:
        # Traceback in the logs now, with the commands still off: after «::<token>::» it would be active.
        logger.exception("Unexpected bot_once error: state possibly not written.")
        code = 1
    finally:
        sys.stderr.flush()
        print(f"::{token}::", flush=True)
    for level, text in annotations:
        print(f"::{level}::{_annotation(text)}", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
