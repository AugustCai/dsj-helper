"""外部系统跳转请求/响应模型。"""
from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from app.core.errors import validation_error
from app.modules.applink.models import MOUNT_POINTS, OPEN_MODES


def _check_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        raise validation_error("地址不能为空")
    if len(url) > 1024:
        raise validation_error("地址过长")
    lower = url.lower()
    if not (lower.startswith("http://") or lower.startswith("https://")):
        raise validation_error("地址必须以 http:// 或 https:// 开头（只支持跳转，不支持 javascript: 等协议）")
    if any(ch in url for ch in ("\n", "\r", " ", "\t")):
        raise validation_error("地址中不能包含空白字符")
    return url


class AppLinkIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    icon: str | None = Field(default=None, max_length=64)
    url: str = Field(min_length=1, max_length=1024)
    open_mode: str = Field(default="new_tab")
    description: str | None = Field(default=None, max_length=255)
    visible_roles: list[str] | None = None
    mount_points: list[str] = Field(default_factory=lambda: ["nav"])
    sort: int = 0
    enabled: bool = True

    @field_validator("url")
    @classmethod
    def _v_url(cls, v: str) -> str:
        return _check_url(v)

    @field_validator("open_mode")
    @classmethod
    def _v_mode(cls, v: str) -> str:
        if v not in OPEN_MODES:
            raise validation_error("open_mode 只能是 new_tab / same_tab")
        return v

    @field_validator("mount_points")
    @classmethod
    def _v_mounts(cls, v: list[str]) -> list[str]:
        items = [m for m in (v or ["nav"]) if m]
        for m in items:
            if m not in MOUNT_POINTS:
                raise validation_error(f"mount_points 只能是 {', '.join(MOUNT_POINTS)}")
        return list(dict.fromkeys(items)) or ["nav"]


class AppLinkUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    icon: str | None = Field(default=None, max_length=64)
    url: str | None = Field(default=None, max_length=1024)
    open_mode: str | None = None
    description: str | None = Field(default=None, max_length=255)
    visible_roles: list[str] | None = None
    mount_points: list[str] | None = None
    sort: int | None = None
    enabled: bool | None = None

    @field_validator("url")
    @classmethod
    def _v_url(cls, v: str | None) -> str | None:
        return _check_url(v) if v is not None else None

    @field_validator("open_mode")
    @classmethod
    def _v_mode(cls, v: str | None) -> str | None:
        if v is not None and v not in OPEN_MODES:
            raise validation_error("open_mode 只能是 new_tab / same_tab")
        return v


class AppLinkOut(BaseModel):
    id: int
    name: str
    icon: str | None = None
    url: str
    open_mode: str = "new_tab"
    description: str | None = None
    visible_roles: list[str] = Field(default_factory=list)
    mount_points: list[str] = Field(default_factory=list)
    sort: int = 0
    enabled: bool = True
