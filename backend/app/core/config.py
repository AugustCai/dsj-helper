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
    APP_BASE_URL: str = "http://127.0.0.1:8000"
    APP_TIMEZONE: str = "Asia/Shanghai"
    DEBUG: bool = True
    LOG_LEVEL: str = "INFO"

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
    MINIO_ENDPOINT: str = "127.0.0.1:9000"
    MINIO_ACCESS_KEY: str = "minioadmin"
    MINIO_SECRET_KEY: str = "minioadmin"
    MINIO_BUCKET: str = "dsj-helper"
    MINIO_SECURE: bool = False

    # ---- 安全 ----
    SECRET_KEY: str = "dev-secret-key-change-me-0123456789abcdef"
    MASTER_KEY: str = "dev-master-key-change-me-0123456789abcdef"  # 凭据加密；生产必须替换并备份
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 120
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    LOGIN_MAX_FAIL: int = 5
    LOGIN_LOCK_MINUTES: int = 15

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

    # ---- AI（OpenAI 兼容）----
    AI_ENABLED: bool = False
    AI_BASE_URL: str = "https://api.openai.com/v1"
    AI_API_KEY: str = ""
    AI_MODEL: str = "gpt-4o-mini"
    AI_TIMEOUT_SEC: int = 60
    AI_MAX_TOKENS: int = 4000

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
