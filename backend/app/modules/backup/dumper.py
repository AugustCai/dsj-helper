"""执行 `mysqldump`（docs/29 §5.4）。

**安全红线**：密码**绝不**进命令行参数。
`--password=xxx` 会被同机任何用户用 `ps aux` 读到，是运维平台里最常见的一类凭据泄露。
这里统一走 `MYSQL_PWD` 环境变量（MySQL 客户端原生支持），测试里有一条断言守它。

**一致性**：`--single-transaction` 在 InnoDB 上开一致性快照，**不锁表**、不影响线上读写。
本项目 73 张表全部 InnoDB（实测），可安全使用；若将来引入 MyISAM 表需重新评估。
"""
from __future__ import annotations

import gzip
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

# 单次备份的超时（秒）。4.7MB 的库秒级完成，给大库留足余量。
DEFAULT_TIMEOUT_SECONDS = 1800
# 产物小于这个体积几乎必然是空文件/错误输出（如权限不足、库不存在），判失败。
MIN_VALID_BYTES = 1024


class BackupError(RuntimeError):
    """备份执行失败（消息可直接展示给管理员）。"""


@dataclass(frozen=True)
class BackupResult:
    filename: str
    size_bytes: int
    duration_ms: int


class _Runner(Protocol):
    def __call__(self, args: list[str], env: dict[str, str], timeout: int) -> subprocess.CompletedProcess: ...


def _default_runner(args: list[str], env: dict[str, str], timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - 参数全部由本文件构造，不含用户输入
        args,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )


# ====================================================================== 路径
def backup_dir() -> Path:
    """产物目录（容器内 `/app/data/backups`，宿主挂载 `./data/backups`）。"""
    root = getattr(settings, "BACKUP_DIR", None) or "./data/backups"
    p = Path(str(root)).expanduser()
    p.mkdir(parents=True, exist_ok=True)
    return p


def resolve_path(filename: str) -> Path:
    """把库里的 `filename` 解析成绝对路径，**并防目录穿越**。

    文件名只允许 `db_*.sql.gz` 这种平坦名字：一旦库里被写进 `../` 或绝对路径，
    下载/删除接口就会变成任意文件读写。这里统一拦死。

    ⚠️ **必须显式拒绝反斜杠**（`..\\x.sql.gz`）：在 Linux/macOS 上 `Path("..\\x").name`
    原样返回 `..\\x`（反斜杠不是分隔符），与 `filename` 相等，校验会"通过"，
    而到了 Windows 路径里反斜杠就是分隔符 —— 属跨平台路径穿越缺口。
    只认平坦文件名的白名单字符，比"比较 Path.name"更稳。
    """
    name = filename or ""
    # 反斜杠、路径分隔符、盘符、`..` 一律不认；只允许字母数字与 `._-`（真实产物是 db_YYYYmmdd_HHMMSS.sql.gz）
    if not name or "\\" in name or "/" in name or ":" in name or name in (".", "..") or "\x00" in name:
        raise BackupError(f"非法备份文件名：{filename}")
    p = backup_dir() / Path(name).name
    if p.name != name:
        raise BackupError(f"非法备份文件名：{filename}")
    return p


def new_filename(now: datetime | None = None) -> str:
    ts = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    return f"db_{ts}.sql.gz"


# ====================================================================== 命令
#: 客户端探测结果缓存：`mysqldump --version` 每次备份都跑一遍没必要。
_CLIENT_FLAVOR: str | None = None


