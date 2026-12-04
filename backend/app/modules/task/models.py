"""运维任务与协作 ORM（docs/04 §7、docs/07）。

表：
- task              任务主表（Markdown 定式正文）
- task_alert        任务-预警多对多
- task_version      保存版本的全文快照（可回滚/对比）
- task_member       协作者
- task_edit_lock    编辑锁（独占写，90s 心跳续期）
- task_edit_log     细粒度编辑记录（每次自动保存/保存版本都写一条）
- task_comment      评论
- task_activity     活动流（粗粒度）
- task_share        免登录分享（只存 token 的 sha256）
- task_template     Markdown 定式模板（Jinja2 变量）

约定：不使用物理外键；时间列存 UTC naive。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import now_utc
from app.db.base import Base, TimestampMixin
from app.modules.user.pk import PkMixin  # SQLite 兼容自增主键（BigInteger 在 SQLite 不自增）
from app.core.dbtypes import PK_TYPE

# ------------------------------------------------------------------ 枚举常量
TASK_STATUS_DRAFT = "draft"
TASK_STATUS_OPEN = "open"
TASK_STATUS_IN_PROGRESS = "in_progress"
TASK_STATUS_PENDING = "pending"
TASK_STATUS_RESOLVED = "resolved"
TASK_STATUS_CLOSED = "closed"
TASK_STATUSES = [
    TASK_STATUS_DRAFT,
    TASK_STATUS_OPEN,
    TASK_STATUS_IN_PROGRESS,
    TASK_STATUS_PENDING,
    TASK_STATUS_RESOLVED,
    TASK_STATUS_CLOSED,
]

PRIORITIES = ["P1", "P2", "P3"]

TASK_CATEGORIES = ["incident", "inspect", "optimize", "special"]

SAVE_TYPE_AUTOSAVE = "autosave"
SAVE_TYPE_MANUAL = "manual"
SAVE_TYPE_AI_GENERATE = "ai_generate"
SAVE_TYPE_AI_POLISH = "ai_polish"
SAVE_TYPE_RESTORE = "restore"
SAVE_TYPES = [SAVE_TYPE_AUTOSAVE, SAVE_TYPE_MANUAL, SAVE_TYPE_AI_GENERATE, SAVE_TYPE_AI_POLISH, SAVE_TYPE_RESTORE]

MEMBER_ROLE_OWNER = "owner"
MEMBER_ROLE_COLLABORATOR = "collaborator"
MEMBER_ROLE_FOLLOWER = "follower"
MEMBER_ROLE_VIEWER = "viewer"

ACT_CREATE = "create"
ACT_EDIT = "edit"
ACT_SAVE_VERSION = "save_version"
ACT_STATUS = "status"
ACT_MEMBER = "member"
ACT_COMMENT = "comment"
ACT_SHARE = "share"
ACT_AI_GENERATE = "ai_generate"
ACT_RESTORE = "restore"
ACT_LOCK = "lock"


class Task(PkMixin, TimestampMixin, Base):
    __tablename__ = "task"
    __table_args__ = (
        UniqueConstraint("task_no", name="uk_task_no"),
        Index("idx_task_owner_status", "owner_id", "status"),
        Index("idx_task_project", "project_id", "status"),
        Index("idx_task_resource", "resource_id"),
        Index("idx_task_status_updated", "status", "updated_at"),
    )

    task_no: Mapped[str] = mapped_column(String(32), nullable=False, comment="展示单号 TSK-20261203-0001")
    title: Mapped[str] = mapped_column(String(255), nullable=False, comment="标题")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=TASK_STATUS_DRAFT, server_default=TASK_STATUS_DRAFT, comment="draft/open/in_progress/pending/resolved/closed"
    )
    priority: Mapped[str] = mapped_column(String(8), nullable=False, default="P3", server_default="P3", comment="P1/P2/P3")
    category: Mapped[str] = mapped_column(
        String(24), nullable=False, default="incident", server_default="incident", comment="incident/inspect/optimize/special"
    )
    template_code: Mapped[str] = mapped_column(
        String(32), nullable=False, default="inspect_handling", server_default="inspect_handling", comment="任务模板 code"
    )
    resource_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="关联资源")
    project_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="关联专项")
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="manual", server_default="manual", comment="manual/alert/ai")
    content_md: Mapped[str] = mapped_column(Text, nullable=False, default="", comment="主文档（定式 Markdown）")
    content_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="已保存版本号（自动保存不增）")
    ai_generated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="是否 AI 生成")
    ai_model: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="生成/润色所用模型")
    owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="主责人")
    due_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="截止时间(UTC)")
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="解决时间(UTC)")
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="关闭时间(UTC)")
    risk_level: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="风险等级")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Task {self.id} {self.task_no} {self.status}>"


class TaskAlert(Base):
    __tablename__ = "task_alert"
    __table_args__ = (Index("idx_task_alert_alert", "alert_id"),)

    task_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="任务 id")
    alert_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="预警 id")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="关联时间(UTC)")


class TaskVersion(PkMixin, Base):
    __tablename__ = "task_version"
    __table_args__ = (
        UniqueConstraint("task_id", "version", name="uk_task_version"),
        Index("idx_task_version_task", "task_id", "version"),
    )

    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="任务 id")
    version: Mapped[int] = mapped_column(Integer, nullable=False, comment="版本号（从 1 递增）")
    content_md: Mapped[str] = mapped_column(Text, nullable=False, comment="全文快照")
    editor_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="编辑人")
    summary: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="保存说明")
    diff_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="与上一版本 diff 摘要 {added,removed,summary}")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)")


class TaskMember(Base):
    __tablename__ = "task_member"
    __table_args__ = (Index("idx_task_member_user", "user_id"),)

    task_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="任务 id")
    user_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="用户 id")
    role: Mapped[str] = mapped_column(
        String(16), nullable=False, default=MEMBER_ROLE_COLLABORATOR, server_default=MEMBER_ROLE_COLLABORATOR, comment="owner/collaborator/follower/viewer"
    )
    joined_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="加入时间(UTC)")


class TaskEditLock(Base):
    __tablename__ = "task_edit_lock"

    task_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="任务 id（一任务一把锁）")
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="持锁人")
    lock_token: Mapped[str] = mapped_column(String(64), nullable=False, comment="锁令牌")
    acquired_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, comment="获取时间(UTC)")
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, comment="最近心跳(UTC)")
    expire_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, comment="过期时间(UTC)")


class TaskEditLog(PkMixin, Base):
    __tablename__ = "task_edit_log"
    __table_args__ = (Index("idx_task_edit_log_task_time", "task_id", "created_at"),)

    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="任务 id")
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="操作人")
    save_type: Mapped[str] = mapped_column(String(16), nullable=False, comment="autosave/manual/ai_generate/ai_polish/restore")
    new_version: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="若为保存版本，对应 task_version.version")
    old_sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="", comment="变更前内容 sha256")
    new_sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="", comment="变更后内容 sha256")
    old_len: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="变更前长度")
    new_len: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="变更后长度")
    added_lines: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="新增行数")
    removed_lines: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="删除行数")
    summary: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="变更摘要")
    diff_text: Mapped[str | None] = mapped_column(Text, nullable=True, comment="unified diff（自动保存存此）")
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="请求 IP")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)")


class TaskComment(PkMixin, Base):
    __tablename__ = "task_comment"
    __table_args__ = (Index("idx_task_comment_task", "task_id", "created_at"),)

    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="任务 id")
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="评论人")
    content: Mapped[str] = mapped_column(Text, nullable=False, comment="纯文本/受限 Markdown")
    parent_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="父评论")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)")


class TaskActivity(PkMixin, Base):
    __tablename__ = "task_activity"
    __table_args__ = (Index("idx_task_activity_task", "task_id", "created_at"),)

    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="任务 id")
    user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="操作人（系统为空）")
    action: Mapped[str] = mapped_column(String(32), nullable=False, comment="create/edit/save_version/status/member/comment/share/ai_generate")
    detail: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="附加信息")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)")


class TaskShare(PkMixin, Base):
    __tablename__ = "task_share"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uk_task_share_token"),
        Index("idx_task_share_task", "task_id"),
    )

    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="任务 id")
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, comment="sha256(token)，明文不落库")
    token_prefix: Mapped[str] = mapped_column(String(8), nullable=False, comment="token 前缀（展示用）")
    passcode_hash: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="访问口令 bcrypt 哈希")
    include_comments: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="是否包含评论")
    mask_sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="脱敏")
    watermark: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="水印")
    allow_download: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="允许下载")
    expire_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="过期时间(UTC)，空=永久")
    max_views: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="最大访问次数")
    view_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="访问次数")
    visit_log: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="是否记录访问 IP/UA")
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="撤销时间(UTC)")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)")


class TaskTemplate(PkMixin, TimestampMixin, Base):
    __tablename__ = "task_template"
    __table_args__ = (UniqueConstraint("code", name="uk_task_template_code"),)

    code: Mapped[str] = mapped_column(String(32), nullable=False, comment="模板编码 inspect_handling/data_repair/special_check")
    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="模板名称")
    content_md: Mapped[str] = mapped_column(Text, nullable=False, comment="Jinja2 变量模板")
    variables_json: Mapped[list | None] = mapped_column(JSON, nullable=True, comment="变量说明 [{name,label,type,required}]")
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="内置模板")
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="排序")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="启用")
