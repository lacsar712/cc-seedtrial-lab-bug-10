"""seedtrial-bugfix-10 · 争用失败测：两路抢占位键「作废看板互斥」（st_b10_race_void）。

盯点（并发修段，另起）：
- 作废看板累计的临界区必须由 row_locks 中的占位键「作废看板互斥」互斥收口；
- 落败会话只允许落一条「看板争用」痕（audit_logs.action='看板争用'），
  不得翻作废旗、不得再灌累计；
- 无锁/伪锁（check-then-upsert 被并发双占）时两路会双成算、季账未收口。

修前本文件应红：无作废写口 / 锁可被并发双占 / 无争用痕与收口断言。
"""
from __future__ import annotations

import threading

from auth import issue_token

LOCK_KEY = "作废看板互斥"


def _setup_formal_cert(client, auth, code: str = "RACE"):
    seasons = client.get("/api/trials/seasons", headers=auth).json()["items"]
    season = next(s for s in seasons if s["code"] == "SQ-2025A")
    varieties = client.get("/api/trials/varieties", headers=auth).json()["items"]
    variety = next(v for v in varieties if v["code"] == "VN-RY-01")
    up = client.post(
        "/api/dus/reviews",
        headers=auth,
        json={
            "season_id": season["id"],
            "variety_id": variety["id"],
            "specificity": 0.92,
            "uniformity": 0.9,
            "stability": 0.85,
        },
    )
    assert up.status_code == 200, up.text
    seal = client.post(f"/api/dus/{up.json()['id']}/seal", headers=auth)
    assert seal.status_code == 200, seal.text
    issued = client.post(
        "/api/certificates/post_formal",
        headers=auth,
        json={"season_id": season["id"], "variety_id": variety["id"],
              "conclusion": f"争用复现-{code}"},
    )
    assert issued.status_code == 200, issued.text
    return season["id"], issued.json()["id"]


def _token_for(username: str) -> dict:
    return {"Authorization": f"Bearer {issue_token(username, 'dispatcher')}"}


def _cumulative(client, auth, season_id: int) -> dict:
    board = client.get(f"/api/dashboard/season/{season_id}", headers=auth)
    assert board.status_code == 200, board.text
    return board.json()["cert_cumulative"]


def test_loser_of_void_dashboard_mutex_only_records_contention_trace(client, auth):
    """预先持住「作废看板互斥」：作废会话必败，只留争用痕，旗与账都不动。"""
    season_id, cert_id = _setup_formal_cert(client, auth, "持锁败方")
    holder_headers = _token_for("race-holder")

    grabbed = client.post(
        "/api/locks/acquire",
        headers=holder_headers,
        json={"lock_key": LOCK_KEY, "ttl_seconds": 300},
    )
    assert grabbed.status_code == 200, grabbed.text

    cum_before = _cumulative(client, auth, season_id)

    lost = client.post(
        f"/api/certificates/{cert_id}/void",
        headers=auth,
        json={"reason": "抢作废看板互斥失败"},
    )
    assert lost.status_code == 409, lost.text
    detail = lost.json()
    assert detail.get("code") == "void_dashboard_contended"
    assert detail.get("lock_key") == LOCK_KEY
    assert detail.get("holder") == "race-holder"

    # 落败会话禁止再灌累计：作废旗未翻、季账不动
    certs = client.get(f"/api/certificates?season_id={season_id}", headers=auth).json()["items"]
    target = next(c for c in certs if c["id"] == cert_id)
    assert target["cert_kind"] == "formal"
    cum_after = _cumulative(client, auth, season_id)
    assert cum_after["formal_total"] == cum_before["formal_total"]
    assert cum_after["revision"] == cum_before.get("revision", 0)

    # 只记看板争用痕
    logs = client.get(
        "/api/audit/logs?action=看板争用&limit=50", headers=auth
    ).json()["items"]
    traces = [
        x for x in logs
        if x["target"] == LOCK_KEY and "race-holder" in (x.get("detail_json") or "")
    ]
    assert traces, "落败会话必须落「看板争用」痕"

    # 持锁方释放后，主会话可正常作废收口
    released = client.post(
        "/api/locks/release", headers=holder_headers, json={"lock_key": LOCK_KEY}
    )
    assert released.status_code == 200, released.text
    won = client.post(f"/api/certificates/{cert_id}/void", headers=auth, json={})
    assert won.status_code == 200, won.text


