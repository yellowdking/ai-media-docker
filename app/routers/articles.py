"""Articles listing, preview, online editing, file serving, and deletion routes."""

from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from ..db import (
    add_task_log,
    delete_article_and_storage,
    ensure_data_dirs,
    format_bytes,
    get_conn,
    get_data_dir,
    invalidate_disk_usage_cache,
    now_iso,
    today_str,
)
from ..html_utils import markdown_to_wechat_html, sanitize_wechat_html
from ..schemas import ArticleBatchDeleteRequest, ArticleUpdateRequest
from ..utils import DATE_RE, SAFE_FILENAME_RE, validate_date

router = APIRouter(prefix="/api/articles", tags=["articles"])


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        tmp_path.write_text(content, encoding="utf-8")
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _list_articles_sync(
    q: str | None,
    status: str | None,
    category: str | None,
    limit: int,
    offset: int,
) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if status and status.strip():
        clauses.append("status = ?")
        params.append(status.strip())
    if category and category.strip():
        clauses.append("category = ?")
        params.append(category.strip())
    if q and q.strip():
        clauses.append("(title LIKE ? OR subtitle LIKE ? OR date LIKE ? OR category LIKE ?)")
        like = f"%{q.strip()}%"
        params.extend([like, like, like, like])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with get_conn() as conn:
        total = int(conn.execute(f"SELECT COUNT(*) AS c FROM articles {where}", params).fetchone()["c"])
        rows = conn.execute(
            f"""
            SELECT date, title, subtitle, category, template, author, publish_mode,
                   review_passed, needs_manual_review, status, word_count, sources_count,
                   cover_path, ingested_at, updated_at
            FROM articles
            {where}
            ORDER BY date DESC
            LIMIT ? OFFSET ?
            """,
            [*params, limit, offset],
        ).fetchall()
    items = []
    for r in rows:
        d = dict(r)
        d["cover_url"] = f"/api/articles/{d['date']}/files/cover.png" if d.get("cover_path") else ""
        items.append(d)
    return {"items": items, "count": len(items), "total": total}


@router.get("")
async def list_articles(
    q: str | None = None,
    status: str | None = None,
    category: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    return await asyncio.to_thread(_list_articles_sync, q, status, category, limit, offset)


def _batch_delete_articles_sync(payload: ArticleBatchDeleteRequest) -> dict[str, Any]:
    target_dates: list[str] = []
    seen: set[str] = set()
    if payload.all:
        with get_conn() as conn:
            rows = conn.execute("SELECT date FROM articles ORDER BY date DESC").fetchall()
        for r in rows:
            d = str(r["date"])
            if DATE_RE.match(d) and d not in seen:
                seen.add(d)
                target_dates.append(d)
        dirs = ensure_data_dirs()
        for bucket in (dirs["articles"], dirs["incoming"]):
            if bucket.exists():
                for child in sorted(bucket.iterdir(), reverse=True):
                    if DATE_RE.match(child.name) and child.name not in seen:
                        seen.add(child.name)
                        target_dates.append(child.name)
    else:
        for raw in payload.dates:
            d = validate_date(str(raw).strip())
            if d not in seen:
                seen.add(d)
                target_dates.append(d)

    deleted_dates: list[str] = []
    total_removed_files = 0
    total_freed_bytes = 0
    for d in target_dates:
        res = delete_article_and_storage(d, reason="article_batch_delete", record_log=False)
        if res["existed"]:
            deleted_dates.append(d)
        total_removed_files += res["removed_files"]
        total_freed_bytes += res["freed_bytes"]

    freed_human = format_bytes(total_freed_bytes)
    with get_conn() as conn:
        add_task_log(
            conn,
            date_str=today_str(),
            stage="cleanup",
            status="completed",
            message=(
                f"批量清理文章与缓存（{'全部清空' if payload.all else '按勾选'}）："
                f"删除 {len(deleted_dates)} 篇、本地文件 {total_removed_files} 个，释放 {freed_human}"
            ),
            details={
                "all": payload.all,
                "deleted_count": len(deleted_dates),
                "deleted_dates": deleted_dates,
                "removed_files": total_removed_files,
                "freed_bytes": total_freed_bytes,
                "freed_human": freed_human,
            },
        )

    return {
        "ok": True,
        "deleted_count": len(deleted_dates),
        "deleted_dates": deleted_dates,
        "removed_files": total_removed_files,
        "freed_bytes": total_freed_bytes,
        "freed_human": freed_human,
    }


@router.post("/batch-delete")
async def batch_delete_articles(payload: ArticleBatchDeleteRequest) -> dict[str, Any]:
    return await asyncio.to_thread(_batch_delete_articles_sync, payload)


@router.delete("/{date}")
async def delete_article(date: str) -> dict[str, Any]:
    date_str = validate_date(date)
    res = await asyncio.to_thread(delete_article_and_storage, date_str, reason="article_delete", record_log=True)
    if not res["existed"]:
        raise HTTPException(status_code=404, detail="文章不存在")
    return res


def _build_article_detail_sync(date_str: str) -> dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM articles WHERE date = ?", (date_str,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"未找到文章: {date_str}")
        drafts = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM draft_tasks WHERE article_date = ? ORDER BY id DESC", (date_str,)
            ).fetchall()
        ]

    base = get_data_dir()
    art_dir = base / "articles" / date_str
    raw_html = (art_dir / "article.html").read_text(encoding="utf-8") if (art_dir / "article.html").exists() else ""
    md_content = (art_dir / "article.md").read_text(encoding="utf-8") if (art_dir / "article.md").exists() else ""

    item = dict(row)
    item["metadata"] = json.loads(item.pop("metadata_json") or "{}")
    item["sources"] = json.loads(item.pop("sources_json") or "{}")
    item["review"] = json.loads(item.pop("review_json") or "{}")
    item["article_html"] = sanitize_wechat_html(raw_html)
    item["article_md"] = md_content
    item["cover_url"] = f"/api/articles/{date_str}/files/cover.png" if item.get("cover_path") else ""
    item["draft_tasks"] = drafts
    return item


