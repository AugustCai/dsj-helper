"""附件存储抽象：本地文件系统（LocalFileStore，开发/测试/小规模生产均可用）或 MinIO（S3FileStore）。

生产部署默认 `STORAGE_BACKEND=local`（数据卷持久化，零额外组件、内网离线友好）；
如已有 MinIO 改 `STORAGE_BACKEND=minio` 即可，接口完全一致。

对外统一接口：
    put(data: bytes, filename: str, mime: str) -> StoredFile(key, size, sha256)
    get(key: str) -> tuple[bytes, str]           # (content, mime)
    exists(key) -> bool
    delete(key) -> None
    presigned_url(key, expires) -> str | None    # MinIO 可用；local 返回 None
"""
from __future__ import annotations

import hashlib
import mimetypes
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.core.config import settings
from app.core.errors import AppError

ALLOWED_IMAGE_MIME = {"image/png", "image/jpeg", "image/gif", "image/webp", "image/svg+xml"}
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_FILE_BYTES = 50 * 1024 * 1024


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
    def get(self, key: str) -> tuple[bytes, str]: ...
    def exists(self, key: str) -> bool: ...
    def delete(self, key: str) -> None: ...
    def presigned_url(self, key: str, expires_sec: int = 600) -> str | None: ...


def _object_key(filename: str) -> str:
    ext = Path(filename or "").suffix.lower()[:10]
    return f"{uuid.uuid4().hex}{ext}"


def validate_upload(filename: str, mime: str | None, size: int, is_image: bool) -> str:
    mime = (mime or mimetypes.guess_type(filename or "")[0] or "application/octet-stream").lower()
    if is_image:
        if mime not in ALLOWED_IMAGE_MIME:
            raise AppError("INVALID_FILE_TYPE", f"不支持的图片类型：{mime}", 422)
        if size > MAX_IMAGE_BYTES:
            raise AppError("FILE_TOO_LARGE", "图片不能超过 10MB", 413)
    elif size > MAX_FILE_BYTES:
        raise AppError("FILE_TOO_LARGE", "附件不能超过 50MB", 413)
    if size <= 0:
        raise AppError("EMPTY_FILE", "文件为空", 422)
    return mime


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
        path.write_bytes(data)
        return StoredFile(
            key=key,
            size=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            mime=mime or "application/octet-stream",
            filename=filename,
        )

    def get(self, key: str) -> tuple[bytes, str]:
        path = self._path(key)
        if not path.exists():
            raise AppError("FILE_NOT_FOUND", "文件不存在", 404)
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return path.read_bytes(), mime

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

    def get(self, key: str) -> tuple[bytes, str]:
        resp = self.client.get_object(self.bucket, key)
        try:
            data = resp.read()
            mime = resp.headers.get("Content-Type", "application/octet-stream")
        finally:
            resp.close()
            resp.release_conn()
        return data, mime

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
