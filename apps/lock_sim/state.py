"""Transactional simulated bolt state. This module never claims a physical sensor."""

from contextlib import closing
from pathlib import Path
import re
import sqlite3
import time
import uuid

MODES = ("normal", "jammed", "feedback_lost")
RELOCK_SECONDS = 5


class StateStore:
    def __init__(self, path, clock=time.time):
        self.path, self.clock = Path(path), clock
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "CREATE TABLE IF NOT EXISTS bolt (id INTEGER PRIMARY KEY CHECK(id=1), state TEXT NOT NULL, fault TEXT NOT NULL)"
            )
            db.execute("INSERT OR IGNORE INTO bolt(id,state,fault) VALUES (1,'LOCKED','normal')")
            if "relock_at" not in {row[1] for row in db.execute("PRAGMA table_info(bolt)")}:
                db.execute("ALTER TABLE bolt ADD COLUMN relock_at REAL")
            self._restore_relock(db)
            db.execute(
                "CREATE TABLE IF NOT EXISTS commands (id TEXT PRIMARY KEY, target TEXT NOT NULL, expires REAL NOT NULL, observed TEXT NOT NULL, executed_at REAL)"
            )
            if "executed_at" not in {
                column[1] for column in db.execute("PRAGMA table_info(commands)")
            }:
                db.execute("ALTER TABLE commands ADD COLUMN executed_at REAL")
            if "collected_at" not in {row[1] for row in db.execute("PRAGMA table_info(commands)")}:
                db.execute("ALTER TABLE commands ADD COLUMN collected_at REAL")
            db.execute(
                "CREATE TABLE IF NOT EXISTS nonces (nonce TEXT PRIMARY KEY, expires REAL NOT NULL)"
            )

            db.execute("CREATE INDEX IF NOT EXISTS ix_sim_nonce_expiry ON nonces(expires)")
            db.execute("CREATE INDEX IF NOT EXISTS ix_sim_collected ON commands(collected_at)")

    def connect(self):
        return closing(sqlite3.connect(self.path, timeout=3))

    def _restore_relock(self, db):
        # A missing sensor reading does not prevent the bolt from moving.
        # Keep any existing deadline, even if it is already due.
        db.execute(
            "UPDATE bolt SET relock_at=? "
            "WHERE state='UNLOCKED' AND fault!='jammed' AND relock_at IS NULL",
            (self.clock() + RELOCK_SECONDS,),
        )

    def _relock(self, db, now):
        due = db.execute(
            "SELECT state,fault FROM bolt WHERE id=1 AND relock_at<=?", (now,)
        ).fetchone()
        if due is None:
            return
        state, fault = due
        if fault != "jammed":
            state = "LOCKED"
        db.execute("UPDATE bolt SET state=?,relock_at=NULL WHERE id=1", (state,))
        db.execute(
            "INSERT INTO commands (id,target,expires,observed,executed_at,collected_at) VALUES (?,?,?,?,?,?)",
            (
                uuid.uuid4().hex,
                "LOCKED",
                now,
                "UNKNOWN" if fault == "feedback_lost" else state,
                now,
                now,
            ),
        )

    def relock_if_due(self):
        now = self.clock()
        with self.connect() as db, db:
            if db.execute("SELECT 1 FROM bolt WHERE id=1 AND relock_at<=?", (now,)).fetchone():
                db.execute("BEGIN IMMEDIATE")
                self._relock(db, now)

    def claim(self, nonce, expires):
        with self.connect() as db, db:
            db.execute("DELETE FROM nonces WHERE expires < ?", (self.clock(),))
            db.execute("INSERT INTO nonces VALUES (?,?)", (nonce, expires))

    def read(self, *, include_commands=False):
        self.relock_if_due()
        with self.connect() as db:
            db.execute("BEGIN")
            state, fault = db.execute("SELECT state,fault FROM bolt WHERE id=1").fetchone()
            count = db.execute("SELECT count(*) FROM commands").fetchone()[0]
            if include_commands:
                commands = db.execute(
                    "SELECT id,target,observed,executed_at FROM commands "
                    "ORDER BY rowid DESC LIMIT 8"
                ).fetchall()
                observed_at = self.clock()
        result = {
            "reported_status": "UNKNOWN" if fault == "feedback_lost" else state,
            "execution_mode": "SIMULATED",
            "fault": fault,
            "command_count": count,
        }
        if include_commands:
            result.update(
                observed_at=observed_at,
                commands=[
                    {
                        "id": identity,
                        "target_status": target,
                        "reported_status": observed,
                        "status": "executed" if observed == target else "failed",
                        "executed_at": executed_at,
                    }
                    for identity, target, observed, executed_at in commands
                ],
            )
        return result

    def receipt(self, identity):
        if not isinstance(identity, str) or not re.fullmatch("[0-9a-f]{32}", identity):
            raise ValueError("Invalid command identity")
        with self.connect() as db, db:
            # Wait for any already-running actuation to commit before reporting absence.
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT target,observed,executed_at FROM commands WHERE id=?", (identity,)
            ).fetchone()
        return None if row is None else self._receipt(identity, *row)

    def confirm_receipt(self, identity):
        if not isinstance(identity, str) or not re.fullmatch("[0-9a-f]{32}", identity):
            raise ValueError("Invalid command identity")
        with self.connect() as db, db:
            db.execute(
                "UPDATE commands SET collected_at=? WHERE id=? AND collected_at IS NULL",
                (self.clock(), identity),
            )

    @staticmethod
    def _receipt(identity, target, observed, executed_at):
        return {
            "id": identity,
            "target_status": target,
            "reported_status": observed,
            "execution_mode": "SIMULATED",
            "executed_at": executed_at,
            "status": "executed" if observed == target else "failed",
        }

    def execute(self, command):
        identity, target, expires = (
            command.get(key) for key in ("id", "target_status", "expires_at")
        )
        if (
            not isinstance(identity, str)
            or not re.fullmatch("[0-9a-f]{32}", identity)
            or target not in ("LOCKED", "UNLOCKED")
            or type(expires) not in (int, float)
        ):
            raise ValueError("Invalid command")
        now = self.clock()
        if not now < expires <= now + 60:
            raise ValueError("Command expired or exceeds allowed lifetime")
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            executed_at = self.clock()
            self._relock(db, executed_at)
            if executed_at >= expires:
                raise ValueError("Command expired while waiting for simulated actuator")
            previous = db.execute(
                "SELECT target,expires,observed,executed_at FROM commands WHERE id=?", (identity,)
            ).fetchone()
            if previous:
                if previous[:2] != (target, expires):
                    raise ValueError("Command identity reused with different content")
                observed, executed_at = previous[2:]
            else:
                state, fault = db.execute("SELECT state,fault FROM bolt WHERE id=1").fetchone()
                if fault != "jammed":
                    state = target
                    due = executed_at + RELOCK_SECONDS if state == "UNLOCKED" else None
                    db.execute("UPDATE bolt SET state=?,relock_at=? WHERE id=1", (state, due))
                observed = "UNKNOWN" if fault == "feedback_lost" else state
                db.execute(
                    "INSERT INTO commands (id,target,expires,observed,executed_at) VALUES (?,?,?,?,?)",
                    (identity, target, expires, observed, executed_at),
                )
                db.execute("DELETE FROM commands WHERE collected_at < ?", (now - 86400,))
        return self._receipt(identity, target, observed, executed_at)

    def set_fault(self, fault):
        if fault not in MODES:
            raise ValueError("Unknown simulation fault")
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._relock(db, self.clock())
            db.execute("UPDATE bolt SET fault=? WHERE id=1", (fault,))
            self._restore_relock(db)
        return self.read()