def _update_article_sync(date_str: str, payload: ArticleUpdateRequest) -> dict[str, Any]:
    clean_title = (payload.title or "").strip()
    if not clean_title or len(clean_title) > 120:
        raise HTTPException(status_code=400, detail="文章标题长度需在 1~120 字之间")

    clean_md = (payload.article_md or "").replace("\r\n", "\n").replace("\r", "\n").rstrip() + "\n"
    if len(re.sub(r"\s+", "", clean_md)) < 20:
        raise HTTPException(status_code=400, detail="正文内容至少需要 20 个非空白字符")

    clean_subtitle = (payload.subtitle or "").strip()
    clean_category = (payload.category or "").strip() or "AI新闻"
    clean_author = (payload.author or "").strip() or "资讯后台管理系统"

    article_html = sanitize_wechat_html(markdown_to_wechat_html(clean_md, title=clean_title))
    if not article_html:
        raise HTTPException(status_code=400, detail="正文排版转换结果为空")

    word_count = len(re.sub(r"\s+", "", clean_md))
    ts = now_iso()

    with get_conn() as conn:
        row = conn.execute("SELECT * FROM articles WHERE date = ?", (date_str,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"未找到文章: {date_str}")

        art_dir = get_data_dir() / "articles" / date_str
        art_dir.mkdir(parents=True, exist_ok=True)
        meta_path = art_dir / "metadata.json"
        if meta_path.exists():
            try:
                metadata = json.loads(meta_path.read_text(encoding="utf-8"))
                if not isinstance(metadata, dict):
                    metadata = {}
            except Exception:
                metadata = {}
        else:
            try:
                metadata = json.loads(row["metadata_json"] or "{}")
                if not isinstance(metadata, dict):
                    metadata = {}
            except Exception:
                metadata = {}

        metadata.setdefault("date", date_str)
        metadata["title"] = clean_title
        metadata["subtitle"] = clean_subtitle
        metadata["category"] = clean_category
        metadata["author"] = clean_author
        metadata["publish_mode"] = "draft_only"
        metadata["updated_at"] = ts

        _atomic_write_text(art_dir / "article.md", clean_md)
        _atomic_write_text(art_dir / "article.html", article_html)
        _atomic_write_text(meta_path, json.dumps(metadata, ensure_ascii=False, indent=2) + "\n")

        old_status = str(row["status"] or "ready")
        if old_status in ("draft_uploaded", "draft_failed"):
            new_status = "ready"
        elif old_status == "published_manual":
            new_status = "published_manual"
        else:
            new_status = old_status

        conn.execute(
            """
            UPDATE articles
            SET title = ?, subtitle = ?, category = ?, author = ?, publish_mode = 'draft_only',
                status = ?, word_count = ?, html_path = ?, md_path = ?, metadata_json = ?, updated_at = ?
            WHERE date = ?
            """,
            (
                clean_title,
                clean_subtitle,
                clean_category,
                clean_author,
                new_status,
                word_count,
                f"articles/{date_str}/article.html",
                f"articles/{date_str}/article.md",
                json.dumps(metadata, ensure_ascii=False),
                ts,
                date_str,
            ),
        )
        add_task_log(
            conn,
            date_str=date_str,
            stage="article_edit",
            status="completed",
            message=f"在线编辑保存文章《{clean_title}》（{word_count} 字）",
            details={
                "date": date_str,
                "title": clean_title,
                "category": clean_category,
                "word_count": word_count,
                "status": new_status,
            },
        )

    invalidate_disk_usage_cache()
    return {"ok": True, "item": _build_article_detail_sync(date_str)}


@router.get("/{date}")
async def get_article_detail(date: str) -> dict[str, Any]:
    date_str = validate_date(date)
    return await asyncio.to_thread(_build_article_detail_sync, date_str)


@router.put("/{date}")
async def update_article(date: str, payload: ArticleUpdateRequest) -> dict[str, Any]:
    date_str = validate_date(date)
    return await asyncio.to_thread(_update_article_sync, date_str, payload)


def _resolve_article_file_sync(date_str: str, filename: str) -> Path:
    target = (get_data_dir() / "articles" / date_str / filename).resolve()
    root = (get_data_dir() / "articles" / date_str).resolve()
    if root not in target.parents or not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    return target


@router.get("/{date}/files/{filename}")
async def get_article_file(date: str, filename: str) -> FileResponse:
    date_str = validate_date(date)
    if not SAFE_FILENAME_RE.match(filename):
        raise HTTPException(status_code=400, detail="非法文件名")
    target = await asyncio.to_thread(_resolve_article_file_sync, date_str, filename)
    return FileResponse(path=str(target))
