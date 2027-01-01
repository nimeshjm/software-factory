"""Verify control-plane D1 SQL migrations 0001..0005 apply cleanly in SQLite and match live queries."""

from __future__ import annotations

import sqlite3
from pathlib import Path

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "control-plane" / "migrations"


def _apply_migrations() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    assert [f.name for f in files] == [
        "0001_init.sql",
        "0002_run_error.sql",
        "0003_paid_budget.sql",
        "0004_webhook_payloads.sql",
        "0005_run_head_sha.sql",
    ]
    for f in files:
        conn.executescript(f.read_text(encoding="utf-8"))
    return conn


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def test_migrations_create_expected_schema() -> None:
    conn = _apply_migrations()
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert {"runs", "locks", "events", "config", "tokens", "webhook_payloads"} <= tables
    assert {"id", "agent", "phase", "subject", "status", "error", "paid_cost_usd", "paid_reserved_usd", "head_sha"} <= _columns(conn, "runs")
    assert {"run_id", "source", "subject", "received_at", "payload_json"} <= _columns(conn, "webhook_payloads")
    assert conn.execute("SELECT value FROM config WHERE key='paused'").fetchone() == ("0",)


def test_representative_control_plane_queries_match_schema() -> None:
    conn = _apply_migrations()
    ts = "2027-01-01T12:00:00.000Z"
    conn.execute(
        """INSERT INTO runs (id, agent, phase, subject, trigger, issue_number, pr_number, dispatched_at, status, model_calls, reserved_calls, head_sha)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'dispatched', 0, ?, ?)""",
        ("run-1", "reviewer", "review", "pr:10", "webhook", None, 10, ts, 10, "abc123"),
    )
    conn.execute(
        "INSERT OR IGNORE INTO locks (agent, subject, run_id, created_at) VALUES (?, ?, ?, ?)",
        ("reviewer", "pr:10", "run-1", ts),
    )
    conn.execute(
        "INSERT INTO webhook_payloads (run_id, source, subject, received_at, payload_json) VALUES (?, ?, ?, ?, ?)",
        ("run-1", "honeycomb", "webhook:honeycomb:k1", ts, "{}"),
    )
    # Lock primary key prevents duplicate active lock on same (agent, subject).
    cur = conn.execute(
        "INSERT OR IGNORE INTO locks (agent, subject, run_id, created_at) VALUES (?, ?, ?, ?)",
        ("reviewer", "pr:10", "run-2", ts),
    )
    assert cur.rowcount == 0
    conn.execute(
        "UPDATE runs SET status = 'finished', stop_reason = 'end_turn', error = ?, paid_cost_usd = ?, paid_reserved_usd = ? WHERE id = ?",
        (None, 0.0123, 0.0, "run-1"),
    )
    row = conn.execute(
        "SELECT id, agent, subject, pr_number, dispatched_at, finished_at, status, stop_reason, head_sha, paid_cost_usd FROM runs WHERE id = ?",
        ("run-1",),
    ).fetchone()
    assert row is not None and row[8] == "abc123" and row[9] == 0.0123
    conn.execute("DELETE FROM webhook_payloads WHERE received_at < ?", ("2027-01-02T00:00:00.000Z",))
    assert conn.execute("SELECT COUNT(*) FROM webhook_payloads").fetchone() == (0,)
