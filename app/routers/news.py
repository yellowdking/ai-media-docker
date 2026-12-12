"""News management, batch operations, and one-click translate/publish routes."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from ..db import add_task_log, get_conn, today_str
from ..schemas import NewsBatchRequest, NewsUpdate
from ..services.drafts import publish_news_to_draft

router = APIRouter(prefix="/api/news", tags=["news"])


def _build_news_where(
    date: str | None = None,
    status: str | None = None,
    category: str | None = None,
    q: str | None = None,
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if date and date.strip():
        clauses.append("date = ?")
        params.append(date.strip())
    if status and status.strip():
        clauses.append("status = ?")
        params.append(status.strip())
    if category and category.strip():
        clauses.append("category = ?")
        params.append(category.strip())
    if q and q.strip():
        clauses.append("(title LIKE ? OR summary LIKE ? OR source_name LIKE ?)")
        like = f"%{q.strip()}%"
        params.extend([like, like, like])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where, params


def _list_news_sync(
    date: str | None,
    status: str | None,
    category: str | None,
    q: str | None,
    limit: int,
    offset: int,
) -> dict[str, Any]:
    where, params = _build_news_where(date=date, status=status, category=category, q=q)
    with get_conn() as conn:
        total = int(conn.execute(f"SELECT COUNT(*) AS c FROM news_items {where}", params).fetchone()["c"])
        rows = conn.execute(
            f"SELECT * FROM news_items {where} ORDER BY date DESC, score DESC, published_at DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
    items = [dict(r) for r in rows]
    return {"items": items, "count": len(items), "total": total}


def _batch_news_sync(payload: NewsBatchRequest) -> dict[str, Any]:
    if payload.all:
        where, params = _build_news_where(
            date=payload.date,
            status=payload.status,
            category=payload.category,
            q=payload.q,
        )
    else:
        seen: set[str] = set()
        clean_ids: list[str] = []
        for raw_id in payload.ids:
            nid = str(raw_id or "").strip()
            if nid and nid not in seen:
                seen.add(nid)
                clean_ids.append(nid)
        if not clean_ids:
            return {"ok": True, "action": payload.action, "affected": 0}
        placeholders = ",".join("?" for _ in clean_ids)
        where = f"WHERE id IN ({placeholders})"
        params = clean_ids

    with get_conn() as conn:
        if payload.action == "delete":
            cur = conn.execute(f"DELETE FROM news_items {where}", params)
            affected = int(cur.rowcount or 0)
            add_task_log(
                conn,
                date_str=today_str(),
                stage="cleanup",
                status="completed",
                message=f"批量清理资讯（{'按筛选清空' if payload.all else '按勾选'}）：删除 {affected} 条",
                details={
                    "action": payload.action,
                    "all": payload.all,
                    "affected": affected,
                    "status": payload.status,
                    "category": payload.category,
                    "date": payload.date,
                },
            )
        else:
            target_status = "ignored" if payload.action == "ignore" else "candidate"
            cur = conn.execute(f"UPDATE news_items SET status = ? {where}", [target_status, *params])
            affected = int(cur.rowcount or 0)

    return {"ok": True, "action": payload.action, "affected": affected}


def _update_news_status_sync(news_id: str, status: str) -> dict[str, Any]:
    with get_conn() as conn:
        cur = conn.execute("UPDATE news_items SET status = ? WHERE id = ?", (status, news_id))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="资讯不存在")
        row = conn.execute("SELECT * FROM news_items WHERE id = ?", (news_id,)).fetchone()
    return {"ok": True, "item": dict(row)}


def _delete_news_item_sync(news_id: str) -> dict[str, Any]:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM news_items WHERE id = ?", (news_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="资讯不存在")
    return {"ok": True, "id": news_id}


@router.get("")
async def list_news(
    date: str | None = None,
    status: str | None = None,
    category: str | None = None,
    q: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    return await asyncio.to_thread(_list_news_sync, date, status, category, q, limit, offset)


@router.post("/batch")
async def batch_news(payload: NewsBatchRequest) -> dict[str, Any]:
    return await asyncio.to_thread(_batch_news_sync, payload)


@router.patch("/{news_id}")
async def update_news_status(news_id: str, payload: NewsUpdate) -> dict[str, Any]:
    return await asyncio.to_thread(_update_news_status_sync, news_id, payload.status)


@router.delete("/{news_id}")
async def delete_news_item(news_id: str) -> dict[str, Any]:
    return await asyncio.to_thread(_delete_news_item_sync, news_id)


@router.post("/{news_id}/publish")
async def publish_news(news_id: str) -> dict[str, Any]:
    return await publish_news_to_draft(news_id)
