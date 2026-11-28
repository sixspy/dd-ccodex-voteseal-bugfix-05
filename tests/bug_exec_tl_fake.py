"""BUGFIX-05 回执修锚 · 失败测乙

复现「治理报表把旧 ready 当成仍可执行，给出假绿水位」：
执行回执正式落库后，时锁水位与总览不得再把该条目计入可执行/排队水位。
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

DB_FILE = ROOT / "data" / "test_bug_exec_tl_fake.db"


from app import app  # noqa: E402


def _login(client: TestClient) -> dict:
    r = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _arm_ready_queue(conn, queue_id: int) -> None:
    if not conn.execute(
        "SELECT 1 FROM audit_logs WHERE action='stub.l1_ready' LIMIT 1"
    ).fetchone():
        conn.execute(
            "INSERT INTO audit_logs(code,actor,action,target,detail,created_at) "
            "VALUES(?,?,?,?,?,?)",
            ("AUD-L1-READY-FAKE", "system", "stub.l1_ready", "l1_rpc", "测试接通", time.time()),
        )
    conn.execute(
        "UPDATE timelock_queue SET status='ready', executed_at=NULL, eta_at=? WHERE id=?",
        (time.time() - 30, queue_id),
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


def _waterline(client, h) -> dict:
    return client.get("/api/reports/timelock-waterline", headers=h).json()


def _ready_count(water: dict) -> int:
    return sum(r["count"] for r in water["by_status"] if r["status"] == "ready")


def test_waterline_not_repeat_executable_after_receipt(client):
    h = _login(client)
    with dbmod.connect() as conn:
        _arm_ready_queue(conn, 1)

    before = _waterline(client, h)
    assert _ready_count(before) >= 1, "前置：时锁应处于可执行水位"

    code = f"RX-FAKE-{uuid.uuid4().hex[:10]}"
    r = client.post("/api/execute", headers=h, json={"code": code, "queue_id": 1})
    assert r.status_code == 200, r.text

    after = _waterline(client, h)
    executed = [r for r in after["by_status"] if r["status"] == "executed"]
    assert executed and sum(x["count"] for x in executed) >= 1, "执行后水位应体现 executed"
    zero_ready = _ready_count(after)
    assert zero_ready == 0, f"执行回执落库后水位仍报可执行 {zero_ready} 条（假绿）"

    # 总览同样不得把已执行条目计为可执行。
    dash = client.get("/api/dashboard", headers=h).json()
    assert dash["timelock_ready"] == 0, f"总览仍报可执行 {dash['timelock_ready']} 条（假绿）"

    # 执行时延报表必须能看到该条回执对应的时锁终态。
    latency = client.get("/api/reports/execution-latency", headers=h).json()
    assert any(i["code"] == "TL-001" for i in latency["items"]), "已执行时锁未进入时延报表"
