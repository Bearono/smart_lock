"""Durable, at-most-once actuation with independently retryable receipts.

Drivers must bound their I/O and return observed state, never desired state.
An interrupted actuation is deliberately not resumed: its outcome is unknown.
"""

from contextlib import closing
import logging
import math
from pathlib import Path
import re
import sqlite3
import time
from threading import Lock
from typing import Protocol

logger = logging.getLogger(__name__)
STATES = frozenset({"LOCKED", "UNLOCKED"})
RETENTION_SECONDS = 86400


class Actuator(Protocol):
    def set_state(self, target: str) -> None: ...

    def read_state(self) -> str: ...


def command_receipt(command, value):
    """Validate the actuator's immutable command observation, including older receipts."""
    if not isinstance(value, dict):
        raise ValueError("Invalid simulated command receipt")
    observed, timestamp = value.get("reported_status"), value.get("executed_at")
    status = "executed" if observed == command["target_status"] else "failed"
    if (
        value.get("id") != command["id"]
        or value.get("target_status", command["target_status"]) != command["target_status"]
        or value.get("execution_mode") != "SIMULATED"
        or value.get("status") != status
        or observed not in ("LOCKED", "UNLOCKED", "UNKNOWN")
        or (
            timestamp is not None
            and (type(timestamp) not in (int, float) or not 0 <= timestamp < command["expires_at"])
        )
    ):
        raise ValueError("Simulated command receipt mismatch")
    # Legacy records lack an execution time. A feedback_lost receipt proves
    # that the simulator processed the command, but not the bolt position.
    if timestamp is None or observed == "UNKNOWN":
        return "unconfirmed", observed, "COMMAND_INTERRUPTED", None
    return status, observed, None if status == "executed" else "FEEDBACK_MISMATCH", timestamp


class ActuatorUnavailableError(RuntimeError):
    pass


class ReceiptRejected(Exception):
    """The backend explicitly rejected this command's receipt."""

    def __init__(self, status_code):
        super().__init__(f"Command receipt rejected (HTTP {status_code})")
        self.status_code = status_code


class UnavailableActuator:
    configured = False
    execution_mode = "UNKNOWN"

    def set_state(self, target):
        raise ActuatorUnavailableError("No actuator driver configured")

    def read_state(self):
        return "UNKNOWN"


