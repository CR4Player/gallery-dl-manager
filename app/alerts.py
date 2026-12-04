"""Persistent notification/alert inbox aggregation, read state, and clear actions."""

from __future__ import annotations

from typing import Any

from app.db import Database, utc_now_iso

# One definition of "is this row an active alert", reused by the list, the count
# and the bulk read/clear queries so the status lists cannot drift apart.
_RUN_ALERTS = """
    FROM runs r
    LEFT JOIN alert_states s ON s.alert_key = 'run:' || r.id
    WHERE r.status IN ('failed', 'auth_error', 'partial')
      AND COALESCE(s.dismissed_at, '') = ''
"""
_NOTIF_ALERTS = """
    FROM notification_logs n
    LEFT JOIN alert_states s ON s.alert_key = 'notif:' || n.id
    WHERE n.status != 'sent'
      AND COALESCE(s.dismissed_at, '') = ''
"""


def count_alerts(db: Database) -> dict[str, int]:
    """Return the active/unread totals without materialising the alert list."""
    total = 0
    unread = 0
    with db.session() as conn:
        for sql in (_RUN_ALERTS, _NOTIF_ALERTS):
            row = conn.execute(
                f"""
                SELECT COUNT(*) AS total,
                       COALESCE(SUM(CASE WHEN COALESCE(s.read_at, '') = '' THEN 1 ELSE 0 END), 0) AS unread
                {sql}
                """
            ).fetchone()
            total += int(row["total"])
            unread += int(row["unread"])
    return {"total": total, "unread_count": unread}


def list_alerts(db: Database, limit: int = 50) -> dict[str, Any]:
    """Return active (non-dismissed) run & notification alerts ordered newest-first."""
    fetch_limit = max(1, int(limit))
    items: list[dict[str, Any]] = []

    with db.session() as conn:
        counts = conn.execute(
            f"""
            SELECT
                (SELECT COUNT(*) {_RUN_ALERTS}) + (SELECT COUNT(*) {_NOTIF_ALERTS}) AS total,
                (SELECT COUNT(*) {_RUN_ALERTS} AND COALESCE(s.read_at, '') = '')
                + (SELECT COUNT(*) {_NOTIF_ALERTS} AND COALESCE(s.read_at, '') = '') AS unread_count
            """
        ).fetchone()
        run_rows = conn.execute(
            f"""
            SELECT r.id, r.task_name, r.status, r.error_summary, r.error_category,
                   COALESCE(r.finished_at, r.created_at) AS ts, s.read_at
            {_RUN_ALERTS}
            ORDER BY r.id DESC
            LIMIT ?
            """,
            (fetch_limit,),
        ).fetchall()

        notif_rows = conn.execute(
            f"""
            SELECT n.id, n.run_id, n.channel, n.status, n.detail, n.created_at, s.read_at
            {_NOTIF_ALERTS}
            ORDER BY n.id DESC
            LIMIT ?
            """,
            (fetch_limit,),
        ).fetchall()

    for r in run_rows:
        items.append(
            {
                "alert_key": f"run:{r['id']}",
                "kind": "run_error",
                "status": str(r["status"]),
                "title": f"#{r['id']} {r['task_name']}",
                "detail": str(r["error_summary"] or r["error_category"] or "任务执行异常"),
                "run_id": int(r["id"]),
                "target_view": "runs",
                "created_at": str(r["ts"] or ""),
                "read": bool(r["read_at"]),
            }
        )

    for n in notif_rows:
        run_id = int(n["run_id"]) if n["run_id"] is not None else None
        items.append(
            {
                "alert_key": f"notif:{n['id']}",
                "kind": "notification_error",
                "status": "failed",
                "title": f"通知发送失败 ({n['channel']})",
                "detail": str(n["detail"] or "推送失败"),
                "run_id": run_id,
                "target_view": "runs" if run_id is not None else "notifications",
                "created_at": str(n["created_at"] or ""),
                "read": bool(n["read_at"]),
            }
        )

    items.sort(key=lambda x: x["created_at"], reverse=True)
    items = items[:fetch_limit]
    return {"unread_count": int(counts["unread_count"]), "total": int(counts["total"]), "items": items}


def _active_alert_keys(conn: Any, unread_only: bool = False) -> list[str]:
    """Fetch every current alert key for bulk read or dismiss actions."""
    unread_clause = "AND COALESCE(s.read_at, '') = ''" if unread_only else ""
    rows = conn.execute(
        f"""
        SELECT 'run:' || r.id AS alert_key {_RUN_ALERTS} {unread_clause}
        UNION ALL
        SELECT 'notif:' || n.id AS alert_key {_NOTIF_ALERTS} {unread_clause}
        """
    ).fetchall()
    return [str(row["alert_key"]) for row in rows]


def _set_alert_state(db: Database, keys: list[str], read: bool, dismissed: bool) -> int:
    """Upsert read/dismiss timestamps for the given alert keys."""
    if not keys:
        return 0
    now = utc_now_iso()
    dismissed_at = now if dismissed else ""
    with db.session() as conn:
        conn.executemany(
            """
            INSERT INTO alert_states (alert_key, read_at, dismissed_at)
            VALUES (?, ?, ?)
            ON CONFLICT(alert_key) DO UPDATE SET
                read_at = CASE WHEN alert_states.read_at = '' THEN excluded.read_at ELSE alert_states.read_at END,
                dismissed_at = CASE WHEN excluded.dismissed_at != '' THEN excluded.dismissed_at ELSE alert_states.dismissed_at END
            """,
            [(k, now if read else "", dismissed_at) for k in keys],
        )
    return len(keys)


def mark_alerts_read(db: Database, alert_key: str | None = None, mark_all: bool = False) -> int:
    """Mark one alert or all currently active alerts as read."""
    if mark_all:
        with db.session() as conn:
            keys = _active_alert_keys(conn, unread_only=True)
    else:
        keys = [str(alert_key).strip()] if alert_key and str(alert_key).strip() else []
    return _set_alert_state(db, keys, read=True, dismissed=False)


def clear_alerts(db: Database, alert_key: str | None = None, clear_all: bool = False) -> int:
    """Dismiss one alert or all active alerts from the alert center (keeps underlying run logs)."""
    if clear_all:
        with db.session() as conn:
            keys = _active_alert_keys(conn)
    else:
        keys = [str(alert_key).strip()] if alert_key and str(alert_key).strip() else []
    return _set_alert_state(db, keys, read=True, dismissed=True)
