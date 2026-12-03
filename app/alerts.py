"""Persistent notification/alert inbox aggregation, read state, and clear actions."""

from __future__ import annotations

from typing import Any

from app.db import Database, utc_now_iso


def list_alerts(db: Database, limit: int = 50) -> dict[str, Any]:
    """Return active (non-dismissed) run & notification alerts ordered newest-first."""
    fetch_limit = max(1, int(limit))
    items: list[dict[str, Any]] = []

    with db.session() as conn:
        counts = conn.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM runs r
                 LEFT JOIN alert_states s ON s.alert_key = 'run:' || r.id
                 WHERE r.status IN ('failed', 'auth_error', 'partial')
                   AND COALESCE(s.dismissed_at, '') = '')
                +
                (SELECT COUNT(*) FROM notification_logs n
                 LEFT JOIN alert_states s ON s.alert_key = 'notif:' || n.id
                 WHERE n.status != 'sent' AND COALESCE(s.dismissed_at, '') = '') AS total,
                (SELECT COUNT(*) FROM runs r
                 LEFT JOIN alert_states s ON s.alert_key = 'run:' || r.id
                 WHERE r.status IN ('failed', 'auth_error', 'partial')
                   AND COALESCE(s.dismissed_at, '') = '' AND COALESCE(s.read_at, '') = '')
                +
                (SELECT COUNT(*) FROM notification_logs n
                 LEFT JOIN alert_states s ON s.alert_key = 'notif:' || n.id
                 WHERE n.status != 'sent' AND COALESCE(s.dismissed_at, '') = ''
                   AND COALESCE(s.read_at, '') = '') AS unread_count
            """
        ).fetchone()
        run_rows = conn.execute(
            """
            SELECT r.id, r.task_name, r.status, r.error_summary, r.error_category,
                   COALESCE(r.finished_at, r.created_at) AS ts, s.read_at
            FROM runs r
            LEFT JOIN alert_states s ON s.alert_key = 'run:' || r.id
            WHERE r.status IN ('failed', 'auth_error', 'partial')
              AND COALESCE(s.dismissed_at, '') = ''
            ORDER BY r.id DESC
            LIMIT ?
            """,
            (fetch_limit,),
        ).fetchall()

        notif_rows = conn.execute(
            """
            SELECT n.id, n.run_id, n.channel, n.status, n.detail, n.created_at, s.read_at
            FROM notification_logs n
            LEFT JOIN alert_states s ON s.alert_key = 'notif:' || n.id
            WHERE n.status != 'sent' AND COALESCE(s.dismissed_at, '') = ''
            ORDER BY n.id DESC
            LIMIT 20
            """
        ).fetchall()

    for r in run_rows:
        key = f"run:{r['id']}"
        items.append(
            {
                "alert_key": key,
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
        key = f"notif:{n['id']}"
        run_id = int(n["run_id"]) if n["run_id"] is not None else None
        items.append(
            {
                "alert_key": key,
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
        SELECT 'run:' || r.id AS alert_key
        FROM runs r LEFT JOIN alert_states s ON s.alert_key = 'run:' || r.id
        WHERE r.status IN ('failed', 'auth_error', 'partial')
          AND COALESCE(s.dismissed_at, '') = '' {unread_clause}
        UNION ALL
        SELECT 'notif:' || n.id AS alert_key
        FROM notification_logs n LEFT JOIN alert_states s ON s.alert_key = 'notif:' || n.id
        WHERE n.status != 'sent' AND COALESCE(s.dismissed_at, '') = '' {unread_clause}
        """
    ).fetchall()
    return [str(row["alert_key"]) for row in rows]


def mark_alerts_read(
    db: Database,
    alert_key: str | None = None,
    mark_all: bool = False,
) -> int:
    """Mark one alert or all currently active alerts as read."""
    now = utc_now_iso()
    with db.session() as conn:
        keys = _active_alert_keys(conn, unread_only=True) if mark_all else ([str(alert_key).strip()] if alert_key and str(alert_key).strip() else [])
        if not keys:
            return 0
        conn.executemany(
            """
            INSERT INTO alert_states (alert_key, read_at, dismissed_at)
            VALUES (?, ?, '')
            ON CONFLICT(alert_key) DO UPDATE SET
                read_at = CASE WHEN alert_states.read_at = '' THEN excluded.read_at ELSE alert_states.read_at END
            """,
            [(k, now) for k in keys],
        )
    return len(keys)


def clear_alerts(
    db: Database,
    alert_key: str | None = None,
    clear_all: bool = False,
) -> int:
    """Dismiss one alert or all active alerts from the alert center (keeps underlying run logs)."""
    now = utc_now_iso()
    with db.session() as conn:
        keys = _active_alert_keys(conn) if clear_all else ([str(alert_key).strip()] if alert_key and str(alert_key).strip() else [])
        if not keys:
            return 0
        conn.executemany(
            """
            INSERT INTO alert_states (alert_key, read_at, dismissed_at)
            VALUES (?, ?, ?)
            ON CONFLICT(alert_key) DO UPDATE SET
                dismissed_at = excluded.dismissed_at,
                read_at = CASE WHEN alert_states.read_at = '' THEN excluded.read_at ELSE alert_states.read_at END
            """,
            [(k, now, now) for k in keys],
        )
    return len(keys)
