"""附件存储抽象：本地文件系统（LocalFileStore，开发/测试/小规模生产均可用）或 MinIO（S3FileStore）。

生产部署默认 `STORAGE_BACKEND=local`（数据卷持久化，零额外组件、内网离线友好）；
如已有 MinIO 改 `STORAGE_BACKEND=minio` 即可，接口完全一致。

对外统一接口：
    put(data: bytes, filename: str, mime: str) -> StoredFile(key, size, sha256)  # 小文件（≤20MB）
    put_stream(fp, filename, mime) -> StoredFile         # 大文件：1MB 分块，**不整体读内存**
    get(key: str) -> tuple[bytes, str]           # (content, mime)
    open_stream(key) -> BinaryIO                 # 逐块读取（避免整读内存）
    exists(key) -> bool
    delete(key) -> None
    presigned_url(key, expires) -> str | None    # MinIO 可用；local 返回 None

**大文件必须流式**（AGENTS.md §5 规则 15）：图片/截图 ≤ `MAX_IMAGE_BYTES`(20MB)、普通附件
≤ `MAX_FILE_BYTES`(20MB)、台账导入 ≤ `MAX_IMPORT_BYTES`(500MB)。导入走异步任务（docs/10 §14），
上传阶段用 `put_stream` 边收边落盘，解析阶段用 `open_stream` 边读边解析。
"""
from __future__ import annotations

import hashlib
import io
import mimetypes
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Protocol

from app.core.config import settings
from app.core.errors import AppError

ALLOWED_IMAGE_MIME = {"image/png", "image/jpeg", "image/gif", "image/webp", "image/svg+xml"}
# 流式复制的分块大小（1MB）：500MB 文件也只占 1MB 缓冲
STREAM_CHUNK_BYTES = 1024 * 1024

# 上传用途 → 上限（**唯一事实来源是 config.py 的 settings**，docs/10 §14、docs/13 §4.1）
KIND_IMAGE = "image"
KIND_FILE = "file"
KIND_IMPORT = "import"
UPLOAD_KINDS = (KIND_IMAGE, KIND_FILE, KIND_IMPORT)


@dataclass
class StoredFile:
    key: str
    size: int
    sha256: str
    mime: str
    filename: str


class FileStore(Protocol):
    backend: str

    def put(self, data: bytes, filename: str, mime: str | None = None) -> StoredFile: ...
    def put_stream(self, fp: BinaryIO, filename: str, mime: str | None = None, *, size: int | None = None) -> StoredFile: ...
    def get(self, key: str) -> tuple[bytes, str]: ...
    def open_stream(self, key: str) -> BinaryIO: ...
    def exists(self, key: str) -> bool: ...
    def delete(self, key: str) -> None: ...
    def presigned_url(self, key: str, expires_sec: int = 600) -> str | None: ...


def upload_limit(kind: str = KIND_FILE) -> int:
    """按用途取上传上限（字节）。"""
    if kind == KIND_IMAGE:
        return int(settings.MAX_IMAGE_BYTES)
    if kind == KIND_IMPORT:
        return int(settings.MAX_IMPORT_BYTES)
    return int(settings.MAX_FILE_BYTES)


def _human_mb(n: int) -> str:
    return f"{n // (1024 * 1024)}MB" if n % (1024 * 1024) == 0 else f"{n / 1024 / 1024:.1f}MB"


def _object_key(filename: str) -> str:
    ext = Path(filename or "").suffix.lower()[:10]
    return f"{uuid.uuid4().hex}{ext}"


def validate_upload(filename: str, mime: str | None, size: int, is_image: bool = False, *, kind: str = KIND_FILE) -> str:
    """校验上传：类型 + 大小，返回归一化 mime。

    - `is_image=True` 等价于 `kind='image'`（保留旧位置参数，旧调用不用改）；
    - `kind='file'` 普通附件（`MAX_FILE_BYTES`）；
    - `kind='import'` 台账导入（`MAX_IMPORT_BYTES`，超限 413 `FILE_TOO_LARGE`）。
    """
    kind = KIND_IMAGE if is_image else (kind or KIND_FILE)
    if kind not in UPLOAD_KINDS:
        raise AppError("INVALID_KIND", f"未知的上传类型：{kind}", 422)
    mime = (mime or mimetypes.guess_type(filename or "")[0] or "application/octet-stream").lower()
    limit = upload_limit(kind)
    if kind == KIND_IMAGE and mime not in ALLOWED_IMAGE_MIME:
        raise AppError("INVALID_FILE_TYPE", f"不支持的图片类型：{mime}", 422)
    if size > limit:
        label = {KIND_IMAGE: "图片", KIND_FILE: "附件", KIND_IMPORT: "导入文件"}[kind]
        raise AppError(
            "FILE_TOO_LARGE",
            f"{label}不能超过 {_human_mb(limit)}",
            413,
            {"limit_bytes": limit, "size": size, "kind": kind},
        )
    if size <= 0:
        raise AppError("EMPTY_FILE", "文件为空", 422)
    return mime


