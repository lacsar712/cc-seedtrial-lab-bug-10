"""审定证书：正式须已封存 DUS；支持影子草案与升正；支持作废同事务剔季账。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from auth import AuthHeader, require_dispatcher, require_user
from db import connect, now_iso, sealed_dus_for_variety, write_audit, write_history
from i18n_labels import decorate_cert_item
from locks_svc import (
    VOID_DASHBOARD_LOCK_KEY,
    VOID_MUTEX_TTL_SECONDS,
    claim_lock,
    record_void_contention,
    release_lock,
)
from report_svc import rebuild_season_cumulative

router = APIRouter(tags=["certificate"])


class FormalCertIn(BaseModel):
    season_id: int
    variety_id: int
    conclusion: str = Field(min_length=2, max_length=200)


class DraftCertIn(BaseModel):
    season_id: int
    variety_id: int
    conclusion: str = Field(min_length=2, max_length=200)


class PromoteIn(BaseModel):
    season_id: int
    variety_id: int


class VoidCertIn(BaseModel):
    reason: str = Field(default="", max_length=200)


def _next_cert_no(conn, season_id: int) -> str:
    # 按季内全部证书取序号：作废证仍占用过号段，禁止 formal 计数回落后重号
    n = conn.execute(
        "SELECT COUNT(*) c FROM certificates WHERE season_id=?",
        (season_id,),
    ).fetchone()["c"]
    return f"CERT-{season_id}-{n + 1:04d}"


@router.get("/api/certificates")
def list_certs(authorization: AuthHeader, season_id: int | None = None):
    require_user(authorization)
    with connect() as conn:
        if season_id:
            rows = conn.execute(
                """SELECT c.*, v.code AS variety_code, v.name AS variety_name, ts.code AS season_code
                   FROM certificates c
                   JOIN varieties v ON v.id=c.variety_id
                   JOIN trial_seasons ts ON ts.id=c.season_id
                   WHERE c.season_id=? ORDER BY c.id DESC""",
                (season_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT c.*, v.code AS variety_code, v.name AS variety_name, ts.code AS season_code
                   FROM certificates c
                   JOIN varieties v ON v.id=c.variety_id
                   JOIN trial_seasons ts ON ts.id=c.season_id
                   ORDER BY c.id DESC LIMIT 200"""
            ).fetchall()
    return {"items": [decorate_cert_item(dict(r)) for r in rows]}


@router.post("/api/certificates/draft")
def draft_cert(body: DraftCertIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO certificates(season_id,variety_id,dus_id,cert_no,cert_kind,conclusion,created_at,created_by)
               VALUES (?,?,?,?,?,?,?,?)""",
            (body.season_id, body.variety_id, None, None, "draft", body.conclusion, now_iso(), user),
        )
        write_audit(conn, user, "审定草案", f"var:{body.variety_id}", {})
        conn.commit()
    return {"id": cur.lastrowid, "cert_kind": "draft"}


@router.post("/api/certificates/promote")
def promote_draft(body: PromoteIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        sealed = sealed_dus_for_variety(conn, body.season_id, body.variety_id)
        if not sealed:
            raise HTTPException(409, "无已封存 DUS，不可升正审定证")
        drafts = conn.execute(
            """SELECT * FROM certificates WHERE season_id=? AND variety_id=? AND cert_kind='draft'""",
            (body.season_id, body.variety_id),
        ).fetchall()
        if not drafts:
            raise HTTPException(404, "无可升正草案")
        promoted = 0
        cert_no = _next_cert_no(conn, body.season_id)
        for d in drafts:
            conn.execute(
                """UPDATE certificates SET cert_kind='formal', dus_id=?, cert_no=?, created_by=?
                   WHERE id=?""",
                (sealed["id"], f"{cert_no}-P{d['id']}", user, d["id"]),
            )
            promoted += 1
        # 升正同事务重刷季账（单写口），作废证不回流
        cumulative = rebuild_season_cumulative(conn, body.season_id)
        write_audit(
            conn, user, "草案升正", f"season:{body.season_id}",
            {"count": promoted, "cumulative": cumulative},
        )
        conn.commit()
    return {"promoted": promoted, "cumulative": cumulative}


@router.post("/api/certificates/post_formal")
def post_formal(body: FormalCertIn, authorization: AuthHeader):
    """正式发证：未封存 DUS 则整笔拒写，正式证零增。"""
    user = require_dispatcher(authorization)
    with connect() as conn:
        sealed = sealed_dus_for_variety(conn, body.season_id, body.variety_id)
        if not sealed:
            raise HTTPException(409, "未封存 DUS，禁止正式审定证回写")
        before = conn.execute(
            """SELECT COUNT(*) c FROM certificates
               WHERE season_id=? AND variety_id=? AND cert_kind='formal'""",
            (body.season_id, body.variety_id),
        ).fetchone()["c"]
        cert_no = _next_cert_no(conn, body.season_id)
        cur = conn.execute(
            """INSERT INTO certificates(season_id,variety_id,dus_id,cert_no,cert_kind,conclusion,created_at,created_by)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                body.season_id,
                body.variety_id,
                sealed["id"],
                cert_no,
                "formal",
                body.conclusion,
                now_iso(),
                user,
            ),
        )
        after = conn.execute(
            """SELECT COUNT(*) c FROM certificates
               WHERE season_id=? AND variety_id=? AND cert_kind='formal'""",
            (body.season_id, body.variety_id),
        ).fetchone()["c"]
        # 发证同事务重刷季账累计（单写口），与作废剔除共用同一口径
        cumulative = rebuild_season_cumulative(conn, body.season_id)
        write_audit(
            conn,
            user,
            "正式审定发证",
            cert_no,
            {
                "before": before,
                "after": after,
                "dus_id": sealed["id"],
                "cumulative": cumulative,
            },
        )
        conn.commit()
    return {
        "id": cur.lastrowid,
        "cert_no": cert_no,
        "formal_before": before,
        "formal_after": after,
        "dus_id": sealed["id"],
        "cumulative": cumulative,
    }