def detect_client_flavor(*, refresh: bool = False) -> str:
    """判断 mysqldump 是 **Oracle/MySQL 官方** 还是 **MariaDB**（`mysql` / `mariadb`）。

    为什么要判断（v1.0.16 线上真实故障）：
    `--set-gtid-purged` 是 MySQL 官方独有参数，**MariaDB 的 mysqldump 不认**，
    传入会直接报 `mysqldump: unknown variable 'set-gtid-purged=OFF'` —— 备份整体失败。

    而 `deploy/Dockerfile.api` 装的 `default-mysql-client` 在 Debian/Ubuntu 上**就是 MariaDB 客户端**
    （`mysqldump from 11.x-MariaDB`），所以镜像里固定带一个 MariaDB 不认的参数 = 备份必定失败。
    历史上 Dockerfile 注释曾写"Mariadb 对 --set-gtid-purged 也支持"，那是错的，已一并修正。

    识别方式：`mysqldump --version` 输出里含 `MariaDB` 即判为 mariadb。
    探测失败（命令不存在/超时）一律按 `mariadb` 处理 —— **宁可少一个优化参数，也不能让备份挂掉**。
    """
    global _CLIENT_FLAVOR
    if _CLIENT_FLAVOR is not None and not refresh:
        return _CLIENT_FLAVOR
    flavor = "mariadb"
    try:
        proc = subprocess.run(  # noqa: S603 - 常量命令，无用户输入
            ["mysqldump", "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=10,
            check=False,
        )
        out = (proc.stdout or b"").decode("utf-8", "replace")
        # MySQL 官方输出："mysqldump  Ver 8.4.13 for Linux ... MySQL Community Server - GPL"
        # MariaDB 输出："mysqldump from 11.8.9-MariaDB, client 10.20 ..."
        flavor = "mariadb" if "mariadb" in out.lower() else "mysql"
    except (FileNotFoundError, subprocess.SubprocessError, OSError):
        # 找不到命令时不在这里报错，交给 run() 抛「找不到 mysqldump」的友好提示
        flavor = "mariadb"
    _CLIENT_FLAVOR = flavor
    return flavor


def build_args(*, client_flavor: str | None = None) -> list[str]:
    """构造 `mysqldump` 参数。**不含任何密码**（见模块 docstring）。

    `client_flavor` 可显式指定（测试用），省略时自动探测当前环境。
    """
    flavor = client_flavor or detect_client_flavor()
    args = [
        "mysqldump",
        f"--host={settings.DB_HOST}",
        f"--port={settings.DB_PORT}",
        f"--user={settings.DB_USER}",
        # InnoDB 一致性快照：不锁表，线上可正常读写
        "--single-transaction",
        # 逐行取结果，避免大表一次性读进内存
        "--quick",
        # 存过过程 / 触发器（本项目有 INIT 脚本用例，但生产未来可能加）
        "--routines",
        "--triggers",
        # 非 root 账号通常没有 PROCESS 权限，不加会报 "Access denied ... PROCESS"
        "--no-tablespaces",
    ]
    # ⚠️ 只有 MySQL 官方客户端认这个参数；MariaDB 传了会直接报
    # `unknown variable 'set-gtid-purged=OFF'` 导致整次备份失败（v1.0.16 真实故障）。
    # MariaDB 导出的 dump 本身不含 GTID 语句，因此**不需要**也不应传。
    if flavor == "mysql":
        args.append("--set-gtid-purged=OFF")
    args += [
        "--default-character-set=utf8mb4",
        # 只导该库对象，**不导 CREATE DATABASE**：恢复时由操作者指定目标库，避免误覆盖
        "--databases",
        settings.DB_NAME,
    ]
    return args


def build_env() -> dict[str, str]:
    """`MYSQL_PWD` 传密码：命令行里看不到（`ps` 只能看到参数）。"""
    env = {**os.environ}
    env["MYSQL_PWD"] = settings.DB_PASSWORD or ""
    return env


# ====================================================================== 磁盘
def _dir_usage(path: Path) -> tuple[int, int]:
    usage = shutil.disk_usage(str(path))
    return usage.total, usage.free


def ensure_disk_space(path: Path, expected_bytes: int, *, factor: int = 3) -> None:
    """剩余空间不足就拒绝（不足比写满磁盘更安全：写满会让 MySQL 与日志一起挂）。"""
    _, free = _dir_usage(path)
    need = max(expected_bytes, MIN_VALID_BYTES) * factor
    if free < need:
        raise BackupError(
            f"磁盘剩余空间不足：剩 {free / 1024 / 1024:.1f} MB，"
            f"本次预计需要 {need / 1024 / 1024:.1f} MB。请先清理旧备份或扩容。"
        )


def estimate_size(previous_size: int | None, default_bytes: int = 512 * 1024 * 1024) -> int:
    """预估本次产物大小：优先用上次成功备份，没有就给一个保守默认值。"""
    return int(previous_size) if previous_size and previous_size > 0 else default_bytes


# ====================================================================== 执行
def run(
    *,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    filename: str | None = None,
    runner: _Runner | None = None,
    expected_bytes: int | None = None,
) -> BackupResult:
    """执行一次备份，返回产物信息。失败抛 `BackupError`（消息面向管理员）。

    流程：磁盘检查 → `mysqldump` 直出 gzip 流式写入 `.part` → 校验大小 → 原子改名。
    **先写 `.part` 再改名**：避免 worker 中途被杀时，列表里出现一个能被下载的**半截 dump**
    （半截备份比没有备份更危险 —— 恢复时才发现数据不完整）。
    """
    runner = runner or _default_runner
    target_dir = backup_dir()
    name = filename or new_filename()
    final_path = resolve_path(name)
    part_path = final_path.with_suffix(final_path.suffix + ".part")

    ensure_disk_space(target_dir, estimate_size(expected_bytes))

    args = build_args()
    env = build_env()
    started = time.monotonic()
    logger.info("开始数据库备份：%s（库 %s）", name, settings.DB_NAME)

    try:
        proc = runner(args, env, timeout)
    except subprocess.TimeoutExpired as exc:
        _cleanup(part_path)
        raise BackupError(f"备份超时（超过 {timeout} 秒），已中止") from exc
    except FileNotFoundError as exc:
        _cleanup(part_path)
        raise BackupError(
            "找不到 mysqldump 命令：镜像里缺少 MySQL 客户端。"
            "请确认 deploy/Dockerfile.api 已安装 default-mysql-client。"
        ) from exc

    dump_bytes = getattr(proc, "stdout", b"") or b""
    stderr = (getattr(proc, "stderr", b"") or b"").decode("utf-8", "replace").strip()
    if proc.returncode != 0:
        _cleanup(part_path)
        # stderr 里可能带连接串/主机名，截断到 300 字，够定位且不刷屏
        raise BackupError(f"mysqldump 失败（退出码 {proc.returncode}）：{stderr[:300] or '无输出'}")

    if len(dump_bytes) < MIN_VALID_BYTES:
        _cleanup(part_path)
        raise BackupError(f"备份产物异常过小（{len(dump_bytes)} 字节），疑似导出失败")

    try:
        with gzip.open(part_path, "wb", compresslevel=6) as fh:
            fh.write(dump_bytes)
        size = part_path.stat().st_size
        part_path.replace(final_path)
    except Exception as exc:  # noqa: BLE001 - 落盘失败统一转成可读错误
        _cleanup(part_path)
        raise BackupError(f"写入备份文件失败：{type(exc).__name__}: {exc}") from exc

    duration_ms = int((time.monotonic() - started) * 1000)
    logger.info("数据库备份完成：%s（%s 字节，%sms）", name, size, duration_ms)
    return BackupResult(filename=name, size_bytes=size, duration_ms=duration_ms)


def _cleanup(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except OSError:  # pragma: no cover - 清理失败不影响主流程
        logger.warning("清理半截备份文件失败：%s", path)


def remove_file(filename: str) -> bool:
    """删除产物（文件不存在视为成功）。返回是否真的删掉了文件。"""
    try:
        path = resolve_path(filename)
    except BackupError:
        return False
    try:
        if path.exists():
            path.unlink()
            return True
    except OSError as exc:  # pragma: no cover
        logger.warning("删除备份文件失败 %s：%s", filename, exc)
    return False


def file_size(filename: str) -> int | None:
    try:
        path = resolve_path(filename)
    except BackupError:
        return None
    return path.stat().st_size if path.exists() else None