def validate_upload_ext(filename: str, *, kind: str) -> str:
    """台账导入只允许 `.xlsx/.xlsm/.csv`（docs/10 §14）。"""
    ext = Path(filename or "").suffix.lower()
    if kind == KIND_IMPORT and ext not in IMPORT_EXTS:
        raise AppError("INVALID_FILE_TYPE", f"导入文件仅支持 {', '.join(sorted(IMPORT_EXTS))}：{filename}", 422)
    return ext


IMPORT_EXTS = {".xlsx", ".xlsm", ".csv"}


def _hash_and_copy(src: BinaryIO, dst: BinaryIO, *, max_bytes: int | None = None) -> tuple[int, str]:
    """1MB 分块拷贝 + 边算 sha256（大文件全程只占 1MB 缓冲）。"""
    digest = hashlib.sha256()
    total = 0
    while True:
        chunk = src.read(STREAM_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if max_bytes is not None and total > max_bytes:
            raise AppError("FILE_TOO_LARGE", f"文件超过上限 {_human_mb(max_bytes)}", 413, {"limit_bytes": max_bytes})
        digest.update(chunk)
        dst.write(chunk)
    return total, digest.hexdigest()


def _write_or_fail(path: Any, data: bytes) -> None:
    """写文件；权限/磁盘问题转成**可读的 500 提示**，不要裸抛 OSError。

    生产环境附件目录是宿主卷（`./data/files:/app/data/files`），容器内以 uid 10001 非 root 运行。
    若宿主目录属 root:root，写入会抛 `PermissionError` → 直接被全局 handler 当成未知 500，
    日志里只有一行 traceback，现场很难判断是权限问题。
    """
    try:
        path.write_bytes(data)
    except PermissionError as exc:
        raise AppError(
            "STORAGE_PERMISSION_DENIED",
            "附件目录不可写（容器内用户 uid 10001 无权限）。请在部署目录执行：chown -R 10001:10001 data/files logs",
            500,
            {"path": str(path)},
        ) from exc
    except OSError as exc:
        raise AppError(
            "STORAGE_WRITE_FAILED",
            f"附件写入失败：{exc.strerror or exc}",
            500,
            {"path": str(path)},
        ) from exc


class LocalFileStore:
    """开发/测试实现：存本地目录，行为与对象存储一致。"""

    backend = "local"

    def __init__(self, base_dir: str | None = None) -> None:
        self.base_dir = Path(base_dir or settings.STORAGE_LOCAL_DIR).resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        if not key or "/" in key or ".." in key:
            raise AppError("INVALID_KEY", "非法的对象 key", 400)
        return self.base_dir / key

    def put(self, data: bytes, filename: str, mime: str | None = None) -> StoredFile:
        key = _object_key(filename)
        path = self._path(key)
        _write_or_fail(path, data)
        return StoredFile(
            key=key,
            size=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            mime=mime or "application/octet-stream",
            filename=filename,
        )

    def put_stream(
        self, fp: BinaryIO, filename: str, mime: str | None = None, *, size: int | None = None
    ) -> StoredFile:
        """流式落盘：1MB 分块写临时文件，**不整体读入内存**。

        `size` 给定时校验实际字节数（防 Content-Length 撒谎）；写完原子改名，避免半截文件。
        """
        key = _object_key(filename)
        path = self._path(key)
        tmp = path.with_name(f".{key}.part")
        try:
            with tmp.open("wb") as out:
                total, sha = _hash_and_copy(fp, out, max_bytes=size)
            if size is not None and total != size:
                raise AppError("UPLOAD_INCOMPLETE", f"文件大小不一致（声明 {size}，实际 {total}）", 400)
            os.replace(tmp, path)
        except PermissionError as exc:
            tmp.unlink(missing_ok=True)
            raise AppError(
                "STORAGE_PERMISSION_DENIED",
                "附件目录不可写（容器内用户 uid 10001 无权限）。请在部署目录执行：chown -R 10001:10001 data/files logs",
                500,
                {"path": str(path)},
            ) from exc
        except OSError as exc:
            tmp.unlink(missing_ok=True)
            if isinstance(exc, FileNotFoundError):
                raise
            raise AppError(
                "STORAGE_WRITE_FAILED", f"附件写入失败：{exc.strerror or exc}", 500, {"path": str(path)}
            ) from exc
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        return StoredFile(
            key=key,
            size=total,
            sha256=sha,
            mime=mime or "application/octet-stream",
            filename=filename,
        )

    def get(self, key: str) -> tuple[bytes, str]:
        path = self._path(key)
        if not path.exists():
            raise AppError("FILE_NOT_FOUND", "文件不存在", 404)
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return path.read_bytes(), mime

    def open_stream(self, key: str) -> BinaryIO:
        """逐块读取（`with store.open_stream(key) as fp:`），调用方负责关闭。"""
        path = self._path(key)
        if not path.exists():
            raise AppError("FILE_NOT_FOUND", "文件不存在", 404)
        return path.open("rb")

    def exists(self, key: str) -> bool:
        try:
            return self._path(key).exists()
        except AppError:
            return False

    def delete(self, key: str) -> None:
        try:
            self._path(key).unlink(missing_ok=True)
        except AppError:
            return

    def presigned_url(self, key: str, expires_sec: int = 600) -> str | None:
        return None


class S3FileStore:
    """生产实现：MinIO（S3 兼容）。开发机无法拉取镜像，因此未做本地联调；接口与 LocalFileStore 一致。"""

    backend = "minio"

    def __init__(self) -> None:
        from minio import Minio

        self.client = Minio(
            settings.MINIO_ENDPOINT,
            access_key=settings.MINIO_ACCESS_KEY,
            secret_key=settings.MINIO_SECRET_KEY,
            secure=settings.MINIO_SECURE,
        )
        self.bucket = settings.MINIO_BUCKET
        if not self.client.bucket_exists(self.bucket):
            self.client.make_bucket(self.bucket)

    def put(self, data: bytes, filename: str, mime: str | None = None) -> StoredFile:
        import io

        key = _object_key(filename)
        mime = mime or "application/octet-stream"
        self.client.put_object(self.bucket, key, io.BytesIO(data), len(data), content_type=mime)
        return StoredFile(key=key, size=len(data), sha256=hashlib.sha256(data).hexdigest(), mime=mime, filename=filename)

    def put_stream(
        self, fp: BinaryIO, filename: str, mime: str | None = None, *, size: int | None = None
    ) -> StoredFile:
        """流式上传到 MinIO：先落本地临时文件（边写边算 sha256/大小），再 `fput_object` 上传。

        这样 S3 端能拿到准确 `length`（`put_object` 需要 Content-Length），
        且大文件全程只经过磁盘，不在内存里拼 bytes。
        """
        import tempfile

        mime = mime or "application/octet-stream"
        key = _object_key(filename)
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(prefix=".dsj-upload-", suffix=Path(filename or "").suffix[:10], delete=False) as tmp:
                tmp_path = tmp.name
                total, sha = _hash_and_copy(fp, tmp, max_bytes=size)
            if size is not None and total != size:
                raise AppError("UPLOAD_INCOMPLETE", f"文件大小不一致（声明 {size}，实际 {total}）", 400)
            self.client.fput_object(self.bucket, key, tmp_path, content_type=mime)
        except BaseException:
            try:
                self.client.remove_object(self.bucket, key)
            except Exception:  # noqa: BLE001 - 清理失败不影响原异常
                pass
            raise
        finally:
            if tmp_path:
                Path(tmp_path).unlink(missing_ok=True)
        return StoredFile(key=key, size=total, sha256=sha, mime=mime, filename=filename)

    def get(self, key: str) -> tuple[bytes, str]:
        resp = self.client.get_object(self.bucket, key)
        try:
            data = resp.read()
            mime = resp.headers.get("Content-Type", "application/octet-stream")
        finally:
            resp.close()
            resp.release_conn()
        return data, mime

    def open_stream(self, key: str) -> BinaryIO:
        """MinIO 响应本身是流式可读的（urllib3 HTTPResponse），`close()` 时释放连接。"""
        return self.client.get_object(self.bucket, key)  # type: ignore[no-any-return]

    def exists(self, key: str) -> bool:
        try:
            self.client.stat_object(self.bucket, key)
            return True
        except Exception:
            return False

    def delete(self, key: str) -> None:
        try:
            self.client.remove_object(self.bucket, key)
        except Exception:
            return

    def presigned_url(self, key: str, expires_sec: int = 600) -> str | None:
        from datetime import timedelta

        return self.client.presigned_get_object(self.bucket, key, expires=timedelta(seconds=expires_sec))


_store: FileStore | None = None


def get_store() -> FileStore:
    global _store
    if _store is None:
        _store = S3FileStore() if settings.STORAGE_BACKEND == "minio" else LocalFileStore()
    return _store


def set_store(store: FileStore) -> None:
    global _store
    _store = store


def store_health() -> str:
    try:
        st = get_store()
        if st.backend == "local":
            return "ok" if os.access(settings.STORAGE_LOCAL_DIR, os.W_OK) else "fail"
        return "ok"
    except Exception:  # pragma: no cover
        return "fail"
