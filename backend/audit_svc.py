"""审计查询。"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from auth import current_user
from db import connect, rows_to_list

router = APIRouter(prefix="/api/audit", tags=["audit"])


@router.get("")
def list_audit(limit: int = 100, user=Depends(current_user)):
    limit = max(1, min(limit, 500))
    with connect() as conn:
        return rows_to_list(
            conn.execute(
                "SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        )


@router.get("/execution-writeback")
def execution_writeback(user=Depends(current_user)):
    """执行回执与时锁终态对账：列出回执已正式落库但时锁未 executed 的条目。

    供审计页与交班核验；正常修复后应为空集。
    """
    with connect() as conn:
        rows = conn.execute(
            "SELECT r.code AS receipt_code, r.proposal_id, r.queue_id, r.tx_digest, "
            "r.created_at AS receipt_at, q.code AS queue_code, q.status AS queue_status, "
            "q.executed_at "
            "FROM execution_receipts r "
            "JOIN timelock_queue q ON q.id = r.queue_id "
            "WHERE r.status='official' AND q.status <> 'executed' "
            "ORDER BY r.id DESC"
        ).fetchall()
        pairs = conn.execute(
            "SELECT r.code AS receipt_code, r.tx_digest, q.code AS queue_code, "
            "q.status AS queue_status, q.executed_at, r.created_at AS receipt_at "
            "FROM execution_receipts r "
            "JOIN timelock_queue q ON q.id = r.queue_id "
            "WHERE r.status='official' AND q.status='executed' "
            "ORDER BY r.id DESC LIMIT 100"
        ).fetchall()
        return {
            "mismatch": rows_to_list(rows),
            "matched": rows_to_list(pairs),
        }
