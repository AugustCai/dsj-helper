"""外部系统跳转配置（docs/04 app_link）。

**只做跳转、不带任何参数**：url 为管理员填写的固定地址（http/https）。
"""
from __future__ import annotations

from sqlalchemy import BigInteger, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin
from app.modules.user.pk import PkMixin

OPEN_MODES = ("new_tab", "same_tab")
MOUNT_POINTS = ("nav", "resource", "task")


class AppLink(PkMixin, TimestampMixin, Base):
    __tablename__ = "app_link"
    __table_args__ = (
        Index("idx_app_link_sort", "sort"),
    )

    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="系统名称")
    icon: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="图标（Element Plus 图标名或 emoji）")
    url: Mapped[str] = mapped_column(String(1024), nullable=False, comment="固定地址（http/https）")
    open_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="new_tab", server_default="new_tab", comment="new_tab/same_tab")
    description: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="说明")
    visible_roles: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="可见角色，逗号分隔；空=全部")
    mount_points: Mapped[str] = mapped_column(String(64), nullable=False, default="nav", server_default="nav", comment="挂载点：nav,resource,task")
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="排序")
    enabled: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1", comment="1 启用 0 停用")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人")
