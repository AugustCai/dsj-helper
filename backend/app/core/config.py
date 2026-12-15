"""核心配置（pydantic-settings）。

配置优先级：环境变量 / .env > 默认值。生产环境全部由 .env 注入。
"""
from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # ---- 应用 ----
    APP_NAME: str = "运维支撑平台"
    APP_ENV: str = "dev"  # dev / test / prod
    # 应用版本号：**同时作为登录令牌的会话版本**。令牌签发时写入 `ver` 声明，
    # 鉴权时与当前 `APP_VERSION` 比对；版本更新（升级部署 / 显式改此值）后
    # 旧版本签发的 access/refresh 令牌全部失效 → 强制所有用户重新登录。
    # 生产由 compose 注入 `${VERSION}`（与镜像标签一致）。
    APP_VERSION: str = "1.0.0"
    APP_BASE_URL: str = "http://127.0.0.1:8000"
    APP_TIMEZONE: str = "Asia/Shanghai"
    DEBUG: bool = True
    LOG_LEVEL: str = "INFO"

    # ---- 日志落文件（docs/25 P2）----
    # `LOG_DIR` 由 **compose 按容器分别注入**：api → /app/logs，worker → /app/worker/logs。
    # 两个容器**绝不能共用同一目录/同一文件**：RotatingFileHandler 在 api 侧触发轮转时，
    # worker 手里的句柄仍指向被改名的旧 inode → worker 日志写进旧文件或直接丢失，
    # 表现为"按 trace_id 只能查到一半"。分目录是根上的解法。
    LOG_TO_FILE: bool = False  # 生产在 .env 里置 true（开发保持 false：看控制台即可）
    LOG_DIR: str = "./logs"  # 容器内为 /app/logs 或 /app/worker/logs
    # 轮转**交给宿主机 logrotate**（copytruncate），Python 侧只用 WatchedFileHandler 感知文件被换。
    # 下面两项仅供 logrotate 配置参考与运维核对，代码不据此轮转（避免"双轮转"互相覆盖）。
    LOG_FILE_MAX_MB: int = 50
    LOG_FILE_BACKUP: int = 7
    # 是否把 WARNING+ 写入 sys_log 表（docs/25 P3，界面按 trace_id 查日志的数据源）。
    # 表不存在时 handler 会自动失效并只在 stderr 提示——**不会**影响服务启动。
    LOG_TO_DB: bool = True
    # worker 是否也写 sys_log（默认 **False**，见 docs/25 §4.3.7）。
    # worker 不是请求驱动的、trace_id 恒为 NULL，界面上按 trace_id 查不到；而它每小时跑一批任务，
    # 与 api 的 2 个 worker 进程 **三方并发写同一张表** 只会添锁竞争。worker 的日志本来就在
    # `/app/worker/logs/app.log`，排查直接看文件；确实要汇总进界面时把它打开即可。
    LOG_TO_DB_WORKER: bool = False

    # ---- 系统库（复用已有 MySQL 8.4）----
    DB_HOST: str = "127.0.0.1"
    DB_PORT: int = 3306
    DB_USER: str = "root"
    DB_PASSWORD: str = "dsj_root_pwd"
    DB_NAME: str = "dsj_helper"
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20

    # ---- Redis（可选，留空即降级）----
    REDIS_URL: str = "redis://127.0.0.1:6379/0"
    REDIS_KEY_PREFIX: str = "dsj:"

    # ---- 附件存储：local(默认，数据卷持久化) / minio(可选，已有 MinIO 时) ----
    STORAGE_BACKEND: str = "local"
    STORAGE_LOCAL_DIR: str = "./data/files"
    # ---- 数据库备份产物目录（docs/29）----
    # 生产由 compose 挂载到宿主 ./data/backups，容器重建不丢；下载/删除接口只认这个目录下的平坦文件名
    BACKUP_DIR: str = "./data/backups"
    # 单次备份超时（秒）：4.7MB 的库秒级完成，给大库留足余量
    BACKUP_TIMEOUT_SECONDS: int = 1800
    MINIO_ENDPOINT: str = "127.0.0.1:9000"
    MINIO_ACCESS_KEY: str = "minioadmin"
    MINIO_SECRET_KEY: str = "minioadmin"
    MINIO_BUCKET: str = "dsj-helper"
    MINIO_SECURE: bool = False

    # ---- 安全 ----
    SECRET_KEY: str = "dev-secret-key-change-me-0123456789abcdef"
    MASTER_KEY: str = "dev-master-key-change-me-0123456789abcdef"  # 凭据加密；生产必须替换并备份
    # 登录有效期：前端**不保存 refresh_token**，只有 access_token 不出即为"登录过期"，
    # 因此 access 直接按 7 天签发（原 120 分钟会让用户每天被迫重登，实际又不支持静默续期）。
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 7 * 24 * 60
    # refresh 令牌：不用于浏览器静默续期，仅留给后续"记住我/移动端"场景，口径与 access 对齐
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    LOGIN_MAX_FAIL: int = 5
    LOGIN_LOCK_MINUTES: int = 15
    # 同一用户名登录失败累计达到该次数后，登录必须带图形验证码（docs/09 §登录）
    # 取 3 次：先给用户 2 次纠错机会，第 3 次失败起才上验证码；达到 LOGIN_MAX_FAIL 仍会锁定
    CAPTCHA_TRIGGER_FAILS: int = 3
    CAPTCHA_TTL_SECONDS: int = 180
    # 验证码门禁窗口（秒）：超过该时长未再失败则重新给满尝试次数，避免"一次输错终身要码"
    CAPTCHA_WINDOW_SECONDS: int = 600

    # ---- 采集 ----
    COLLECTOR_DATA_SOURCE_CONCURRENCY: int = 4
    COLLECTOR_GLOBAL_CONCURRENCY: int = 16
    COLLECTOR_DEFAULT_TIMEOUT_SEC: int = 10
    COLLECTOR_MAX_BACKOFF_SEC: int = 1800
    SCHEDULER_TICK_SECONDS: int = 30

    # ---- 数据保留 ----
    RETENTION_SNAPSHOT_DAYS: int = 90
    RETENTION_JOB_DAYS: int = 30
    RETENTION_AUDIT_DAYS: int = 365
    RETENTION_NOTIFY_DAYS: int = 90
    # 运行日志 sys_log（docs/25 P3）：7 天。价值密度随时间快速衰减，而写入频率远高于审计日志。
    RETENTION_LOG_DAYS: int = 7

    # ---- AI（OpenAI 兼容）----
    AI_ENABLED: bool = False
    AI_PROVIDER: str = "openai"  # openai / deepseek / azure / ollama（决定鉴权头与 URL 细节）
    AI_BASE_URL: str = "https://api.openai.com/v1"
    AI_API_KEY: str = ""
    AI_MODEL: str = "gpt-4o-mini"
    AI_TIMEOUT_SEC: int = 60
    AI_MAX_TOKENS: int = 4000  # 最大输出长度，上限 256M（AI 配置页支持 K/M 输入）
    AI_TEMPERATURE: float = 0.3  # 0~2；AI 配置页保存的值优先于此默认

    # ---- 通知 ----
    NOTIFY_WECOM_WEBHOOK: str = ""
    NOTIFY_SMTP_HOST: str = ""
    NOTIFY_SMTP_PORT: int = 25
    NOTIFY_SMTP_USER: str = ""
    NOTIFY_SMTP_PASSWORD: str = ""
    NOTIFY_MAIL_FROM: str = ""

    # ---- 任务协作 ----
    TASK_LOCK_TTL_SECONDS: int = 90
    TASK_AUTOSAVE_INTERVAL_SECONDS: int = 15
    SHARE_DEFAULT_EXPIRE_HOURS: int = 168  # 7 天
    SHARE_DEFAULT_MASK_SENSITIVE: bool = True
    SHARE_DEFAULT_ALLOW_DOWNLOAD: bool = False

    # ---- 上传与异步导入（docs/10 §14、docs/13 §4.1）----
    # 图片/截图：20MB；台账 Excel 导入：500MB（必须异步 + 流式落盘，禁止整体读入内存）
    MAX_IMAGE_BYTES: int = 20 * 1024 * 1024
    MAX_FILE_BYTES: int = 20 * 1024 * 1024
    MAX_IMPORT_BYTES: int = 500 * 1024 * 1024
    IMPORT_CONCURRENCY: int = 1  # 导入任务全局并发（4C 机器必须为 1，否则 OOM）
    IMPORT_BATCH_ROWS: int = 500  # 每处理多少行提交一次

    # ---- 周报生成管道（docs/25 §5.2 / §5.3）----
    # 全局并发：每份周报要调一次 AI，机器只有 4C，顺序跑即可（40 份约 5~10 分钟）
    REPORT_CONCURRENCY: int = 1
    REPORT_POLL_SECONDS: float = 3.0  # worker 轮询间隔
    REPORT_ITEM_TIMEOUT_SECONDS: int = 180  # 单份周报超时（AI 挂死不能堵住管道）

    # ---- 专项文档库（docs/20 §5 / §11.4）----
    # 专项文档是"网盘"场景，比任务附件大：单文件 200MB（Nginx client_max_body_size 已是 510m，无需改）
    MAX_DOC_BYTES: int = 200 * 1024 * 1024
    # 可在线编辑的文本上限；超过只允许预览/下载（整篇读进内存 + 编辑器都会卡死）
    MAX_DOC_EDIT_BYTES: int = 2 * 1024 * 1024
    # 服务端渲染预览（xlsx→HTML）上限；更大的只给下载，避免一次性展开大表吃满内存
    MAX_DOC_PREVIEW_BYTES: int = 20 * 1024 * 1024
    # 单专项存储配额（可被 system_config: project.quota_gb 覆盖）
    PROJECT_QUOTA_BYTES: int = 20 * 1024 * 1024 * 1024
    DOC_VERSION_KEEP: int = 50  # 每文档保留最近版本数
    DOC_TRASH_DAYS: int = 30  # 回收站保留天数
    DOC_LOCK_TTL_SECONDS: int = 90  # 文档编辑锁 TTL（与 TASK_LOCK_TTL_SECONDS 同义）
    HTML_PREVIEW_ENABLED: bool = False  # 是否允许 html 在线预览（默认关，XSS 面太大）
    LO_CONVERT_ENABLED: bool = False  # LibreOffice 转 PDF（老格式/pptx 预览增强，默认关）

    # ---- 权限模型（菜单/页面/操作三层，见 DSJ_PERMISSION_REDESIGN_PLAN.md）----
    # strict：按 页面菜单码 → 读码 → 操作码 三级严格判定（新实例 / 测试默认）；
    # off   ：**升级过渡模式**，require_page / require_action 一律放行（只保留登录校验），
    #         用于"先升级后端/前端、再由管理员在权限配置里逐个角色确认授权"的场景，
    #         确认完成后把 .env 里的 ACCESS_STRICT 改成 strict（或删除该项）即全面生效。
    #         用 `python -m app.cli access-sync --report` 可查看每个角色的待确认项。
    ACCESS_STRICT: bool = True

    # ---- 初始化 ----
    INIT_ADMIN_USERNAME: str = "admin"
    INIT_ADMIN_PASSWORD: str = ""  # 为空则随机生成并打印到日志

    @property
    def database_url(self) -> str:
        """SQLAlchemy 连接串。

        **必须对用户名/密码做 URL 编码**：密码里出现 `@ : / # ? %` 等字符时，
        不编码会被当成分隔符（例如 `p@ss` 会被解析成 host），这是线上最常见的一类配置事故。
        """
        from urllib.parse import quote_plus

        user = quote_plus(self.DB_USER or "")
        password = quote_plus(self.DB_PASSWORD or "")
        return (
            f"mysql+pymysql://{user}:{password}"
            f"@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}?charset=utf8mb4"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()


def reload_settings() -> Settings:
    """重新读取环境变量（测试或运行时改配置时使用）。"""
    global settings
    get_settings.cache_clear()
    settings = get_settings()
    return settings
