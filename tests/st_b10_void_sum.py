"""seedtrial-bugfix-10 · 失败测甲：作废证泄漏进正式季累计（st_b10_void_sum）。

盯点（甲路径）：作废旗一翻，必须在同一事务内重算赛季正式账；
作废证（cert_kind='voided'）不得再计入看板 formal 季账。
修前本文件应红：作废写口缺失 / 看板 formal 把 voided 算作 formal，
作废翻旗后看板 formal 季账不降反「仍涨」（含作废行）。
"""
from __future__ import annotations


LOCK_KEY = "作废看板互斥"
SEASON_CODE = "SQ-2025A"
VARIETY_CODE = "VN-RY-01"


def _seal_and_issue_formal(client, auth, conclusion: str = "甲路径复现发证"):
    seasons = client.get("/api/trials/seasons", headers=auth).json()["items"]
    season = next(s for s in seasons if s["code"] == SEASON_CODE)
    varieties = client.get("/api/trials/varieties", headers=auth).json()["items"]
    variety = next(v for v in varieties if v["code"] == VARIETY_CODE)

    up = client.post(
        "/api/dus/reviews",
        headers=auth,
        json={
            "season_id": season["id"],
            "variety_id": variety["id"],
            "specificity": 0.9,
            "uniformity": 0.88,
            "stability": 0.82,
        },
    )
    assert up.status_code == 200, up.text
    dus_id = up.json()["id"]
    seal = client.post(f"/api/dus/{dus_id}/seal", headers=auth)
    assert seal.status_code == 200, seal.text

    issued = client.post(
        "/api/certificates/post_formal",
        headers=auth,
        json={
            "season_id": season["id"],
            "variety_id": variety["id"],
            "conclusion": conclusion,
        },
    )
    assert issued.status_code == 200, issued.text
    return season["id"], variety["id"], issued.json()["id"]


def _season_board(client, auth, season_id: int) -> dict:
    r = client.get(f"/api/dashboard/season/{season_id}", headers=auth)
    assert r.status_code == 200, r.text
    return r.json()


def test_void_flag_flip_decrements_season_formal_ledger(client, auth):
    """作废旗翻后，看板 formal 季账必须恰好剔掉该证（不得仍涨/不降）。"""
    season_id, _variety_id, cert_id = _seal_and_issue_formal(client, auth)

    board_before = _season_board(client, auth, season_id)
    cum_before = board_before["cert_cumulative"]
    assert cum_before["formal_total"] >= 1
    formal_before = cum_before["formal_total"]
    revision_before = cum_before.get("revision", 0)

    voided = client.post(
        f"/api/certificates/{cert_id}/void",
        headers=auth,
        json={"reason": "失败测甲：作废证须剔出季累计"},
    )
    assert voided.status_code == 200, voided.text
    body = voided.json()
    assert body["cert_kind"] == "voided"
    assert body["voided"] is True

    # 甲路径核心盯点：同事务重算后的季账
    board_after = _season_board(client, auth, season_id)
    cum_after = board_after["cert_cumulative"]
    assert cum_after["formal_total"] == formal_before - 1, (
        f"作废证未剔出正式季账：翻旗前 formal={formal_before}，"
        f"翻旗后 formal={cum_after['formal_total']}（泄漏仍在累计）"
    )
    assert cum_after["voided_total"] >= 1
    assert cum_after["revision"] > revision_before, "季账修订号必须随作废同事务收口"
    assert cum_after["aligned"] is True

    # 报表服务的季账读口与看板必须同窗同数
    ledger = client.get(
        f"/api/reports/season/{season_id}/cert_cumulative", headers=auth
    )
    assert ledger.status_code == 200, ledger.text
    ledger_body = ledger.json()["cumulative"]
    assert ledger_body["formal_total"] == cum_after["formal_total"]
    assert ledger_body["voided_total"] == cum_after["voided_total"]

    # 证书册里该证确为作废态，而不是 formal
    certs = client.get(
        f"/api/certificates?season_id={season_id}", headers=auth
    ).json()["items"]
    target = next(c for c in certs if c["id"] == cert_id)
    assert target["cert_kind"] == "voided"
    assert target["kind_label"] == "已作废"


def test_overview_formal_count_excludes_voided_after_flip(client, auth):
    """审定总览全局 formal 数与季账同源：作废后不得把作废证算作正式有效。"""
    season_id, _vid, cert_id = _seal_and_issue_formal(client, auth, "甲-总览盯点")

    overview_before = client.get("/api/dashboard/overview", headers=auth).json()
    formal_before = overview_before["certs_formal"]

    r = client.post(f"/api/certificates/{cert_id}/void", headers=auth, json={})
    assert r.status_code == 200, r.text

    overview_after = client.get("/api/dashboard/overview", headers=auth).json()
    assert overview_after["certs_formal"] == formal_before - 1, (
        "总览正式证数把作废证仍计入："
        f"before={formal_before} after={overview_after['certs_formal']}"
    )
    assert overview_after.get("certs_voided", 0) >= 1


def test_void_then_new_formal_ledger_never_double_counts(client, auth):
    """作废后再发新正式证：季账只数当前 formal，作废行不回流。"""
    season_id, _vid, old_id = _seal_and_issue_formal(client, auth, "甲-作废后重发")
    assert client.post(f"/api/certificates/{old_id}/void", headers=auth, json={}).status_code == 200

    # 同一已封存 DUS 可再发一张新正式证
    varieties = client.get("/api/trials/varieties", headers=auth).json()["items"]
    variety = next(v for v in varieties if v["code"] == VARIETY_CODE)
    new = client.post(
        "/api/certificates/post_formal",
        headers=auth,
        json={"season_id": season_id, "variety_id": variety["id"],
              "conclusion": "作废后重新审定"},
    )
    assert new.status_code == 200, new.text

    cum = _season_board(client, auth, season_id)["cert_cumulative"]
    assert cum["formal_total"] == 1, f"作废回流或重复累计：{cum}"
    assert cum["voided_total"] == 1
