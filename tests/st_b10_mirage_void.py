"""seedtrial-bugfix-10 · 失败测乙：审定总览把已作废证仍标有效（st_b10_mirage_void）。

盯点（乙 / 海市蜃楼假绿）：
1. 审定总览 /api/dashboard/overview 的「正式证」口径必须只数 cert_kind='formal'，
   已作废证不得仍被标成有效正式证；
2. 埋点页灯 paint_10（埋雷夹具「作废证泄漏进正式累计」）不得再无条件回报
   「口径已齐」、不得把全部证书数当 formal；灯与账必须同窗对读、失准即翻黄。

修前本文件应红：overview 与 paint_lamp 的 formal 把 voided 混计，
paint_10.lamp 恒 aligned=True / chip='口径已齐'。
"""
from __future__ import annotations

import db as dbmod
import paint_10

SEASON_ID = 1  # 种子目录首个试验季 SQ-2025A
VARIETY_ID = 1  # 种子目录首个水稻品种 VN-RY-01


def _seal_and_issue_formal(client, auth, conclusion: str = "乙路径复现发证"):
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
            "specificity": 0.91,
            "uniformity": 0.87,
            "stability": 0.8,
        },
    )
    assert up.status_code == 200, up.text
    seal = client.post(f"/api/dus/{up.json()['id']}/seal", headers=auth)
    assert seal.status_code == 200, seal.text
    issued = client.post(
        "/api/certificates/post_formal",
        headers=auth,
        json={"season_id": season["id"], "variety_id": variety["id"],
              "conclusion": conclusion},
    )
    assert issued.status_code == 200, issued.text
    return season["id"], variety["id"], issued.json()["id"]


def test_overview_marks_voided_cert_as_void_not_valid(client, auth):
    """作废翻旗后，审定总览不得把已作废证仍标有效；页灯必须同步变实。"""
    season_id, _vid, cert_id = _seal_and_issue_formal(client, auth)

    before = client.get("/api/dashboard/overview", headers=auth).json()
    assert before["certs_formal"] == 1

    voided = client.post(
        f"/api/certificates/{cert_id}/void", headers=auth, json={"reason": "乙路径"}
    )
    assert voided.status_code == 200, voided.text

    overview = client.get("/api/dashboard/overview", headers=auth).json()
    # 核心盯点：已作废证不得仍占「正式证（有效）」
    assert overview["certs_formal"] == 0, (
        f"审定总览仍把已作废证标为有效正式：certs_formal={overview['certs_formal']}"
    )
    assert overview["certs_voided"] == 1

    chip = overview["paint_chip"]
    assert chip["formal"] == 0, f"页灯 formal 口径仍含作废/全部证书：{chip.get('formal')}"
    assert chip["voided"] == 1
    assert chip["aligned"] is True, "单写口同事务收口后，灯与季账必须一致"
    assert chip["chip"] == paint_10.OK_CHIP

    certs = client.get(f"/api/certificates?season_id={season_id}", headers=auth).json()["items"]
    target = next(c for c in certs if c["id"] == cert_id)
    assert target["cert_kind"] == "voided"
    assert target["kind_label"] == "已作废"
    # 列表里不允许出现 kind=voided 却带正式有效标签的行
    for c in certs:
        if c["cert_kind"] == "voided":
            assert c["kind_label"] != "正式审定证"


def test_buried_mine_lamp_detects_void_leak_in_same_window(client, auth):
    """埋雷夹具复现：绕过写口直接埋一张 formal + 一张 voided，

    旧口径（formal IN ('formal','voided') / lamp.overlay_formal=COUNT(*)）
    会把作废证算作正式且页灯假绿；修复后总览计数正确、页灯对读撕裂并翻黄。
    """
    # 用 conftest 已 patch 的同一个临时库直接埋雷（作废旗状态由库内行表达）
    conn = dbmod.connect()
    try:
        ts = dbmod.now_iso()
        conn.execute(
            """INSERT INTO certificates(season_id,variety_id,dus_id,cert_no,cert_kind,
                   conclusion,created_at,created_by)
               VALUES (?,?,NULL,?,?,?,?,?)""",
            (SEASON_ID, VARIETY_ID, "T-MINE-F-1", "formal", "埋雷正式证", ts, "mine"),
        )
        conn.execute(
            """INSERT INTO certificates(season_id,variety_id,dus_id,cert_no,cert_kind,
                   conclusion,created_at,created_by)
               VALUES (?,?,NULL,?,?,?,?,?)""",
            (SEASON_ID, VARIETY_ID, "T-MINE-V-1", "voided", "埋雷作废证", ts, "mine"),
        )
        conn.commit()

        # 埋雷夹具自身的页灯聚合
        lamp_payload = paint_10.lamp(conn)
        assert lamp_payload["formal"] == 1, (
            "埋雷页灯把作废证计入 formal（overlay_formal=COUNT(*) 泄漏）："
            f"lamp.formal={lamp_payload['formal']}"
        )
        assert lamp_payload["voided"] == 1
        # 绕过单写口造成账实撕裂时，灯不得再无条件报「口径已齐」
        assert lamp_payload["aligned"] is False
        assert lamp_payload["chip"] != paint_10.OK_CHIP
    finally:
        conn.close()

    # 审定总览读口必须与库内作废旗同窗：formal 只数 1 张正式
    overview = client.get("/api/dashboard/overview", headers=auth).json()
    assert overview["certs_formal"] == 1, (
        f"总览正式数混计作废证：{overview['certs_formal']}（期望 1）"
    )
    assert overview["certs_voided"] == 1
    assert overview["paint_chip"]["aligned"] is False
