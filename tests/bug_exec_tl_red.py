"""BUGFIX-05 回执修锚 · 失败测甲

复现「执行回执已正式落库，但时锁仍停在 ready」：
执行写入正式回执后必须同刻把时锁写为 executed，并且两者同源可追溯。
本测试在修复前必须为红。
"""
from __future__ import annotations

import os
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

import db as dbmod  # noqa: E402

DB_FILE = ROOT / "data" / "test_bug_exec_tl_red.db"


from app import app  # noqa: E402


def _login(client: TestClient) -> dict:
    r = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _arm_ready_queue(conn) -> None:
    """把种子里的 TL-001 / PROP-QUEUED 摆到可执行态，并放行 l1 闸。"""
    if not conn.execute(
        "SELECT 1 FROM audit_logs WHERE action='stub.l1_ready' LIMIT 1"
    ).fetchone():
        conn.execute(
            "INSERT INTO audit_logs(code,actor,action,target,detail,created_at) "
            "VALUES(?,?,?,?,?,?)",
            ("AUD-L1-READY-RED", "system", "stub.l1_ready", "l1_rpc", "测试接通", time.time()),
        )
    conn.execute(
        "UPDATE timelock_queue SET status='ready', eta_at=? WHERE id=1",
        (time.time() - 30,),
    )
    conn.execute("UPDATE proposals SET status='queued' WHERE id=3")
    conn.commit()


@pytest.fixture(scope="module")
def client():
    dbmod.DB_PATH = DB_FILE
    if DB_FILE.exists():
        DB_FILE.unlink()
    dbmod.init_db()
    with TestClient(app) as c:
        yield c


def test_receipt_and_timelock_writeback_same_ticket(client):
    h = _login(client)
    code = f"RX-RED-{uuid.uuid4().hex[:10]}"
    with dbmod.connect() as conn:
        _arm_ready_queue(conn)

    r = client.post("/api/execute", headers=h, json={"code": code, "queue_id": 1})
    assert r.status_code == 200, r.text
    receipt = r.json()
    assert receipt["status"] == "official"

    # 甲路径口径：回执正式落库的同一刻，时锁正式态必须是 executed。
    q = client.get("/api/timelock/1", headers=h).json()
    assert q["status"] == "executed", f"回执已正式落库但时锁仍为 {q['status']}"
    assert q["executed_at"] is not None
    assert q["executed_at"] == receipt["created_at"], "回执与时锁终态必须同刻"

    prop = client.get("/api/proposals/3", headers=h).json()
    assert prop["status"] == "executed"

    # 同票双写落痕：回执与时锁回写必须带同一 digest。
    logs = client.get("/api/audit", headers=h).json()
    receipt_logs = [
        x for x in logs if x["action"] == "execute.official" and x["target"] == code
    ]
    timelock_logs = [
        x for x in logs if x["action"] == "timelock.executed" and x["target"] == "TL-001"
    ]
    assert receipt_logs, "缺少执行回执落痕"
    assert timelock_logs, "缺少时锁回写落痕"
    assert receipt["tx_digest"] in receipt_logs[0]["detail"]
    assert receipt["tx_digest"] in timelock_logs[0]["detail"]
