"""Pydantic request schemas for AI Media Debian backend."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=128)
    password: str = Field(..., min_length=1, max_length=256)
    remember: bool = True


class NewsUpdate(BaseModel):
    status: str = Field(..., pattern="^(candidate|selected|ignored)$")


class NewsBatchRequest(BaseModel):
    ids: list[str] = Field(default_factory=list)
    action: Literal["ignore", "candidate", "delete"]
    all: bool = False
    status: str | None = None
    category: str | None = None
    date: str | None = None
    q: str | None = None


class ArticleUpdateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    subtitle: str = Field(default="", max_length=300)
    category: str = Field(default="AI新闻", max_length=64)
    author: str = Field(default="资讯后台管理系统", max_length=64)
    article_md: str = Field(..., min_length=20)

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("文章标题不能为空")
        if len(clean) > 120:
            raise ValueError("文章标题不能超过 120 个字符")
        return clean

    @field_validator("article_md")
    @classmethod
    def _validate_article_md(cls, value: str) -> str:
        if len(re.sub(r"\s+", "", value or "")) < 20:
            raise ValueError("正文内容至少需要 20 个非空白字符")
        return value


class DraftUploadRequest(BaseModel):
    simulate_failure: bool = False


class PublishRecordUpdate(BaseModel):
    status: str = Field(..., pattern="^(draft_ready|manual_published)$")
    published_url: str = ""
    notes: str = ""


class ArticleBatchDeleteRequest(BaseModel):
    dates: list[str] = Field(default_factory=list)
    all: bool = False


class PublishRecordBatchDeleteRequest(BaseModel):
    ids: list[int] = Field(default_factory=list)
    all: bool = False


class SettingsUpdate(BaseModel):
    wechat_appid: str | None = None
    wechat_appsecret: str | None = None
    wechat_mock_mode: bool | None = None
    auto_backup_enabled: bool | None = None
    backup_retain_count: int | None = Field(default=None, ge=3, le=365)
    data_retain_days: int | None = Field(default=None, ge=1, le=365)
    draft_retry_enabled: bool | None = None
    draft_retry_max_attempts: int | None = Field(default=None, ge=1, le=20)
    site_name: str | None = None
