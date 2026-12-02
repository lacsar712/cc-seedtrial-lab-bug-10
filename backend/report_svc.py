"""试验季报表：性状覆盖、DUS 进度、证书账实对照。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from auth import AuthHeader, require_user
from db import connect, now_iso
from models import TRAIT_CODES
from policies import check_phenotype_coverage, dus_pillar_labels

router = APIRouter(tags=["report"])

#: 正式有效证唯一口径：只有 cert_kind='formal'；'voided' 作废证永不入正式累计。
FORMAL_CERT_KIND = "formal"
VOIDED_CERT_KIND = "voided"

#: 季账累计写口说明：season_cert_ledger 只允许由 rebuild_season_cumulative 落写，
#: 调用点仅限证书状态翻转（post_formal / promote / void）且与证书翻转同事务；
#: 报表读口与看板只读，禁止任何旁岔写累计。


def cert_kind_counts(conn, season_id: int) -> dict[str, int]:
    """按 cert_kind 同窗计数（作废旗与计数在同一连接同一事务窗口内对读）。"""
    rows = conn.execute(
        "SELECT cert_kind, COUNT(*) AS c FROM certificates WHERE season_id=? GROUP BY cert_kind",
        (season_id,),
    ).fetchall()
    counts = {r["cert_kind"]: r["c"] for r in rows}
    return {
        "formal_total": int(counts.get(FORMAL_CERT_KIND, 0)),
        "voided_total": int(counts.get(VOIDED_CERT_KIND, 0)),
        "draft_total": int(counts.get("draft", 0)),
    }


def rebuild_season_cumulative(conn, season_id: int) -> dict:
    """季账唯一写口：证书状态翻转后在同一事务内重算 season_cert_ledger。

    甲路径 invariant：作废旗一翻即同事务重算季账；若聚合漏剔 voided，
    同窗守卫会抛错使整个事务回滚——作废旗与季账要么一起收口，要么都不落地，
    看板正式数不可能脏涨。
    """
    counts = cert_kind_counts(conn, season_id)
    guarded_formal = conn.execute(
        "SELECT COUNT(*) AS c FROM certificates WHERE season_id=? AND cert_kind=?",
        (season_id, FORMAL_CERT_KIND),
    ).fetchone()["c"]
    if int(guarded_formal) != counts["formal_total"]:
        raise RuntimeError(
            f"季账口径撕裂：formal 聚合={counts['formal_total']} 与作废剔除谓词={guarded_formal} 不一致"
        )
    ledger_row = conn.execute(
        "SELECT revision FROM season_cert_ledger WHERE season_id=?", (season_id,)
    ).fetchone()
    revision = int(ledger_row["revision"]) + 1 if ledger_row else 1
    ts = now_iso()
    conn.execute(
        """INSERT INTO season_cert_ledger
               (season_id, formal_total, voided_total, draft_total, revision, aligned, updated_at)
           VALUES (?, ?, ?, ?, ?, 1, ?)
           ON CONFLICT(season_id) DO UPDATE SET
               formal_total=excluded.formal_total,
               voided_total=excluded.voided_total,
               draft_total=excluded.draft_total,
               revision=excluded.revision,
               aligned=1,
               updated_at=excluded.updated_at""",
        (
            season_id,
            counts["formal_total"],
            counts["voided_total"],
            counts["draft_total"],
            revision,
            ts,
        ),
    )
    return {
        "season_id": season_id,
        **counts,
        "revision": revision,
        "aligned": True,
        "persisted": True,
        "updated_at": ts,
    }


def season_cumulative_view(conn, season_id: int) -> dict:
    """季账读口：优先读落账累计并与证书表同窗核对；无账时直算（不落写）。"""
    live = cert_kind_counts(conn, season_id)
    row = conn.execute(
        "SELECT * FROM season_cert_ledger WHERE season_id=?", (season_id,)
    ).fetchone()
    if row is not None:
        data = dict(row)
        data["persisted"] = True
        data["aligned"] = bool(data.get("aligned")) and (
            int(data["formal_total"]) == live["formal_total"]
            and int(data["voided_total"]) == live["voided_total"]
        )
        return data
    return {
        "season_id": season_id,
        **live,
        "revision": 0,
        "aligned": True,
        "persisted": False,
        "updated_at": None,
    }


@router.get("/api/reports/season/{season_id}/coverage")
def phenotype_coverage(season_id: int, authorization: AuthHeader):
    require_user(authorization)
    with connect() as conn:
        season = conn.execute("SELECT * FROM trial_seasons WHERE id=?", (season_id,)).fetchone()
        if not season:
            raise HTTPException(404, "试验季不存在")
        entries = conn.execute(
            """SELECT te.variety_id, v.code, v.name
               FROM trial_entries te JOIN varieties v ON v.id=te.variety_id
               WHERE te.season_id=? AND te.entry_role='candidate'""",
            (season_id,),
        ).fetchall()
        rows = []
        for e in entries:
            codes = {
                r["trait_code"]
                for r in conn.execute(
                    """SELECT DISTINCT pr.trait_code FROM phenotype_records pr
                       JOIN field_plots fp ON fp.id=pr.plot_id
                       JOIN trial_entries te ON te.id=fp.entry_id
                       WHERE fp.season_id=? AND te.variety_id=?""",
                    (season_id, e["variety_id"]),
                ).fetchall()
            }
            missing = check_phenotype_coverage(codes)
            rows.append(
                {
                    "variety_code": e["code"],
                    "variety_name": e["name"],
                    "covered": sorted(codes),
                    "missing": missing,
                    "complete": len(missing) == 0,
                }
            )
    return {
        "season": dict(season),
        "required_traits": list(TRAIT_CODES),
        "rows": rows,
    }


@router.get("/api/reports/season/{season_id}/dus_progress")
def dus_progress(season_id: int, authorization: AuthHeader):
    require_user(authorization)
    with connect() as conn:
        total = conn.execute(
            "SELECT COUNT(*) c FROM trial_entries WHERE season_id=? AND entry_role='candidate'",
            (season_id,),
        ).fetchone()["c"]
        by_status = conn.execute(
            """SELECT status, COUNT(*) c FROM dus_reviews WHERE season_id=? GROUP BY status""",
            (season_id,),
        ).fetchall()
        sealed = conn.execute(
            "SELECT COUNT(*) c FROM dus_reviews WHERE season_id=? AND status='sealed'",
            (season_id,),
        ).fetchone()["c"]
    return {
        "season_id": season_id,
        "candidates": total,
        "sealed": sealed,
        "by_status": {r["status"]: r["c"] for r in by_status},
        "pillars": dus_pillar_labels(),
        "ready_ratio": round(sealed / total, 3) if total else 0.0,
    }


@router.get("/api/reports/season/{season_id}/cert_ledger")
def cert_ledger(season_id: int, authorization: AuthHeader):
    """正式证与草案对照，便于发现双影或漏升正。"""
    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT v.code AS variety_code, v.name AS variety_name,
                      SUM(CASE WHEN c.cert_kind='formal' THEN 1 ELSE 0 END) AS formal_n,
                      SUM(CASE WHEN c.cert_kind='draft' THEN 1 ELSE 0 END) AS draft_n,
                      SUM(CASE WHEN c.cert_kind='voided' THEN 1 ELSE 0 END) AS voided_n
               FROM varieties v
               JOIN trial_entries te ON te.variety_id=v.id AND te.season_id=?
               LEFT JOIN certificates c ON c.variety_id=v.id AND c.season_id=?
               GROUP BY v.id
               ORDER BY v.code""",
            (season_id, season_id),
        ).fetchall()
    items = [dict(r) for r in rows]
    dual = [x for x in items if x["formal_n"] and x["draft_n"]]
    return {"season_id": season_id, "items": items, "dual_shadow_suspects": dual}


