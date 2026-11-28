"""治理报表：提案漏斗、时锁水位、算力集中度。"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from auth import current_user
from db import connect

router = APIRouter(prefix="/api/reports", tags=["reports"])


@router.get("/funnel")
def proposal_funnel(user=Depends(current_user)):
    stages = [
        "draft",
        "published",
        "voting",
        "passed",
        "failed",
        "queued",
        "executed",
        "vetoed",
        "cancelled",
    ]
    with connect() as conn:
        counts = {
            r["status"]: r["c"]
            for r in conn.execute(
                "SELECT status, COUNT(*) c FROM proposals GROUP BY status"
            ).fetchall()
        }
        return {
            "stages": [{"status": s, "count": int(counts.get(s, 0))} for s in stages],
            "total": sum(counts.values()),
        }


# BUGFIX-05 修锚：报表按「回执-时锁对账」判定可执行水位，不得把旧 ready 当仍可执行。
@router.get("/timelock-waterline")
def timelock_waterline(user=Depends(current_user)):
    with connect() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) c, "
            "MIN(eta_at) min_eta, MAX(eta_at) max_eta "
            "FROM timelock_queue GROUP BY status"
        ).fetchall()
        overdue_ready = conn.execute(
            "SELECT COUNT(*) c FROM timelock_queue "
            "WHERE status='queued' AND eta_at <= strftime('%s','now')"
        ).fetchone()["c"]
        # 对账：正式回执已落但时锁仍未 executed 的条目即「不再可执行」，须剔除。
        mismatched = conn.execute(
            "SELECT q.id FROM timelock_queue q "
            "JOIN execution_receipts r ON r.queue_id=q.id AND r.status='official' "
            "WHERE q.status NOT IN ('executed','vetoed','cancelled')"
        ).fetchall()
        mismatch_ids = {r["id"] for r in mismatched}
        by_status = []
        for r in rows:
            count = r["c"]
            if r["status"] in ("ready", "queued"):
                # 逐个扣除对账面显示已执行、实际仍留可执行态的陈旧条目。
                stale = conn.execute(
                    "SELECT COUNT(*) c FROM timelock_queue q "
                    "JOIN execution_receipts r ON r.queue_id=q.id AND r.status='official' "
                    "WHERE q.status=? AND q.status NOT IN ('executed','vetoed','cancelled')",
                    (r["status"],),
                ).fetchone()["c"]
                count = max(0, count - stale)
            by_status.append(
                {
                    "status": r["status"],
                    "count": count,
                    "min_eta": r["min_eta"],
                    "max_eta": r["max_eta"],
                }
            )
        return {
            "by_status": by_status,
            "queued_past_eta": overdue_ready,
            "receipt_writeback_mismatch": len(mismatch_ids),
        }


@router.get("/power-concentration")
def power_concentration(user=Depends(current_user)):
    with connect() as conn:
        dels = conn.execute(
            "SELECT address, display_name, voting_power FROM delegates "
            "WHERE status='active' ORDER BY voting_power DESC"
        ).fetchall()
        total = sum(float(d["voting_power"]) for d in dels) or 1.0
        top = []
        cum = 0.0
        for i, d in enumerate(dels[:10], start=1):
            share = float(d["voting_power"]) / total
            cum += share
            top.append(
                {
                    "rank": i,
                    "address": d["address"],
                    "display_name": d["display_name"],
                    "voting_power": d["voting_power"],
                    "share": round(share, 6),
                    "cumulative_share": round(cum, 6),
                }
            )
        herfindahl = sum((float(d["voting_power"]) / total) ** 2 for d in dels)
        return {
            "active_delegates": len(dels),
            "total_power": total,
            "herfindahl": round(herfindahl, 6),
            "top": top,
        }


@router.get("/execution-latency")
def execution_latency(user=Depends(current_user)):
    """从入队到执行的时延分布（仅已执行条目）。"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT q.code, q.proposal_id, q.queued_at, q.executed_at, "
            "(q.executed_at - q.queued_at) AS latency_secs "
            "FROM timelock_queue q WHERE q.status='executed' AND q.executed_at IS NOT NULL "
            "ORDER BY q.id DESC"
        ).fetchall()
        latencies = [float(r["latency_secs"]) for r in rows if r["latency_secs"] is not None]
        avg = sum(latencies) / len(latencies) if latencies else 0.0
        return {
            "count": len(latencies),
            "avg_latency_secs": avg,
            "max_latency_secs": max(latencies) if latencies else 0.0,
            "min_latency_secs": min(latencies) if latencies else 0.0,
            "items": [
                {
                    "code": r["code"],
                    "proposal_id": r["proposal_id"],
                    "queued_at": r["queued_at"],
                    "executed_at": r["executed_at"],
                    "latency_secs": r["latency_secs"],
                }
                for r in rows
            ],
        }