def test_two_sessions_racing_mutex_settle_exactly_once(client, auth):
    """双路同刻抢同一证的作废：仅一路完成翻旗+重算，季账恰好扣一次。"""
    season_id, cert_id = _setup_formal_cert(client, auth, "双路同抢")
    before = _cumulative(client, auth, season_id)
    formal_before = before["formal_total"]

    headers_a = _token_for("race-session-a")
    headers_b = _token_for("race-session-b")
    barrier = threading.Barrier(2)
    outcomes: list[tuple[int, dict]] = []
    out_lock = threading.Lock()

    def fire(headers: dict) -> None:
        barrier.wait(timeout=10)
        resp = client.post(
            f"/api/certificates/{cert_id}/void", headers=headers, json={"reason": "race"}
        )
        try:
            payload = resp.json()
        except Exception:
            payload = {"raw": resp.text}
        with out_lock:
            outcomes.append((resp.status_code, payload))

    threads = [threading.Thread(target=fire, args=(headers_a,)),
               threading.Thread(target=fire, args=(headers_b,))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert all(not t.is_alive() for t in threads), "并发请求超时未收口"

    successes = [o for o in outcomes if o[0] == 200]
    conflicts = [o for o in outcomes if o[0] == 409]
    assert len(successes) == 1, f"必须恰好一路作废成功，实际 outcomes={outcomes}"
    assert len(conflicts) == 1, f"另一路必须被互斥拒绝，实际 outcomes={outcomes}"
    codes = {p.get("code") for _, p in conflicts}
    assert codes <= {"void_dashboard_contended", "cert_already_voided"}

    # 收口：旗已翻、账只扣一次、修订号只前进一次
    certs = client.get(f"/api/certificates?season_id={season_id}", headers=auth).json()["items"]
    assert next(c for c in certs if c["id"] == cert_id)["cert_kind"] == "voided"
    after = _cumulative(client, auth, season_id)
    assert after["formal_total"] == formal_before - 1, f"双成算未收口：{before} -> {after}"
    assert after["voided_total"] == before["voided_total"] + 1
    assert after["aligned"] is True

    # 互斥占位键不得残留（临界区收口后释放）
    locks = client.get("/api/locks", headers=auth).json()["items"]
    assert not any(l["lock_key"] == LOCK_KEY for l in locks), "作废看板互斥锁残留"


def _seal_rice_dus(client, auth):
    """SQ-2025A / VN-RY-01 的种子数据已备齐性状与重复，封存一次即可反复发证。"""
    seasons = client.get("/api/trials/seasons", headers=auth).json()["items"]
    season = next(s for s in seasons if s["code"] == "SQ-2025A")
    varieties = client.get("/api/trials/varieties", headers=auth).json()["items"]
    variety = next(v for v in varieties if v["code"] == "VN-RY-01")
    up = client.post(
        "/api/dus/reviews",
        headers=auth,
        json={
            "season_id": season["id"],
            "variety_id": variety["id"],
            "specificity": 0.92,
            "uniformity": 0.9,
            "stability": 0.85,
        },
    )
    assert up.status_code == 200, up.text
    seal = client.post(f"/api/dus/{up.json()['id']}/seal", headers=auth)
    assert seal.status_code == 200, seal.text
    return season["id"], variety["id"]


def _issue_formal(client, auth, season_id: int, variety_id: int, tag: str) -> int:
    issued = client.post(
        "/api/certificates/post_formal",
        headers=auth,
        json={"season_id": season_id, "variety_id": variety_id,
              "conclusion": f"争用压迫-{tag}"},
    )
    assert issued.status_code == 200, issued.text
    return issued.json()["id"]


def test_pressure_burst_racing_many_certs_no_double_settle(client, auth):
    """小规模压迫：10 张证各自起「同证双请求」抢「作废看板互斥」，逐轮收口。

    每轮两路同抢同一证的作废：必须一路 200、一路 409；
    全部完成后季账恰好扣 10，落败方均有看板争用痕。
    （P6 脚本以 64 轮 × 2 = 128 请求把同一压迫目标拉到 >110。）
    """
    round_n = 10
    season_id, variety_id = _seal_rice_dus(client, auth)
    cert_ids = [_issue_formal(client, auth, season_id, variety_id, f"burst-{i}")
                for i in range(round_n)]
    formal_before = _cumulative(client, auth, season_id)["formal_total"]
    assert formal_before == round_n

    all_contention_traces = 0
    for idx, cert_id in enumerate(cert_ids):
        barrier = threading.Barrier(2)
        codes: list[int] = []
        codes_lock = threading.Lock()

        def fire(tag: str) -> None:
            barrier.wait(timeout=15)
            h = _token_for(f"burst-{idx}-{tag}")
            r = client.post(f"/api/certificates/{cert_id}/void", headers=h, json={})
            with codes_lock:
                codes.append(r.status_code)

        ts = [threading.Thread(target=fire, args=("a",)),
              threading.Thread(target=fire, args=("b",))]
        for t in ts:
            t.start()
        for t in ts:
            t.join(timeout=30)
        assert sorted(codes) == [200, 409], f"第 {idx} 轮两路未收口：{codes}"

    after = _cumulative(client, auth, season_id)
    assert after["formal_total"] == 0, (
        f"压迫后累计扣减错误：before={formal_before} after={after['formal_total']}"
    )
    assert after["voided_total"] == round_n
    assert after["aligned"] is True
    locks = client.get("/api/locks", headers=auth).json()["items"]
    assert not any(l["lock_key"] == LOCK_KEY for l in locks)

    logs = client.get("/api/audit/logs?limit=300", headers=auth).json()["items"]
    # 每个落败路必留痕：抢锁即败=「看板争用」；晚到一步见已作废=「作废重复」。
    # 两条路径都不翻旗、不灌累计；持锁即败的精确断言见上一个测试。
    loser_traces = [x for x in logs if x["action"] in ("看板争用", "作废重复")]
    assert len(loser_traces) >= round_n, (
        f"每轮落败方都应留争用/重复痕，实际 {len(loser_traces)} 条："
        f"{[x['action'] for x in logs]}"
    )
    # 注：持锁即败的「看板争用」精确路径由
    # test_loser_of_void_dashboard_mutex_only_records_contention_trace 钉死；
    # 真实 HTTP 高并发下的抢锁压迫由 scripts 同名脚本 race_st_b10_void 的 P6 段执行。
