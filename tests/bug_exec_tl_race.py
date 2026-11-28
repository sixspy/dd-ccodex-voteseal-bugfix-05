"""BUGFIX-05 回执修锚 · 争用失败测

复现「执行回写时锁互斥」：两路并发抢同一时锁执行时，若互斥失效会双写正式回执、
时锁终态被覆盖，败方残留正式改动。胜方落库、败方只痕、正式只增一份。
本测试在修复前必须为红。

压测命令：duel_exec_skip_tl
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

import db as dbmod  # noqa: E402

DB_FILE = ROOT / "data" / "test_bug_exec_tl_race.db"
THREADS = 4
ROUNDS = 20


from app import app  # noqa: E402
from execute_svc import ExecuteIn, execute  # noqa: E402


def _login(client: TestClient) -> dict:
    r = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _reset_queue(conn) -> None:
    if not conn.execute(
        "SELECT 1 FROM audit_logs WHERE action='stub.l1_ready' LIMIT 1"
    ).fetchone():
        conn.execute(
            "INSERT INTO audit_logs(code,actor,action,target,detail,created_at) "
            "VALUES(?,?,?,?,?,?)",
            ("AUD-L1-READY-RACE", "system", "stub.l1_ready", "l1_rpc", "测试接通", time.time()),
        )
    conn.execute(
        "UPDATE timelock_queue SET status='ready', executed_at=NULL, eta_at=? WHERE id=1",
        (time.time() - 30,),
    )
    conn.execute("UPDATE proposals SET status='queued' WHERE id=3")
    conn.execute("DELETE FROM execution_receipts WHERE queue_id=1")
    conn.execute("DELETE FROM resource_locks WHERE resource_key='execute:1'")
    conn.commit()


@pytest.fixture(scope="module")
def client():
    dbmod.DB_PATH = DB_FILE
    if DB_FILE.exists():
        DB_FILE.unlink()
    dbmod.init_db()
    with TestClient(app) as c:
        yield c


def _round_barrier() -> tuple[threading.Barrier, list]:
    barrier = threading.Barrier(THREADS)
    results: list = []
    lock = threading.Lock()

    def worker(i: int) -> None:
        barrier.wait()
        code = f"RX-RACE-{uuid.uuid4().hex[:12]}"
        try:
            execute(ExecuteIn(code=code, queue_id=1, note="race"), user={"username": f"racer{i}"})
            with lock:
                results.append(("won", i, code))
        except HTTPException as exc:
            with lock:
                results.append(("lost", i, exc.status_code, code, str(exc.detail)))
        except Exception as exc:  # noqa: BLE001
            with lock:
                results.append(("error", i, type(exc).__name__, code))

    return barrier, results, worker


def test_execute_writeback_mutex(client):
    h = _login(client)
    for _ in range(ROUNDS):
        with dbmod.connect() as conn:
            _reset_queue(conn)
            base_traces = conn.execute(
                "SELECT COUNT(*) FROM audit_logs WHERE action='execute.contended'"
            ).fetchone()[0]
        barrier, results, worker = _round_barrier()
        threads = [threading.Thread(target=worker, args=(i,)) for i in range(THREADS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        winners = [r for r in results if r[0] == "won"]
        losers = [r for r in results if r[0] == "lost"]
        errors = [r for r in results if r[0] == "error"]
        assert not errors, f"争用出现异常结果：{errors}"
        assert len(winners) == 1, f"胜方应恰好一路，实得 {winners}"
        assert len(losers) == THREADS - 1, f"败方数不符：{result_summary(results)}"

        with dbmod.connect() as conn:
            official = conn.execute(
                "SELECT * FROM execution_receipts WHERE queue_id=1 AND status='official'"
            ).fetchall()
            assert len(official) == 1, f"正式回执必须恰好一份，实得 {len(official)}"
            assert official[0]["code"] == winners[0][2], "落库回执应属胜方"

            tl = conn.execute("SELECT * FROM timelock_queue WHERE id=1").fetchone()
            assert tl["status"] == "executed", f"时锁终态={tl['status']}"
            assert tl["executed_at"] == official[0]["created_at"], "时锁终态与回执不同刻"
            assert conn.execute("SELECT COUNT(*) FROM resource_locks").fetchone()[0] == 0, "争用锁泄漏"

            # 败方只痕：败方回执号不得写入正式回执；凡因互斥落败的必须留争用痕迹，
            # 且争用痕迹总数不得超过败方数（败方零正式改、不虚增）。
            for lost in losers:
                assert conn.execute(
                    "SELECT 1 FROM execution_receipts WHERE code=?", (lost[3],)
                ).fetchone() is None, f"败方回执进入了正式区：{lost[3]}"
            contended = [
                lost for lost in losers
                if lost[2] == 409 and "争用" in (lost[4] if len(lost) > 4 else "")
            ]
            lost_traces = conn.execute(
                "SELECT COUNT(*) FROM audit_logs WHERE action='execute.contended'"
            ).fetchone()[0] - base_traces
            assert lost_traces >= len(contended), (
                f"互斥落败 {len(contended)} 路，本轮争用痕迹仅 {lost_traces} 笔"
            )
            assert lost_traces <= len(losers), (
                f"本轮争用痕迹 {lost_traces} 超过败方 {len(losers)}，疑似双写"
            )


def result_summary(results: list) -> dict:
    return {"won": sum(1 for r in results if r[0] == "won"),
            "lost": sum(1 for r in results if r[0] == "lost"),
            "error": sum(1 for r in results if r[0] == "error")}