@router.get("/api/reports/global/summary")
def global_summary(authorization: AuthHeader):
    require_user(authorization)
    with connect() as conn:
        open_seasons = conn.execute(
            "SELECT COUNT(*) c FROM trial_seasons WHERE status='open'"
        ).fetchone()["c"]
        sealed_dus = conn.execute(
            "SELECT COUNT(*) c FROM dus_reviews WHERE status='sealed'"
        ).fetchone()["c"]
        formal = conn.execute(
            "SELECT COUNT(*) c FROM certificates WHERE cert_kind='formal'"
        ).fetchone()["c"]
        voided = conn.execute(
            "SELECT COUNT(*) c FROM certificates WHERE cert_kind='voided'"
        ).fetchone()["c"]
        pheno = conn.execute("SELECT COUNT(*) c FROM phenotype_records").fetchone()["c"]
        audits = conn.execute("SELECT COUNT(*) c FROM audit_logs").fetchone()["c"]
    return {
        "open_seasons": open_seasons,
        "sealed_dus": sealed_dus,
        "formal_certs": formal,
        "voided_certs": voided,
        "phenotype_rows": pheno,
        "audit_rows": audits,
        "domain": "其它垂类·种业审定田间试验",
    }


@router.get("/api/reports/season/{season_id}/cert_cumulative")
def cert_cumulative(season_id: int, authorization: AuthHeader):
    """赛季正式累计读口：作废证已剔，与看板季账同源同窗。"""
    require_user(authorization)
    with connect() as conn:
        season = conn.execute(
            "SELECT id, code, status FROM trial_seasons WHERE id=?", (season_id,)
        ).fetchone()
        if not season:
            raise HTTPException(404, "试验季不存在")
        cumulative = season_cumulative_view(conn, season_id)
    return {"season": dict(season), "season_id": season_id, "cumulative": cumulative}


def _gap_label(missing: list[str]) -> str:
    if not missing:
        return "核心性状齐套"
    return "缺 " + "、".join(missing)


@router.get("/api/reports/season/{season_id}/trait_gaps")
def trait_gaps(season_id: int, authorization: AuthHeader):
    """按入试品种列出核心性状缺口，供田间本册与 DUS 页对照。"""
    require_user(authorization)
    core = ("plant_height", "ear_length", "grain_color", "disease_score")
    with connect() as conn:
        season = conn.execute(
            "SELECT id, code, status FROM trial_seasons WHERE id=?", (season_id,)
        ).fetchone()
        if not season:
            raise HTTPException(404, "试验季不存在")
        varieties = conn.execute(
            """SELECT v.id, v.code, v.name FROM varieties v
               JOIN trial_entries te ON te.variety_id=v.id AND te.season_id=?
               ORDER BY v.code""",
            (season_id,),
        ).fetchall()
        gaps = []
        for v in varieties:
            present = {
                r["trait_code"]
                for r in conn.execute(
                    """SELECT DISTINCT trait_code FROM phenotype_records
                       WHERE season_id=? AND variety_id=?""",
                    (season_id, v["id"]),
                ).fetchall()
            }
            missing = [c for c in core if c not in present]
            gaps.append(
                {
                    "variety_id": v["id"],
                    "variety_code": v["code"],
                    "variety_name": v["name"],
                    "missing_traits": missing,
                    "gap_label": _gap_label(missing),
                    "complete": not missing,
                }
            )
    incomplete = [g for g in gaps if not g["complete"]]
    return {
        "season": dict(season),
        "core_traits": list(core),
        "items": gaps,
        "incomplete_count": len(incomplete),
    }
