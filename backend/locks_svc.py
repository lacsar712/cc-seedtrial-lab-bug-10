"""行级争用锁（审定发证互斥）。

seedtrial-bugfix-10：作废证翻旗与看板季账重算共用占位键
``作废看板互斥``。抢锁必须是原子裁决——并发两路不得双成算；
落败会话只落「看板争用」痕，禁止再翻作废旗、再灌累计。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from auth import AuthHeader, require_dispatcher, require_user
from db import connect, now_iso, write_audit

router = APIRouter(tags=["locks"])

#: 作废看板互斥占位键（任务钉死的锁键名，前端争用锁页可一键填入）
VOID_DASHBOARD_LOCK_KEY = "作废看板互斥"
#: 作废临界区持锁 TTL：正常在 finally 中释放；崩溃时到期可被接管
VOID_MUTEX_TTL_SECONDS = 120


class LockIn(BaseModel):
    lock_key: str
    ttl_seconds: int = 300


def _acquired_at_dt(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return datetime.now().astimezone()


def lock_is_expired(acquired_at: str, ttl_seconds: int, now_dt: datetime | None = None) -> bool:
    now_dt = now_dt or datetime.now().astimezone()
    try:
        age = (now_dt - _acquired_at_dt(acquired_at)).total_seconds()
    except Exception:
        return True
    return age >= max(int(ttl_seconds or 0), 0)


def claim_lock(
    conn: sqlite3.Connection,
    lock_key: str,
    holder: str,
    ttl_seconds: int = 300,
) -> tuple[bool, str | None]:
    """在调用方事务内原子抢锁，返回 ``(acquired, current_holder)``。

    - 无主：插入即持有；
    - 同持有人：可重入，续期 acquired_at/ttl；
    - 他方持有且未过期：``(False, holder)``，调用方只准记争用痕；
    - 他方持有但已过期：接管；
    - 并发主键冲突：回读已提交裁决，绝不双占。
    """
    ts = now_iso()
    row = conn.execute(
        "SELECT holder, acquired_at, ttl_seconds FROM row_locks WHERE lock_key=?",
        (lock_key,),
    ).fetchone()
    if row is None:
        try:
            conn.execute(
                """INSERT INTO row_locks(lock_key,holder,acquired_at,ttl_seconds)
                   VALUES (?,?,?,?)""",
                (lock_key, holder, ts, ttl_seconds),
            )
            return True, holder
        except sqlite3.IntegrityError:
            # 并发另一路已先插入：回读裁决，不能让 UPSERT 静默改 holder 造成双成算
            row = conn.execute(
                "SELECT holder, acquired_at, ttl_seconds FROM row_locks WHERE lock_key=?",
                (lock_key,),
            ).fetchone()
            if row is None:
                raise
    if row["holder"] == holder:
        conn.execute(
            "UPDATE row_locks SET acquired_at=?, ttl_seconds=? WHERE lock_key=?",
            (ts, ttl_seconds, lock_key),
        )
        return True, holder
    if lock_is_expired(row["acquired_at"], row["ttl_seconds"]):
        conn.execute(
            """UPDATE row_locks SET holder=?, acquired_at=?, ttl_seconds=?
               WHERE lock_key=?""",
            (holder, ts, ttl_seconds, lock_key),
        )
        return True, row["holder"]
    return False, row["holder"]


def release_lock(conn: sqlite3.Connection, lock_key: str, holder: str) -> bool:
    """只准持锁人释放自己的锁。"""
    cur = conn.execute(
        "DELETE FROM row_locks WHERE lock_key=? AND holder=?",
        (lock_key, holder),
    )
    return cur.rowcount > 0


def record_void_contention(
    conn: sqlite3.Connection,
    actor: str,
    holder: str | None,
    cert_id: int | None = None,
    reason: str = "",
) -> None:
    """落败会话的唯一副作用：看板争用痕（不触证书、不触累计）。"""
    write_audit(
        conn,
        actor,
        "看板争用",
        VOID_DASHBOARD_LOCK_KEY,
        {
            "lock_key": VOID_DASHBOARD_LOCK_KEY,
            "holder": holder,
            "actor": actor,
            "cert_id": cert_id,
            "reason": reason,
        },
    )


@router.get("/api/locks")
def list_locks(authorization: AuthHeader):
    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            "SELECT lock_key,holder,acquired_at,ttl_seconds FROM row_locks ORDER BY acquired_at DESC"
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.post("/api/locks/acquire")
def acquire(body: LockIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        acquired, holder = claim_lock(conn, body.lock_key, user, body.ttl_seconds)
        if not acquired:
            write_audit(conn, user, "争用失败", body.lock_key, {"holder": holder})
            conn.commit()
            raise HTTPException(409, "资源已被占用")
        write_audit(conn, user, "获取锁", body.lock_key, {})
        conn.commit()
    return {"lock_key": body.lock_key, "holder": user}


@router.post("/api/locks/release")
def release(body: LockIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        row = conn.execute("SELECT holder FROM row_locks WHERE lock_key=?", (body.lock_key,)).fetchone()
        if not row:
            return {"released": False}
        if row["holder"] != user:
            raise HTTPException(403, "非锁持有人不可释放")
        conn.execute("DELETE FROM row_locks WHERE lock_key=?", (body.lock_key,))
        write_audit(conn, user, "释放锁", body.lock_key, {})
        conn.commit()
    return {"released": True}