@router.post("/api/certificates/{cert_id}/void")
def void_certificate(cert_id: int, body: VoidCertIn, authorization: AuthHeader):
    """作废证写口（甲路径 + 并发互斥段）。

    1. 先抢占位键「作废看板互斥」（独立事务原子落锁）；落败只落「看板争用」痕，
       不翻作废旗、不碰季账，返回 409 结构化争用体。
    2. 持锁后在**同一事务**内翻作废旗 + 经 report_svc 单写口重算季账；
       漏剔则重算守卫抛错 → 整笔回滚，看板正式数不得脏涨。
    3. 无论成功或业务冲突，finally 释放互斥键，杜绝锁残留导致的未收口。
    """
    user = require_dispatcher(authorization)

    # —— 并发段：抢作废看板互斥锁（与季账事务分离的独立抢锁事务）——
    with connect() as lock_conn:
        acquired, holder = claim_lock(
            lock_conn, VOID_DASHBOARD_LOCK_KEY, user, VOID_MUTEX_TTL_SECONDS
        )
        if not acquired:
            record_void_contention(
                lock_conn, user, holder, cert_id=cert_id, reason=body.reason
            )
            lock_conn.commit()
            return JSONResponse(
                status_code=409,
                content={
                    "detail": f"作废看板互斥锁被 {holder} 占用，落败会话只记看板争用痕",
                    "code": "void_dashboard_contended",
                    "lock_key": VOID_DASHBOARD_LOCK_KEY,
                    "holder": holder,
                },
            )
        write_audit(
            lock_conn,
            user,
            "获取锁",
            VOID_DASHBOARD_LOCK_KEY,
            {"scope": "void_dashboard", "cert_id": cert_id},
        )
        lock_conn.commit()

    cumulative: dict | None = None
    try:
        with connect() as conn:
            cert = conn.execute(
                "SELECT * FROM certificates WHERE id=?", (cert_id,)
            ).fetchone()
            if cert is None:
                raise HTTPException(404, "证书不存在")
            if cert["cert_kind"] == "voided":
                # 重复作废：旗已是 voided，禁止再灌一次累计
                write_audit(
                    conn,
                    user,
                    "作废重复",
                    cert["cert_no"] or f"cert:{cert_id}",
                    {"cert_id": cert_id, "season_id": cert["season_id"]},
                )
                conn.commit()
                return JSONResponse(
                    status_code=409,
                    content={
                        "detail": "证书已作废，禁止重复作废",
                        "code": "cert_already_voided",
                        "lock_key": VOID_DASHBOARD_LOCK_KEY,
                    },
                )

            old_kind = cert["cert_kind"]
            cur = conn.execute(
                "UPDATE certificates SET cert_kind='voided' "
                "WHERE id=? AND cert_kind<> 'voided'",
                (cert_id,),
            )
            if cur.rowcount != 1:
                raise HTTPException(409, "作废旗翻转失败，事务回滚")
            write_history(
                conn,
                "certificates",
                cert_id,
                "cert_kind",
                old_kind,
                "voided",
                user,
            )
            # 甲路径核心：作废旗一翻即同事务重算季账（唯一写口，内含漏剔守卫）
            cumulative = rebuild_season_cumulative(conn, cert["season_id"])
            write_audit(
                conn,
                user,
                "证书作废",
                cert["cert_no"] or f"cert:{cert_id}",
                {
                    "cert_id": cert_id,
                    "season_id": cert["season_id"],
                    "variety_id": cert["variety_id"],
                    "old_kind": old_kind,
                    "reason": body.reason,
                    "cumulative": cumulative,
                },
            )
            conn.commit()
    finally:
        # 临界区收口即释放占位键；释放失败不影响已提交的作废事实
        with connect() as rel_conn:
            release_lock(rel_conn, VOID_DASHBOARD_LOCK_KEY, user)
            rel_conn.commit()

    return {
        "id": cert_id,
        "cert_kind": "voided",
        "voided": True,
        "season_id": cumulative["season_id"] if cumulative else None,
        "cumulative": cumulative,
    }
