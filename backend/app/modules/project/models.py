"""专项 ORM（docs/04 §4、docs/20 §3）。

`app/core/permissions.py` 的 `resource_scope_clause` 会 import `ProjectMember` / `ProjectResource`，
**类名不可改**（专项内资源对成员可见）。

docs/20 §3.1（专项本体改造，迁移 `0012_project_center`）新增：
- `Project.duration_type` —— `ongoing` 长期 / `fixed` 有期限（有期限必须填 `end_at`，`ongoing` 必须为空）；
- `Project.status` 取值扩展出 **`expired`**（**派生态**：`fixed` 且 `end_at < 今天`。DB 值只做 worker
  兜底，列表/详情序列化时按当前日期**惰性派生**，避免 worker 停摆时显示错状态）；
- 归档留痕 `archived_at / archived_by / archive_note`（**专项只能归档，不能删除**，docs/20 §8.1）；
- `leader_policy`（组长策略 `supervise` 只读监督 / `assist` 可传文档）与 `member_invite`（成员能否拉人）。

`ProjectMember` 新增成员状态机（docs/20 §3.10 / §4.4）：
- `status` = `active` 生效 / `pending` 被普通成员邀请待负责人确认 / `left` 已移出（**不删行**，留痕）；
- `role` 取值扩展为 `owner / manager / member / viewer`。

⚠️ **踩坑点**：`status` 与 `role` 都是 `server_default`，老库升级后由迁移回填，老代码写入不传这两列
也不会变成 NULL（NULL 会让 `ProjectMember.status == "active"` 的可见性过滤把成员全部漏掉）。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Date, DateTime, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin
from app.modules.user.pk import PkMixin
from app.core.dbtypes import PK_TYPE

# ---------------------------------------------------------------- 专项状态
PROJECT_STATUS_ACTIVE = "active"
PROJECT_STATUS_EXPIRED = "expired"      # 派生态：fixed 且已过 end_at（非人工设置）
PROJECT_STATUS_ARCHIVED = "archived"
# 用户**可显式指定**的状态（expired 由日期派生，见 `derive_status()`）
PROJECT_STATUS = (PROJECT_STATUS_ACTIVE, PROJECT_STATUS_ARCHIVED)
PROJECT_STATUSES = (PROJECT_STATUS_ACTIVE, PROJECT_STATUS_EXPIRED, PROJECT_STATUS_ARCHIVED)

# ---------------------------------------------------------------- 期限类型（docs/20 §3.1）
DURATION_ONGOING = "ongoing"    # 长期：无结束日期
DURATION_FIXED = "fixed"        # 有期限：end_at 必填，到期后只读（可续期）
DURATION_TYPES = (DURATION_ONGOING, DURATION_FIXED)

# ---------------------------------------------------------------- 组长策略（docs/20 §4.3）
LEADER_SUPERVISE = "supervise"  # 只读监督（默认，Q2）：能看能下载、能归档，不能传/改文档
LEADER_ASSIST = "assist"        # 可传文档：额外允许上传/编辑文档
LEADER_POLICIES = (LEADER_SUPERVISE, LEADER_ASSIST)

# ---------------------------------------------------------------- 成员角色（docs/20 §3.10）
MEMBER_ROLE_OWNER = "owner"      # 负责人（唯一，= Project.owner_id）
MEMBER_ROLE_MANAGER = "manager"  # 专项管理员
MEMBER_ROLE_MEMBER = "member"    # 普通成员
MEMBER_ROLE_VIEWER = "viewer"    # 只读成员（可下载，不可上传/编辑）
MEMBER_ROLES = (MEMBER_ROLE_OWNER, MEMBER_ROLE_MANAGER, MEMBER_ROLE_MEMBER, MEMBER_ROLE_VIEWER)

# ---------------------------------------------------------------- 成员状态
MEMBER_STATUS_ACTIVE = "active"
MEMBER_STATUS_PENDING = "pending"  # 普通成员邀请、待负责人确认（不进文档库/任务）
MEMBER_STATUS_LEFT = "left"        # 已移出/主动退出（不删行，保留 uploaded_by 等历史引用）
MEMBER_STATUSES = (MEMBER_STATUS_ACTIVE, MEMBER_STATUS_PENDING, MEMBER_STATUS_LEFT)

# 上限（docs/20 §4.4 / Q3）
MAX_ACTIVE_MEMBERS = 100
MAX_PENDING_MEMBERS = 20


class Project(PkMixin, TimestampMixin, Base):
    __tablename__ = "project"
    __table_args__ = (
        UniqueConstraint("code", name="uk_project_code"),
        Index("idx_project_owner", "owner_id"),
        Index("idx_project_status", "status"),
    )

    code: Mapped[str] = mapped_column(String(32), nullable=False, comment="专项编码 special-2026-xxx")
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="专项名称")
    description: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="说明")
    owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="专项负责人")
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=PROJECT_STATUS_ACTIVE,
        server_default=PROJECT_STATUS_ACTIVE,
        comment="active/expired/archived（expired 为派生态，见 derive_status）",
    )
    templates_json: Mapped[Any | None] = mapped_column(JSON, nullable=True, comment="默认看板/规则模板/任务模板")
    start_at: Mapped[date | None] = mapped_column(Date, nullable=True, comment="开始日期")
    end_at: Mapped[date | None] = mapped_column(Date, nullable=True, comment="结束日期（duration_type=fixed 必填）")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人")

    # ------------------------------------------------ docs/20 §3.1 专项中心改造
    duration_type: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=DURATION_ONGOING,
        server_default=DURATION_ONGOING,
        comment="ongoing 长期 / fixed 有期限",
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="归档时间(UTC)")
    archived_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="归档人")
    archive_note: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="归档原因（组长归档必填）")
    leader_policy: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=LEADER_SUPERVISE,
        server_default=LEADER_SUPERVISE,
        comment="组长策略 supervise 只读监督 / assist 可传文档",
    )
    member_invite: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1", comment="成员是否可拉人：1 可 0 不可"
    )

    def derive_status(self, today: date | None = None) -> str:
        """返回**按当前日期派生**的实际状态（不写库，纯展示/校验用）。

        `expired` 不是人工可选状态，而是 `fixed` 且 `end_at < 今天` 的派生结论。
        worker 每天会把它写进 DB，但 worker 停摆/跨零点时 DB 值会滞后，
        因此**所有对外口径（列表/详情/写操作闸门）都走这里**，DB 值只是兜底。
        """
        from app.core.timeutil import today_local

        today = today or today_local()
        if self.status == PROJECT_STATUS_ARCHIVED:
            return PROJECT_STATUS_ARCHIVED
        # 派生态优先于 active：只读口径不能因为 DB 还没被 worker 改就放行写操作
        if self.duration_type == DURATION_FIXED and self.end_at is not None and self.end_at < today:
            return PROJECT_STATUS_EXPIRED
        return PROJECT_STATUS_ACTIVE


class ProjectMember(Base):
    __tablename__ = "project_member"
    __table_args__ = (
        Index("idx_pm_user", "user_id"),
        Index("idx_pm_status", "project_id", "status"),
    )

    project_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="专项 id")
    user_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="用户 id")
    role: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=MEMBER_ROLE_MEMBER,
        server_default=MEMBER_ROLE_MEMBER,
        comment="owner/manager/member/viewer",
    )
    joined_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="加入时间(UTC)")

    # ------------------------------------------------ docs/20 §3.10 成员状态机
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=MEMBER_STATUS_ACTIVE,
        server_default=MEMBER_STATUS_ACTIVE,
        comment="active/pending/left",
    )
    invited_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="邀请人（pending 时用）")
    left_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="退出/移出时间(UTC)，不删行")
    note: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="负责人备注")


class ProjectResource(Base):
    __tablename__ = "project_resource"
    __table_args__ = (Index("idx_pr_resource", "resource_id"),)

    project_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="专项 id")
    resource_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="资源 id")


# ---------------------------------------------------------------------- 同伴模块（文档库 / 分期与里程碑）
# docs/20 的 `project_document*` / `project_folder*` / `project_phase` 等表由同伴模块（document_models /
# phase_models）定义；这里**只做注册**，让 `Base.metadata` 能发现它们（Alembic autogenerate / 单测建表）。
# ⚠️ 必须用 try/except 兜住 ImportError：并行开发时同伴文件可能还没落地，
#    直接 import 会让**整个 project 模块**（含专项 CRUD）挂掉。
try:  # pragma: no cover - 模块未就绪时走 except
    from app.modules.project import document_models, phase_models  # noqa: F401  # 仅为注册到 metadata
except ImportError:  # pragma: no cover
    pass