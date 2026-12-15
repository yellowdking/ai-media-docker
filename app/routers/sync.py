"""Dedicated HTTPS Bearer-token sync API for Windows -> Debian article uploads."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile

from ..auth import require_sync_token
from ..db import ensure_data_dirs, get_conn, today_str
from ..services.drafts import PUBLISH_MODE, execute_draft_upload
from ..services.ingest import ingest_article_from_incoming
from ..utils import (
    APP_VERSION,
    OPTIONAL_INGEST_FILES,
    REQUIRED_ARTICLE_FILES,
    SAFE_FILENAME_RE,
    validate_date,
)

router = APIRouter(
    prefix="/api/sync",
    tags=["sync"],
    dependencies=[Depends(require_sync_token)],
)

ALLOWED_SYNC_FILES = frozenset(REQUIRED_ARTICLE_FILES) | frozenset(OPTIONAL_INGEST_FILES)
MAX_SYNC_FILES = 12
MAX_SYNC_FILE_BYTES = 10 * 1024 * 1024
MAX_SYNC_TOTAL_BYTES = 25 * 1024 * 1024


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        tmp_path.write_bytes(data)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _write_incoming_and_ingest(date_str: str, payloads: dict[str, bytes]) -> tuple[list[str], dict[str, Any]]:
    dirs = ensure_data_dirs()
    incoming_dir = dirs["incoming"] / date_str
    incoming_dir.mkdir(parents=True, exist_ok=True)

    # Write content files first and manifest.json last so partial batches never look complete
    ordered_names = sorted(payloads.keys(), key=lambda name: (1 if name == "manifest.json" else 0, name))
    for fname in ordered_names:
        _atomic_write_bytes(incoming_dir / fname, payloads[fname])

    ingest_result = ingest_article_from_incoming(date_str)
    return ordered_names, ingest_result


@router.get("/status")
async def sync_status() -> dict[str, Any]:
    return {
        "ok": True,
        "service": "ai-media-server",
        "version": APP_VERSION,
        "publish_mode": PUBLISH_MODE,
    }


def _collect_published_sync_info(day: str) -> dict[str, Any]:
    with get_conn() as conn:
        art_rows = conn.execute(
            "SELECT date, title, sources_json FROM articles ORDER BY date DESC"
        ).fetchall()
        pub_rows = conn.execute(
            "SELECT article_date, title FROM publish_records ORDER BY id DESC"
        ).fetchall()
        news_rows = conn.execute(
            "SELECT title, url FROM news_items WHERE status IN ('published', 'ignored')"
        ).fetchall()

    existing_slots: list[str] = []
    published_titles: list[str] = []
    published_urls: list[str] = []
    seen_titles: set[str] = set()
    seen_urls: set[str] = set()

    def _add_title(val: Any) -> None:
        t = str(val or "").strip()
        if t and t not in seen_titles:
            seen_titles.add(t)
            published_titles.append(t)

    def _add_url(val: Any) -> None:
        u = str(val or "").strip()
        if u and u not in seen_urls:
            seen_urls.add(u)
            published_urls.append(u)

    for row in art_rows:
        art_date = str(row["date"] or "").strip()
        if art_date == day or art_date.startswith(f"{day}-"):
            existing_slots.append(art_date)
        _add_title(row["title"])
        raw_sources = row["sources_json"] or "{}"
        try:
            src_obj = json.loads(raw_sources)
        except (TypeError, ValueError):
            src_obj = {}
        src_list = src_obj.get("sources", []) if isinstance(src_obj, dict) else []
        if isinstance(src_list, list):
            for s in src_list:
                if isinstance(s, dict):
                    _add_title(s.get("title"))
                    _add_url(s.get("url"))

    for row in pub_rows:
        _add_title(row["title"])

    for row in news_rows:
        _add_title(row["title"])
        _add_url(row["url"])

    existing_slots = sorted(set(existing_slots))
    numbered = [int(s[11:]) for s in existing_slots if len(s) == 13 and s[11:].isdigit()]
    if numbered:
        next_slot = min(99, max(numbered) + 1)
    elif day in existing_slots:
        next_slot = 2
    else:
        next_slot = 1

    return {
        "ok": True,
        "date": day,
        "existing_slots": existing_slots,
        "next_slot": next_slot,
        "published_titles": published_titles,
        "published_urls": published_urls,
    }


@router.get("/published")
async def sync_published_info(date: str | None = Query(default=None)) -> dict[str, Any]:
    day = validate_date(date)[:10] if date else today_str()
    return await asyncio.to_thread(_collect_published_sync_info, day)


@router.post("/articles/{date}")
async def sync_article_over_https(
    date: str,
    auto_push_draft: bool = Query(default=False),
    files: list[UploadFile] = File(...),
) -> dict[str, Any]:
    date_str = validate_date(date)
    if not files or len(files) > MAX_SYNC_FILES:
        raise HTTPException(
            status_code=400,
            detail=f"上传文件数量不合法（允许 1-{MAX_SYNC_FILES} 个，实际 {len(files)} 个）",
        )

    payloads: dict[str, bytes] = {}
    total_bytes = 0
    for upload in files:
        try:
            raw_name = (upload.filename or "").strip()
            clean_name = Path(raw_name).name
            if not raw_name or clean_name != raw_name or not SAFE_FILENAME_RE.match(clean_name):
                raise HTTPException(status_code=400, detail=f"非法上传文件名: {raw_name or '<empty>'}")
            if clean_name not in ALLOWED_SYNC_FILES:
                raise HTTPException(status_code=400, detail=f"不允许同步该文件: {clean_name}")
            if clean_name in payloads:
                raise HTTPException(status_code=400, detail=f"存在重复上传文件: {clean_name}")

            chunks: list[bytes] = []
            file_bytes = 0
            while True:
                chunk = await upload.read(65536)
                if not chunk:
                    break
                file_bytes += len(chunk)
                total_bytes += len(chunk)
                if file_bytes > MAX_SYNC_FILE_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"单文件大小超出限制（最大 {MAX_SYNC_FILE_BYTES // (1024 * 1024)} MB）: {clean_name}",
                    )
                if total_bytes > MAX_SYNC_TOTAL_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"单次同步总大小超出限制（最大 {MAX_SYNC_TOTAL_BYTES // (1024 * 1024)} MB）",
                    )
                chunks.append(chunk)
            payloads[clean_name] = b"".join(chunks)
        finally:
            await upload.close()

    uploaded_names, ingest_result = await asyncio.to_thread(_write_incoming_and_ingest, date_str, payloads)

    wechat_draft: dict[str, Any] | None = None
    if auto_push_draft:
        try:
            wechat_draft = await execute_draft_upload(
                date_str,
                retry_task_id=None,
                simulate_failure=False,
                trigger="sync",
            )
        except HTTPException as exc:
            wechat_draft = {"ok": False, "error": exc.detail}

    return {
        "ok": True,
        "date": date_str,
        "uploaded_files": uploaded_names,
        "verified": True,
        "ingest": ingest_result,
        "wechat_draft": wechat_draft,
    }