class CommandExecutor:
    def __init__(self, transmitter, actuator: Actuator, journal_path, clock=time.time):
        self.transmitter = transmitter
        self.actuator = actuator
        self.path = Path(journal_path)
        self.clock = clock
        self.lock = Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS executions (
                id TEXT PRIMARY KEY, target TEXT NOT NULL, expires REAL NOT NULL,
                status TEXT NOT NULL, observed TEXT NOT NULL DEFAULT 'UNKNOWN',
                delivered INTEGER NOT NULL DEFAULT 0)""")
            columns = {row[1] for row in connection.execute("PRAGMA table_info(executions)")}
            if "sim_collected" not in columns:
                connection.execute(
                    "ALTER TABLE executions ADD COLUMN sim_collected INTEGER NOT NULL DEFAULT 0"
                )
            if "last_try" not in columns:
                connection.execute(
                    "ALTER TABLE executions ADD COLUMN last_try REAL NOT NULL DEFAULT 0"
                )
            if "executed_at" not in columns:
                connection.execute("ALTER TABLE executions ADD COLUMN executed_at REAL")
            if "failure_reason" not in columns:
                connection.execute("ALTER TABLE executions ADD COLUMN failure_reason TEXT")
            if "execution_mode" not in columns:
                connection.execute(
                    "ALTER TABLE executions ADD COLUMN execution_mode TEXT NOT NULL DEFAULT 'UNKNOWN'"
                )

            # The journal retains completed actions across restarts. Keep the
            # three polling queues small even when the history is large.
            connection.executescript("""
                CREATE INDEX IF NOT EXISTS ix_execution_recovery ON executions(last_try, expires)
                    WHERE status='executing' AND execution_mode='SIMULATED';
                CREATE INDEX IF NOT EXISTS ix_execution_confirmation ON executions(last_try, expires)
                    WHERE delivered=1 AND execution_mode='SIMULATED' AND sim_collected=0;
                CREATE INDEX IF NOT EXISTS ix_execution_delivery ON executions(last_try, expires)
                    WHERE delivered=0 AND status!='executing';
                CREATE INDEX IF NOT EXISTS ix_execution_expiry ON executions(expires);
            """)

    def _connect(self):
        # Autocommit makes every journal transition durable before external I/O.
        return closing(sqlite3.connect(self.path, timeout=5, isolation_level=None))

    def _execute(self, command):
        if not isinstance(command, dict):
            raise ValueError("Command must be an object")
        command_id = command.get("id")
        target, expires = command.get("target_status"), command.get("expires_at")
        if (
            not isinstance(command_id, str)
            or not re.fullmatch(r"[0-9a-f]{32}", command_id)
            or not isinstance(target, str)
            or target not in STATES
            or type(expires) not in (int, float)
            or (type(expires) is float and not math.isfinite(expires))
        ):
            raise ValueError("Invalid command fields")
        now = self.clock()
        if expires <= now:
            return
        if expires > now + 60:
            raise ValueError("Command lifetime exceeds allowed clock skew")
        with self._connect() as connection:
            mode = getattr(self.actuator, "execution_mode", "UNKNOWN")
            if mode not in ("PHYSICAL", "SIMULATED"):
                mode = "UNKNOWN"
            inserted = connection.execute(
                "INSERT OR IGNORE INTO executions(id,target,expires,status,execution_mode) VALUES(?,?,?,'executing',?)",
                (command_id, target, expires, mode),
            ).rowcount
            if not inserted:
                previous = connection.execute(
                    "SELECT target,expires FROM executions WHERE id=?", (command_id,)
                ).fetchone()
                if previous != (target, expires):
                    raise ValueError("Command ID reused with different payload")
                return
        status, observed, reason, executed_at = "failed", "UNKNOWN", "ACTUATION_FAILED", None
        try:
            if self.clock() < expires:
                execute = getattr(type(self.actuator), "execute_command", None)
                if execute is not None:
                    status, observed, reason, executed_at = command_receipt(
                        command, execute(self.actuator, command)
                    )
                else:
                    self.actuator.set_state(target)
                    # Once the driver returns, missing or late feedback cannot
                    # distinguish an interrupted action from a completed one.
                    status, reason = "unconfirmed", "COMMAND_INTERRUPTED"
                    reading = self.actuator.read_state()
                    observed = (
                        reading if isinstance(reading, str) and reading in STATES else "UNKNOWN"
                    )
                    feedback_at = self.clock()
                    if observed == target and feedback_at < expires:
                        status, reason, executed_at = "executed", None, feedback_at
                    elif observed in STATES and feedback_at < expires:
                        status, reason = "failed", "FEEDBACK_MISMATCH"
        except ActuatorUnavailableError:
            if status != "unconfirmed":
                reason = "ACTUATOR_UNAVAILABLE"
        except Exception:
            logger.exception("Command execution interrupted: %s", command_id)
            if getattr(type(self.actuator), "lookup_receipt", None) is not None:
                # The simulator may have committed before the connection failed.
                # Only retrieve that immutable receipt; never retransmit actuation.
                return
        self._record(command_id, status, observed, reason, executed_at)

    def _record(self, command_id, status, observed, reason, executed_at):
        with self._connect() as connection:
            connection.execute(
                "UPDATE executions SET status=?,observed=?,failure_reason=?,executed_at=? WHERE id=? AND status='executing'",
                (status, observed, reason, executed_at, command_id),
            )

    def _recover(self, now):
        with self._connect() as connection:
            connection.execute(
                "UPDATE executions SET status='unconfirmed',failure_reason='COMMAND_INTERRUPTED' WHERE status='executing' AND execution_mode!='SIMULATED' AND expires<=?",
                (now,),
            )
            interrupted = connection.execute(
                "SELECT id,target,expires FROM executions WHERE status='executing' AND execution_mode='SIMULATED' ORDER BY last_try,expires LIMIT 1"
            ).fetchall()
            for command_id, _, _ in interrupted:
                connection.execute("UPDATE executions SET last_try=? WHERE id=?", (now, command_id))
        lookup = getattr(type(self.actuator), "lookup_receipt", None)
        if lookup is None:
            return
        for command_id, target, expires in interrupted:
            command = dict(id=command_id, target_status=target, expires_at=expires)
            try:
                receipt = lookup(self.actuator, command)
                if receipt is not None:
                    self._record(command_id, *command_receipt(command, receipt))
                elif now >= expires:
                    self._record(command_id, "unconfirmed", "UNKNOWN", "COMMAND_INTERRUPTED", None)
            except Exception:
                logger.warning("Simulated receipt lookup deferred: %s", command_id)

    def _confirm_collected(self, now):
        confirm = getattr(type(self.actuator), "confirm_receipt", None)
        if not confirm:
            return
        with self._connect() as connection:
            row = connection.execute(
                "SELECT id FROM executions WHERE delivered=1 AND execution_mode='SIMULATED' AND sim_collected=0 ORDER BY last_try,expires LIMIT 1"
            ).fetchone()
            if row is None:
                return
            connection.execute("UPDATE executions SET last_try=? WHERE id=?", (now, row[0]))
        try:
            confirm(self.actuator, row[0])
        except Exception:
            logger.warning("Simulator receipt confirmation deferred: %s", row[0])
            return
        with self._connect() as connection:
            connection.execute("UPDATE executions SET sim_collected=1 WHERE id=?", row)

    def _deliver(self):
        now = self.clock()
        self._recover(now)
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM executions WHERE (delivered=-1 OR (delivered=1 AND (execution_mode!='SIMULATED' OR sim_collected=1))) AND expires<?",
                (now - RETENTION_SECONDS,),
            )
            receipts = connection.execute(
                "SELECT id,status,observed,failure_reason,execution_mode,executed_at,expires FROM executions WHERE delivered=0 AND status!='executing' ORDER BY last_try,expires LIMIT 1"
            ).fetchall()
            for record in receipts:
                connection.execute("UPDATE executions SET last_try=? WHERE id=?", (now, record[0]))
        for command_id, status, observed, reason, mode, executed_at, expires in receipts:
            delivered = 1
            try:
                self.transmitter.acknowledge_command(
                    command_id,
                    status,
                    observed,
                    failure_reason=reason,
                    execution_mode=mode,
                    **({"executed_at": executed_at} if executed_at is not None else {}),
                )
            except ReceiptRejected as exc:
                if (
                    exc.status_code == 409
                    and status == "executed"
                    and executed_at is None
                    and now >= expires
                ):
                    # A pre-upgrade journal never recorded an execution time. If the
                    # server could not accept its late success, report the uncertainty.
                    with self._connect() as connection:
                        connection.execute(
                            "UPDATE executions SET status='unconfirmed',failure_reason='COMMAND_INTERRUPTED' WHERE id=? AND delivered=0",
                            (command_id,),
                        )
                    continue
                delivered = -1
                logger.error(
                    "Server rejected command receipt %s (HTTP %s)", command_id, exc.status_code
                )
            except Exception:
                # Session setup and proxies can return the same HTTP codes as /ack.
                logger.warning("Command receipt deferred: %s", command_id)
                continue
            with self._connect() as connection:
                connection.execute(
                    "UPDATE executions SET delivered=? WHERE id=?", (delivered, command_id)
                )
        self._confirm_collected(now)

    def run_once(self):
        with self.lock:
            try:
                payload = self.transmitter.sync_lock()  # Authenticated by transmitter.
                if not isinstance(payload, dict) or "command" not in payload:
                    raise ValueError("Invalid sync response")
                if payload["command"] is not None:
                    self._execute(payload["command"])
            finally:
                # A sync outage must not prevent delivery of existing receipts.
                self._deliver()
