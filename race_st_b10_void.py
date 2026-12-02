#!/usr/bin/env python3
"""race_st_b10_void — seedtrial-bugfix-10「作废证泄漏进正式累计」并发双请求压迫脚本。

修包要求（任务编号 seedtrial-bugfix-10）：
  * 并发修段另起占位键「作废看板互斥」：两路抢锁不得双成算，落败会话只记
    「看板争用」痕，作废旗禁再灌累计；
  * P6 压迫目标大于 110（请求数 / 峰值并发），不得跳过。

本脚本默认**自动拉起一个临时库的真实 uvicorn 进程**（SEEDTRIAL_DB 指向
mkdtemp 下的 race_st_b10_void.db），绝不触碰现网 data/seedtrial.db；
也可用 BASE_URL 指向已在运行的实例：

    python race_st_b10_void.py                         # 自起临时服务，跑完收口
    BASE_URL=http://127.0.0.1:8000 python race_st_b10_void.py
    P6_DENY_N=128 P6_ROUNDS=64 python race_st_b10_void.py

P6 两段：
  P6a  预持「作废看板互斥」(race-hold)，128 路屏障同发、各打一张不同正式证：
       必须全部 409 void_dashboard_contended（holder=race-hold），
       落 >=128 条「看板争用」痕，128 张证仍 formal，季账 formal/revision 零变动。
  P6b  64 轮「同证双请求」屏障竞速（128 请求）：每轮恰好一路 200、一路 409
       （void_dashboard_contended 或 cert_already_voided）；收口后 64 张全 voided，
       季账 formal 恰为 P6a 批次 128、voided=64、revision 恰好前进 64、aligned=True，
       占位键无残留，每个落败会话各留一条痕。

P6 总请求 = 128 + 64*2 = 256（>110），P6a 单波峰值并发 = 128（>110）。
退出码 0 = 全部不变量成立。仅用标准库；服务端进程优先使用
/home/node/.venvs/seedtrial/bin/python（含 fastapi/uvicorn）。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"

LOCK_KEY = "作废看板互斥"
SEASON_CODE = "SQ-2025A"
VARIETY_CODE = "VN-RY-01"
HMAC_SECRET = b"seedtrial-lab-auth-key"  # 与 backend/auth.py 同一自签令牌口径

P6_DENY_N = int(os.environ.get("P6_DENY_N", "128"))   # P6a 预持锁否决波路数
P6_ROUNDS = int(os.environ.get("P6_ROUNDS", "64"))     # P6b 同证双抢轮数
P6_TARGET = 110

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    CHECKS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    return bool(ok)


# ---------------------------------------------------------------- 令牌 / HTTP

def mint_token(username: str, role: str = "dispatcher", ttl: int = 86400) -> str:
    """复刻 backend/auth.py 的 HMAC 自签令牌（测试/脚本可直接 mint 任意会话名）。"""
    exp = int(time.time()) + ttl
    payload = f"{username}|{role}|{exp}"
    sig = hmac.new(HMAC_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    return f"{payload}|{sig}"


def http_call(base: str, method: str, path: str, token: str | None = None,
              body: dict | None = None, timeout: float = 60.0):
    """返回 (status, json_payload|None, raw_text)；客户端层错误 status=0。"""
    url = base.rstrip("/") + path
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", 'replace')
            status = resp.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        status = e.code
    except (urllib.error.URLError, TimeoutError, OSError) as e:  # 连接拒绝/超时/重置
        return 0, None, f"CLIENT_ERROR:{type(e).__name__}:{e}"
    try:
        payload = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        payload = None
    return status, payload, raw


# ---------------------------------------------------------------- 服务进程

def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def start_server():
    """返回 (base_url, proc|None, log_fh|None, tmpdir|None)。BASE_URL 模式不托管进程。"""
    base = os.environ.get("BASE_URL", "").strip().rstrip("/")
    if base:
        print(f"[setup] 复用外部实例 BASE_URL={base}")
        deadline = time.time() + 30
        while time.time() < deadline:
            st, payload, _ = http_call(base, "GET", "/api/health", timeout=5)
            if st == 200 and payload and payload.get("ok"):
                return base, None, None, None
            time.sleep(0.4)
        raise RuntimeError(f"BASE_URL 实例健康检查失败: {base}")

    port = int(os.environ.get("RACE_PORT") or _free_port())
    tmp = Path(tempfile.mkdtemp(prefix="race_st_b10_void_"))
    db_path = tmp / "race_st_b10_void.db"
    log_fh = open(tmp / "uvicorn.log", "wb")
    venv_py = Path("/home/node/.venvs/seedtrial/bin/python")
    py = os.environ.get("RACE_PYTHON") or (str(venv_py) if venv_py.exists() else sys.executable)
    env = os.environ.copy()
    env["SEEDTRIAL_DB"] = str(db_path)          # 隔离临时库，现网 data/seedtrial.db 不动
    env["SEEDTRIAL_STATIC"] = str(ROOT / "frontend")
    env["PYTHONUNBUFFERED"] = "1"
    proc = subprocess.Popen(
        [py, "-m", "uvicorn", "app:app", "--app-dir", str(BACKEND),
         "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        cwd=str(ROOT), env=env, stdout=log_fh, stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    print(f"[setup] 自起 uvicorn pid={proc.pid} py={py}")
    print(f"[setup] 临时库={db_path}")
    print(f"[setup] 服务日志={tmp / 'uvicorn.log'}  base={base}")

    deadline = time.time() + 60
    last = ""
    while time.time() < deadline:
        if proc.poll() is not None:
            log_fh.flush()
            tail = (tmp / "uvicorn.log").read_text(encoding="utf-8", errors="replace")[-2500:]
            raise RuntimeError(f"uvicorn 提前退出 code={proc.returncode}\n{tail}")
        st, payload, raw = http_call(base, "GET", "/api/health", timeout=5)
        if st == 200 and payload and payload.get("ok"):
            print(f"[setup] /api/health 就绪（{time.time() - (deadline - 60):.1f}s 内）")
            return base, proc, log_fh, tmp
        last = f"status={st} raw={raw[:160]}"
        time.sleep(0.4)
    raise RuntimeError(f"服务 60s 内未就绪：{last}")


def stop_server(proc, log_fh):
    if proc is None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=8)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    if log_fh is not None:
        log_fh.close()


# ---------------------------------------------------------------- 业务驱动

def run() -> int:
    wall0 = time.time()
    print("=" * 78)
    print("race_st_b10_void · seedtrial-bugfix-10 作废看板互斥并发压迫（P6 > 110）")
    print(f"P6a 否决波={P6_DENY_N} 路 | P6b 双抢轮={P6_ROUNDS} 轮 x2 | "
          f"P6 请求合计={P6_DENY_N + 2 * P6_ROUNDS}")
    print("=" * 78)

    base, proc, log_fh, tmp = start_server()
    pid = os.getpid()
    report = {
        "artifact": "race_st_b10_void",
        "task": "seedtrial-bugfix-10",
        "lock_key": LOCK_KEY,
        "base_url": base,
        "p6_deny_n": P6_DENY_N,
        "p6_rounds": P6_ROUNDS,
        "p6_requests": P6_DENY_N + 2 * P6_ROUNDS,
        "p6_peak_concurrency": P6_DENY_N,
        "checks": [],
    }
    try:
        # ---- P0 健康 -------------------------------------------------------
        st, health, raw = http_call(base, "GET", "/api/health")
        check("P0 /api/health 200", st == 200 and bool(health and health.get("ok")), raw[:200])

        # ---- P1 登录（真实 HTTP 鉴权链） -----------------------------------
        user = os.environ.get("RACE_USER", "dispatcher")
        pwd = os.environ.get("RACE_PASS", "seedtrial")
        st, login, raw = http_call(base, "POST", "/api/auth/login",
                                   body={"username": user, "password": pwd})
        if not check("P1 调度员登录", st == 200 and bool(login and login.get("token")), raw[:300]):
            return _finish(report, wall0, tmp, fatal="login failed")
        admin = login["token"]

        st, seasons_resp, raw = http_call(base, "GET", "/api/trials/seasons", token=admin)
        if st != 200:
            return _finish(report, wall0, tmp, fatal=f"seasons {st}: {raw[:200]}")
        season = next((s for s in seasons_resp["items"] if s["code"] == SEASON_CODE), None)
        st, vars_resp, raw = http_call(base, "GET", "/api/trials/varieties", token=admin)
        if st != 200:
            return _finish(report, wall0, tmp, fatal=f"varieties {st}: {raw[:200]}")
        variety = next((v for v in vars_resp["items"] if v["code"] == VARIETY_CODE), None)
        if season is None or variety is None:
            return _finish(report, wall0, tmp,
                           fatal=f"种子主数据缺失 season={SEASON_CODE} variety={VARIETY_CODE}")
        sid, vid = season["id"], variety["id"]
        print(f"[setup] 锁定 {SEASON_CODE} id={sid} / {VARIETY_CODE} id={vid}")

        # ---- DUS 齐套并封存（种子数据已备 3 重复 x 5 性状行） ----------------
        st, review, raw = http_call(base, "POST", "/api/dus/reviews", token=admin, body={
            "season_id": sid, "variety_id": vid,
            "specificity": 0.92, "uniformity": 0.90, "stability": 0.85,
        })
        if st != 200:
            return _finish(report, wall0, tmp, fatal=f"DUS review {st}: {raw[:300]}")
        dus_id = review["id"]
        st, seal, raw = http_call(base, "POST", f"/api/dus/{dus_id}/seal", token=admin)
        check("P2 DUS 封存（正式发证前置）", st == 200, f"status={st} {raw[:200]}")

        def issue_cert(tag: str) -> int:
            st, resp, raw = http_call(
                base, "POST", "/api/certificates/post_formal", token=admin,
                body={"season_id": sid, "variety_id": vid,
                      "conclusion": f"race_st_b10_void-{tag}"},
            )
            if st != 200:
                raise RuntimeError(f"发证失败 tag={tag} status={st} raw={raw[:300]}")
            return int(resp["id"])

        def cumulative() -> dict:
            st, board, raw = http_call(base, "GET", f"/api/dashboard/season/{sid}", token=admin)
            if st != 200 or "cert_cumulative" not in (board or {}):
                raise RuntimeError(f"季账看板读取失败 status={st} raw={raw[:300]}")
            return board["cert_cumulative"]

        def cert_kinds() -> dict[int, str]:
            st, resp, raw = http_call(base, "GET", f"/api/certificates?season_id={sid}", token=admin)
            if st != 200:
                raise RuntimeError(f"证书列表失败 status={st} raw={raw[:200]}")
            return {int(c["id"]): c["cert_kind"] for c in resp["items"]}

        def audit_items(action: str) -> list[dict]:
            path = f"/api/audit/logs?action={urllib.parse.quote(action)}&limit=300"
            st, resp, raw = http_call(base, "GET", path, token=admin)
            if st != 200:
                raise RuntimeError(f"审计读取失败 action={action} status={st} raw={raw[:200]}")
            return resp["items"]

        # ================================================================ P6a
        print(f"\n--- P6a：预持「{LOCK_KEY}」+ {P6_DENY_N} 路屏障同发（各打不同证） ---")
        deny_ids = [issue_cert(f"P6A-{i:03d}") for i in range(P6_DENY_N)]
        cum_a0 = cumulative()
        holder_name = f"race-hold-{pid}"
        holder_token = mint_token(holder_name)
        st, acq, raw = http_call(base, "POST", "/api/locks/acquire", token=holder_token,
                                 body={"lock_key": LOCK_KEY, "ttl_seconds": 600})
        check("P6a-0 预持占位锁成功", st == 200 and bool(acq and acq.get("holder") == holder_name),
              f"status={st} {raw[:200]}")
        if st != 200:
            return _finish(report, wall0, tmp, fatal="holder acquire failed")

        barrier_a = threading.Barrier(P6_DENY_N)
        outcomes_a: list[dict] = []
        out_lock = threading.Lock()

        def deny_worker(i: int, cid: int) -> None:
            tok = mint_token(f"race-deny-{i}-{pid}")
            try:
                barrier_a.wait(timeout=60)
            except threading.BrokenBarrierError:
                with out_lock:
                    outcomes_a.append({"i": i, "status": 0, "code": None,
                                       "holder": None, "raw": "BARRIER_BROKEN"})
                return
            t_start = time.time()
            st, payload, raw = http_call(
                base, "POST", f"/api/certificates/{cid}/void", token=tok,
                body={"reason": "P6a 占位锁否决压迫"}, timeout=90,
            )
            with out_lock:
                outcomes_a.append({
                    "i": i, "cid": cid, "status": st,
                    "code": (payload or {}).get("code"),
                    "holder": (payload or {}).get("holder"),
                    "raw": raw[:400], "latency": time.time() - t_start,
                })

        wave_a_start = time.time()
        with ThreadPoolExecutor(max_workers=P6_DENY_N) as pool:
            list(pool.map(lambda i: deny_worker(i, deny_ids[i]), range(P6_DENY_N)))
        wave_a_s = time.time() - wave_a_start
        report["p6a_wall_seconds"] = round(wave_a_s, 3)
        report["p6a_throughput_rps"] = round(P6_DENY_N / wave_a_s, 2)
        status_ct_a = Counter(o["status"] for o in outcomes_a)
        code_ct_a = Counter(o["code"] for o in outcomes_a)
        print(f"[P6a] 波次耗时 {wave_a_s:.2f}s，吞吐 {P6_DENY_N / wave_a_s:.1f} req/s；"
              f"status={dict(status_ct_a)} code={dict(code_ct_a)}")

        check(f"P6a-1 {P6_DENY_N} 路全部 409",
              len(outcomes_a) == P6_DENY_N and all(o["status"] == 409 for o in outcomes_a),
              f"status 分布={dict(status_ct_a)}")
        check("P6a-2 落败码全部 void_dashboard_contended",
              all(o["code"] == "void_dashboard_contended" for o in outcomes_a),
              f"code 分布={dict(code_ct_a)}")
        check("P6a-3 拒绝体 holder 均指向预持会话",
              all(o["holder"] == holder_name for o in outcomes_a),
              f"holders={dict(Counter(o['holder'] for o in outcomes_a))}")
        dirty_a = [o for o in outcomes_a
                   if o["status"] >= 500 or "database is locked" in o["raw"]
                   or "Traceback (most recent call last)" in o["raw"]]
        check("P6a-4 无 5xx / database is locked / 未捕获异常", not dirty_a,
              f"dirty={[(o['i'], o['status'], o['raw'][:120]) for o in dirty_a[:3]]}")

        cum_a1 = cumulative()
        check("P6a-5 季账 formal_total 零变动（落败禁灌累计）",
              cum_a1["formal_total"] == cum_a0["formal_total"],
              f"{cum_a0['formal_total']} -> {cum_a1['formal_total']}")
        check("P6a-6 季账 revision 零变动",
              cum_a1["revision"] == cum_a0["revision"],
              f"rev {cum_a0['revision']} -> {cum_a1['revision']}")
        check("P6a-7 同窗对齐 aligned=True", cum_a1.get("aligned") is True,
              f"aligned={cum_a1.get('aligned')}")

        kinds_after_a = cert_kinds()
        still_formal = sum(1 for cid in deny_ids if kinds_after_a.get(cid) == "formal")
        check(f"P6a-8 {P6_DENY_N} 张目标证全部仍 formal（作废旗未翻）",
              still_formal == P6_DENY_N, f"{still_formal}/{P6_DENY_N}")

        traces_a = [x for x in audit_items("看板争用")
                    if x.get("target") == LOCK_KEY
                    and str(x.get("actor", "")).startswith("race-deny-")]
        check(f"P6a-9 「看板争用」痕 >= {P6_DENY_N} 条（落败会话只记痕）",
              len(traces_a) >= P6_DENY_N, f"trace={len(traces_a)}")
        report["p6a_contention_traces"] = len(traces_a)

        st, rel, raw = http_call(base, "POST", "/api/locks/release", token=holder_token,
                                 body={"lock_key": LOCK_KEY})
        check("P6a-10 预持会话释放占位锁", st == 200 and bool(rel and rel.get("released") is True),
              f"status={st} {raw[:200]}")
        st, locks_resp, raw = http_call(base, "GET", "/api/locks", token=admin)
        residue_a = [l for l in (locks_resp or {}).get("items", []) if l["lock_key"] == LOCK_KEY]
        check("P6a-11 占位键释放后无残留", st == 200 and not residue_a, f"residue={residue_a}")

        # ================================================================ P6b
        print(f"\n--- P6b：{P6_ROUNDS} 轮同证双请求屏障竞速（共 {2 * P6_ROUNDS} 请求） ---")
        race_ids = [issue_cert(f"P6B-{i:03d}") for i in range(P6_ROUNDS)]
        cum_b0 = cumulative()
        rev_b0 = int(cum_b0["revision"])
        print(f"[P6b] 发证后季账基线 formal={cum_b0['formal_total']} "
              f"voided={cum_b0['voided_total']} revision={rev_b0}")

        pair_rows: list[dict] = []
        wave_b_start = time.time()
        for i, cid in enumerate(race_ids):
            barrier_b = threading.Barrier(2)
            outs: list[tuple[int, str | None, str]] = []
            outs_lock = threading.Lock()

            def fire(tag: str, i: int = i, cid: int = cid, barrier_b=barrier_b) -> None:
                tok = mint_token(f"race-settle-{i}-{tag}-{pid}")
                try:
                    barrier_b.wait(timeout=30)
                except threading.BrokenBarrierError:
                    with outs_lock:
                        outs.append((0, None, "BARRIER_BROKEN"))
                    return
                st, payload, raw = http_call(
                    base, "POST", f"/api/certificates/{cid}/void", token=tok,
                    body={"reason": f"P6b 同证双抢 round={i}"}, timeout=60,
                )
                with outs_lock:
                    outs.append((st, (payload or {}).get("code"), raw[:300]))

            threads = [threading.Thread(target=fire, args=("a",)),
                       threading.Thread(target=fire, args=("b",))]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=45)
            alive = [t.is_alive() for t in threads]
            pair_rows.append({
                "round": i, "cid": cid,
                "statuses": sorted(o[0] for o in outs),
                "codes": [o[1] for o in outs],
                "alive": alive,
                "raw": [o[2] for o in outs],
            })
        wave_b_s = time.time() - wave_b_start
        report["p6b_wall_seconds"] = round(wave_b_s, 3)
        report["p6b_requests"] = 2 * P6_ROUNDS
        print(f"[P6b] {P6_ROUNDS} 轮串行波次耗时 {wave_b_s:.2f}s")

        bad_rounds = [r for r in pair_rows
                       if r["statuses"] != [200, 409] or any(r["alive"])]
        conflict_codes = {c for r in pair_rows for st, c in zip(r["statuses"], r["codes"])
                          if st == 409 and c}
        dirty_b = [(r["round"], x) for r in pair_rows for x in r["raw"]
                   if "database is locked" in x or "Traceback (most recent call last)" in x]
        check(f"P6b-1 {P6_ROUNDS} 轮每轮恰好一路 200 / 一路 409，无线程超时",
              not bad_rounds, f"bad={[(r['round'], r['statuses'], r['alive']) for r in bad_rounds[:5]]}")
        check("P6b-2 落败码 ∈ {void_dashboard_contended, cert_already_voided}",
              conflict_codes <= {"void_dashboard_contended", "cert_already_voided"} and bool(conflict_codes),
              f"codes={sorted(conflict_codes)}")
        check("P6b-3 无锁库错误 / 未捕获异常", not dirty_b, f"dirty={dirty_b[:3]}")

        cum_b1 = cumulative()
        check(f"P6b-4 收口后 formal_total == P6a 批次 {P6_DENY_N}（P6b 64 张全剔、P6a 未串账）",
              cum_b1["formal_total"] == P6_DENY_N,
              f"formal={cum_b1['formal_total']} expected={P6_DENY_N}")
        check(f"P6b-5 voided_total == {P6_ROUNDS}（恰好扣一次/张）",
              cum_b1["voided_total"] == P6_ROUNDS,
              f"voided={cum_b1['voided_total']}")
        check("P6b-6 同窗对齐 aligned=True（账实未撕裂）", cum_b1.get("aligned") is True,
              f"aligned={cum_b1.get('aligned')}")
        check(f"P6b-7 revision 恰好前进 {P6_ROUNDS}（无双成算重复记账）",
              int(cum_b1["revision"]) == rev_b0 + P6_ROUNDS,
              f"rev {rev_b0} -> {cum_b1['revision']}")

        kinds_final = cert_kinds()
        b_voided = sum(1 for cid in race_ids if kinds_final.get(cid) == "voided")
        a_still = sum(1 for cid in deny_ids if kinds_final.get(cid) == "formal")
        check(f"P6b-8 P6b {P6_ROUNDS} 张证全部 voided", b_voided == P6_ROUNDS,
              f"{b_voided}/{P6_ROUNDS}")
        check(f"P6b-9 P6a {P6_DENY_N} 张证跨段仍 formal（争用否决未误伤）",
              a_still == P6_DENY_N, f"{a_still}/{P6_DENY_N}")

        st, locks_resp, raw = http_call(base, "GET", "/api/locks", token=admin)
        residue_b = [l for l in (locks_resp or {}).get("items", []) if l["lock_key"] == LOCK_KEY]
        check("P6b-10 全部竞速收口后占位键无残留", st == 200 and not residue_b,
              f"residue={residue_b}")

        # 落败痕有两种落点：抢锁即败=action「看板争用」（detail 含 actor）；
        # 晚到一步见已作废=action「作废重复」（actor 在审计行的 actor 列）。
        # 两条路径的 actor 都是本轮落败会话令牌名，按 actor 列精确计数。
        loser_logs = audit_items("看板争用") + audit_items("作废重复")
        b_traces = [x for x in loser_logs
                    if str(x.get("actor", "")).startswith(f"race-settle-")]
        check(f"P6b-11 每个落败会话各留一条痕（合计 >= {P6_ROUNDS}）",
              len(b_traces) >= P6_ROUNDS, f"race-settle 痕={len(b_traces)}")
        report["p6b_loser_traces"] = len(b_traces)
        report["p6b_conflict_codes"] = sorted(conflict_codes)

        # ---- P6 闸门 --------------------------------------------------------
        p6_requests = P6_DENY_N + 2 * P6_ROUNDS
        check(f"P6-GATE P6 请求数 {p6_requests} > {P6_TARGET}", p6_requests > P6_TARGET,
              f"p6_requests={p6_requests}")
        check(f"P6-GATE P6 峰值并发 {P6_DENY_N} > {P6_TARGET}", P6_DENY_N > P6_TARGET,
              f"peak_concurrency={P6_DENY_N}")

        # ---- 服务端日志无未捕获异常 / 锁库（真实 HTTP 压迫的干净度闸门） ----
        if tmp is not None:
            log_text = (tmp / "uvicorn.log").read_text(encoding="utf-8", errors="replace")
            log_bad = ("Traceback (most recent call last)" in log_text
                       or "database is locked" in log_text)
            check("P6-LOG uvicorn 日志无 Traceback / database is locked", not log_bad,
                  f"log_bytes={len(log_text)}")
            report["server_log"] = str(tmp / "uvicorn.log")

        return _finish(report, wall0, tmp)
    finally:
        stop_server(proc, log_fh)


def _finish(report: dict, wall0: float, tmp: Path | None, fatal: str | None = None) -> int:
    report["elapsed_seconds"] = round(time.time() - wall0, 2)
    report["checks"] = [{"name": n, "ok": ok, "detail": d} for n, ok, d in CHECKS]
    if fatal:
        report["fatal"] = fatal
        print(f"\n[FATAL] {fatal}")
    failed = [n for n, ok, _ in CHECKS if not ok]
    report["passed"] = len(CHECKS) - len(failed)
    report["failed"] = len(failed)
    report["result"] = "PASS" if not failed and not fatal else "FAIL"

    print("\n" + "=" * 78)
    print(f"检查合计 {len(CHECKS)}：PASS {report['passed']} / FAIL {report['failed']}"
          + (f" / FATAL={fatal}" if fatal else ""))
    print(f"P6 请求总数={report['p6_requests']} 峰值并发={report['p6_peak_concurrency']} "
          f"（闸门 >{P6_TARGET}） 总耗时={report['elapsed_seconds']}s")
    if tmp is not None:
        print(f"证据目录（临时库 + uvicorn.log）：{tmp}")
    print("-" * 78)
    print("JSON_SUMMARY=" + json.dumps(report, ensure_ascii=False))
    print("=" * 78)

    out_json = Path(os.environ.get("RACE_RESULT_JSON", "/tmp/race_st_b10_void_result.json"))
    try:
        out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"结果 JSON 已写入 {out_json}")
    except OSError:
        pass
    return 0 if report["result"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(run())
