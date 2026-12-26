# services/storage.py
"""
Pluggable media storage abstraction (`LOCAL` filesystem + S3-compatible object storage
including Cloudflare R2, AWS S3, and MinIO) + `media_objects` PostgreSQL helpers (Phase 0.5).
"""

from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Iterator
import uuid

from psycopg2.extras import RealDictCursor

from core import config
from core.config import RETAINED_VIDEO_DIR, logger
from core.database import get_conn
from services.media import MediaProbeResult, compute_file_sha256

_COPY_CHUNK_BYTES = 1024 * 1024  # 1 MiB
_ALLOWED_VIDEO_CONTENT_TYPES = {
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
}


class StorageError(RuntimeError):
    """Raised on storage backend operational failures."""


class StoragePathError(ValueError):
    """Raised when an object key is empty, absolute, or attempts path traversal."""


@dataclass(frozen=True)
class StoragePutResult:
    storage_backend: str
    bucket: str | None
    object_key: str
    size_bytes: int
    content_type: str


def normalize_object_key(object_key: str) -> str:
    """
    Validate and normalize a relative POSIX object key (e.g. `uploads/<session_id>/<uuid>.mp4`).
    Strictly rejects absolute paths, Windows drive letters, backslashes, null bytes, and `.` / `..`.
    """
    if not isinstance(object_key, str) or not object_key.strip():
        raise StoragePathError("Object key must be a non-empty relative path.")
    if "\x00" in object_key:
        raise StoragePathError("Object key must not contain null bytes.")
    if "\\" in object_key or ":" in object_key:
        raise StoragePathError(f"Invalid characters in object key: {object_key!r}")
    if object_key.startswith("/") or os.path.isabs(object_key):
        raise StoragePathError(f"Object key must be relative, got: {object_key!r}")

    parts = object_key.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise StoragePathError(f"Unsafe path segment in object key: {object_key!r}")

    return "/".join(parts)


def infer_video_content_type(filename: str | None, fallback: str = "video/mp4") -> str:
    ext = os.path.splitext(filename or "")[1].lower()
    return _ALLOWED_VIDEO_CONTENT_TYPES.get(ext, fallback)


def build_media_object_key(
    session_id: str,
    filename: str | None = None,
    *,
    media_id: str | None = None,
) -> tuple[str, str]:
    """Return `(media_uuid, 'uploads/<safe_session_id>/<media_uuid>.<ext>')`."""
    safe_sid = re.sub(r"[^A-Za-z0-9._-]", "_", str(session_id or "").strip()).strip(".")
    if not safe_sid:
        safe_sid = "unknown_session"
    mid = str(media_id or uuid.uuid4())
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in _ALLOWED_VIDEO_CONTENT_TYPES:
        ext = ".mp4"
    return mid, f"uploads/{safe_sid}/{mid}{ext}"


class StorageBackend(ABC):
    """Common interface across local disk and S3-compatible object storage."""

    backend_name: str
    bucket: str | None

    @abstractmethod
    def put_file(
        self,
        local_path: str | Path,
        object_key: str,
        content_type: str = "application/octet-stream",
    ) -> StoragePutResult:
        raise NotImplementedError

    @abstractmethod
    def put_bytes(
        self,
        data: bytes,
        object_key: str,
        content_type: str = "application/octet-stream",
    ) -> StoragePutResult:
        raise NotImplementedError

    @abstractmethod
    @contextmanager
    def download_to_temp(self, object_key: str, suffix: str = "") -> Iterator[Path]:
        raise NotImplementedError

    @abstractmethod
    def delete_object(self, object_key: str) -> bool:
        raise NotImplementedError

    @abstractmethod
    def exists(self, object_key: str) -> bool:
        raise NotImplementedError

    @abstractmethod
    def get_playback_source(
        self,
        object_key: str,
        expires_in: int | None = None,
    ) -> str | Path | None:
        raise NotImplementedError


class LocalStorageBackend(StorageBackend):
    """
    Filesystem storage rooted at `LOCAL_STORAGE_ROOT`.
    Uses atomic temp-file + `os.replace` writes and strict path-traversal protection.
    """

    def __init__(self, root_dir: str | Path | None = None):
        target_root = root_dir if root_dir is not None else config.LOCAL_STORAGE_ROOT
        self.root = Path(target_root).resolve()
        self.backend_name = "LOCAL"
        self.bucket = None

    def _resolve_path(self, object_key: str) -> tuple[str, Path]:
        norm_key = normalize_object_key(object_key)
        candidate = (self.root / Path(*norm_key.split("/"))).resolve()
        if candidate == self.root or not candidate.is_relative_to(self.root):
            raise StoragePathError(
                f"Object key {object_key!r} escapes storage root {self.root}"
            )
        return norm_key, candidate

    def put_file(
        self,
        local_path: str | Path,
        object_key: str,
        content_type: str = "application/octet-stream",
    ) -> StoragePutResult:
        src = Path(local_path)
        if not src.is_file():
            raise FileNotFoundError(f"Source file does not exist: {src}")
        size_bytes = src.stat().st_size
        if size_bytes <= 0:
            raise ValueError("Cannot store an empty (0-byte) media file.")

        norm_key, dst = self._resolve_path(object_key)
        dst.parent.mkdir(parents=True, exist_ok=True)

        tmp_name = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=str(dst.parent),
                prefix=".tmp_put_",
                delete=False,
            ) as tmp_fh:
                tmp_name = tmp_fh.name
                with src.open("rb") as src_fh:
                    shutil.copyfileobj(src_fh, tmp_fh, length=_COPY_CHUNK_BYTES)
                tmp_fh.flush()
                os.fsync(tmp_fh.fileno())
            os.replace(tmp_name, dst)
            tmp_name = None
        finally:
            if tmp_name and os.path.exists(tmp_name):
                try:
                    os.remove(tmp_name)
                except OSError:
                    pass

        return StoragePutResult(
            storage_backend="LOCAL",
            bucket=None,
            object_key=norm_key,
            size_bytes=size_bytes,
            content_type=content_type,
        )

    def put_bytes(
        self,
        data: bytes,
        object_key: str,
        content_type: str = "application/octet-stream",
    ) -> StoragePutResult:
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError("data must be bytes-like")
        raw = bytes(data)
        if len(raw) <= 0:
            raise ValueError("Cannot store empty (0-byte) media payload.")

        norm_key, dst = self._resolve_path(object_key)
        dst.parent.mkdir(parents=True, exist_ok=True)

        tmp_name = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=str(dst.parent),
                prefix=".tmp_put_",
                delete=False,
            ) as tmp_fh:
                tmp_name = tmp_fh.name
                tmp_fh.write(raw)
                tmp_fh.flush()
                os.fsync(tmp_fh.fileno())
            os.replace(tmp_name, dst)
            tmp_name = None
        finally:
            if tmp_name and os.path.exists(tmp_name):
                try:
                    os.remove(tmp_name)
                except OSError:
                    pass

        return StoragePutResult(
            storage_backend="LOCAL",
            bucket=None,
            object_key=norm_key,
            size_bytes=len(raw),
            content_type=content_type,
        )

    @contextmanager
    def download_to_temp(self, object_key: str, suffix: str = "") -> Iterator[Path]:
        norm_key, src = self._resolve_path(object_key)
        if not src.is_file():
            raise FileNotFoundError(f"Local media object not found: {norm_key}")

        eff_suffix = suffix or src.suffix or ".tmp"
        tmp_name = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                suffix=eff_suffix,
                prefix="eval_media_",
                delete=False,
            ) as tmp_fh:
                tmp_name = tmp_fh.name
                with src.open("rb") as src_fh:
                    shutil.copyfileobj(src_fh, tmp_fh, length=_COPY_CHUNK_BYTES)
            yield Path(tmp_name)
        finally:
            if tmp_name and os.path.exists(tmp_name):
                try:
                    os.remove(tmp_name)
                except OSError:
                    pass

    def delete_object(self, object_key: str) -> bool:
        _, dst = self._resolve_path(object_key)
        try:
            dst.unlink()
        except FileNotFoundError:
            pass
        return True

    def exists(self, object_key: str) -> bool:
        _, dst = self._resolve_path(object_key)
        return dst.is_file()

    def get_playback_source(
        self,
        object_key: str,
        expires_in: int | None = None,
    ) -> Path | None:
        _, dst = self._resolve_path(object_key)
        return dst if dst.is_file() else None


def _is_s3_not_found(exc: Exception) -> bool:
    resp = getattr(exc, "response", None)
    if not isinstance(resp, dict):
        return False
    err_code = str((resp.get("Error") or {}).get("Code") or "").strip()
    if err_code in {"404", "NoSuchKey", "NotFound"}:
        return True
    http_code = (resp.get("ResponseMetadata") or {}).get("HTTPStatusCode")
    return http_code == 404


class S3StorageBackend(StorageBackend):
    """
    S3-compatible object storage backend (Cloudflare R2, AWS S3, MinIO).
    Configures `s3v4` signatures and `when_required` checksum calculation/validation
    for out-of-the-box Cloudflare R2 compatibility, and imports `boto3` lazily.
    """

    def __init__(
        self,
        *,
        bucket: str | None = None,
        endpoint_url: str | None = None,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        region: str | None = None,
        prefix: str | None = None,
        presigned_ttl_seconds: int | None = None,
        client=None,
    ):
        eff_bucket = bucket if bucket is not None else config.S3_BUCKET
        if not eff_bucket or not str(eff_bucket).strip():
            raise ValueError("S3_BUCKET must be configured when using S3StorageBackend.")

        self.backend_name = "S3"
        self.bucket = str(eff_bucket).strip()
        self.endpoint_url = (
            endpoint_url if endpoint_url is not None else config.S3_ENDPOINT_URL
        )
        self.access_key_id = (
            access_key_id if access_key_id is not None else config.S3_ACCESS_KEY_ID
        )
        self.secret_access_key = (
            secret_access_key
            if secret_access_key is not None
            else config.S3_SECRET_ACCESS_KEY
        )
        self.region = (
            str(region).strip()
            if region is not None
            else (config.S3_REGION or "auto")
        )
        raw_prefix = config.S3_PREFIX if prefix is None else prefix
        self.prefix = str(raw_prefix or "").strip().strip("/")
        self.presigned_ttl_seconds = int(
            presigned_ttl_seconds
            if presigned_ttl_seconds is not None
            else config.S3_PRESIGNED_TTL_SECONDS
        )
        self._client = client if client is not None else self._build_client()

    def _build_client(self):
        try:
            import boto3
            from botocore.config import Config
        except ImportError as exc:
            raise StorageError(
                "boto3 is required for STORAGE_BACKEND='S3'. Install it with `pip install boto3`."
            ) from exc

        s3_cfg = Config(
            signature_version="s3v4",
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        )
        kwargs: dict = {
            "region_name": self.region or "auto",
            "config": s3_cfg,
        }
        if self.endpoint_url:
            kwargs["endpoint_url"] = self.endpoint_url
        if self.access_key_id:
            kwargs["aws_access_key_id"] = self.access_key_id
        if self.secret_access_key:
            kwargs["aws_secret_access_key"] = self.secret_access_key

        return boto3.client("s3", **kwargs)

    def _resolve_s3_key(self, object_key: str) -> tuple[str, str]:
        norm_key = normalize_object_key(object_key)
        if self.prefix:
            full_key = (
                norm_key
                if norm_key.startswith(f"{self.prefix}/")
                else f"{self.prefix}/{norm_key}"
            )
        else:
            full_key = norm_key
        return norm_key, full_key

    def put_file(
        self,
        local_path: str | Path,
        object_key: str,
        content_type: str = "application/octet-stream",
    ) -> StoragePutResult:
        src = Path(local_path)
        if not src.is_file():
            raise FileNotFoundError(f"Source file does not exist: {src}")
        size_bytes = src.stat().st_size
        if size_bytes <= 0:
            raise ValueError("Cannot upload an empty (0-byte) media file.")

        norm_key, s3_key = self._resolve_s3_key(object_key)
        self._client.upload_file(
            str(src),
            self.bucket,
            s3_key,
            ExtraArgs={"ContentType": content_type},
        )
        return StoragePutResult(
            storage_backend="S3",
            bucket=self.bucket,
            object_key=norm_key,
            size_bytes=size_bytes,
            content_type=content_type,
        )

    def put_bytes(
        self,
        data: bytes,
        object_key: str,
        content_type: str = "application/octet-stream",
    ) -> StoragePutResult:
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError("data must be bytes-like")
        raw = bytes(data)
        if len(raw) <= 0:
            raise ValueError("Cannot upload empty (0-byte) media payload.")

        norm_key, s3_key = self._resolve_s3_key(object_key)
        self._client.put_object(
            Bucket=self.bucket,
            Key=s3_key,
            Body=raw,
            ContentType=content_type,
        )
        return StoragePutResult(
            storage_backend="S3",
            bucket=self.bucket,
            object_key=norm_key,
            size_bytes=len(raw),
            content_type=content_type,
        )

    @contextmanager
    def download_to_temp(self, object_key: str, suffix: str = "") -> Iterator[Path]:
        norm_key, s3_key = self._resolve_s3_key(object_key)
        eff_suffix = suffix or Path(norm_key).suffix or ".tmp"
        tmp_name = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                suffix=eff_suffix,
                prefix="eval_s3_",
                delete=False,
            ) as tmp_fh:
                tmp_name = tmp_fh.name
            self._client.download_file(self.bucket, s3_key, tmp_name)
            yield Path(tmp_name)
        finally:
            if tmp_name and os.path.exists(tmp_name):
                try:
                    os.remove(tmp_name)
                except OSError:
                    pass

    def delete_object(self, object_key: str) -> bool:
        _, s3_key = self._resolve_s3_key(object_key)
        try:
            self._client.delete_object(Bucket=self.bucket, Key=s3_key)
        except Exception as exc:
            if _is_s3_not_found(exc):
                return True
            raise
        return True

    def exists(self, object_key: str) -> bool:
        _, s3_key = self._resolve_s3_key(object_key)
        try:
            self._client.head_object(Bucket=self.bucket, Key=s3_key)
            return True
        except Exception as exc:
            if _is_s3_not_found(exc):
                return False
            raise

    def get_playback_source(
        self,
        object_key: str,
        expires_in: int | None = None,
    ) -> str | None:
        _, s3_key = self._resolve_s3_key(object_key)
        ttl = int(expires_in if expires_in is not None else self.presigned_ttl_seconds)
        return self._client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self.bucket, "Key": s3_key},
            ExpiresIn=ttl,
        )


def get_storage_backend(
    backend_name: str | None = None,
    *,
    bucket: str | None = None,
) -> StorageBackend:
    """Instantiate the configured or specified `StorageBackend` (`LOCAL` or `S3`)."""
    selected = str(backend_name or config.STORAGE_BACKEND or "LOCAL").strip().upper()
    if selected == "S3":
        return S3StorageBackend(bucket=bucket)
    if selected == "LOCAL":
        return LocalStorageBackend()
    raise ValueError(f"Unsupported storage backend: {selected!r}")


# ── PostgreSQL `media_objects` & `submissions` Helpers ──────


def _extract_probe_fields(probe_result: MediaProbeResult | dict | None) -> dict:
    if probe_result is None:
        return {
            "duration_seconds": None,
            "has_video": True,
            "has_audio": True,
            "video_codec": None,
            "audio_codec": None,
            "width": None,
            "height": None,
            "probe_metadata": None,
            "sha256": None,
        }
    if isinstance(probe_result, MediaProbeResult):
        return {
            "duration_seconds": probe_result.duration_seconds,
            "has_video": bool(probe_result.has_video),
            "has_audio": bool(probe_result.has_audio),
            "video_codec": probe_result.video_codec,
            "audio_codec": probe_result.audio_codec,
            "width": probe_result.width,
            "height": probe_result.height,
            "probe_metadata": probe_result.raw_metadata,
            "sha256": probe_result.sha256,
        }
    if isinstance(probe_result, dict):
        return {
            "duration_seconds": probe_result.get("duration_seconds"),
            "has_video": bool(probe_result.get("has_video", True)),
            "has_audio": bool(probe_result.get("has_audio", True)),
            "video_codec": probe_result.get("video_codec"),
            "audio_codec": probe_result.get("audio_codec"),
            "width": probe_result.get("width"),
            "height": probe_result.get("height"),
            "probe_metadata": probe_result.get("probe_metadata")
            if "probe_metadata" in probe_result
            else probe_result.get("raw_metadata"),
            "sha256": probe_result.get("sha256"),
        }
    raise TypeError(f"Unsupported probe_result type: {type(probe_result)!r}")


def store_media_file(
    local_path: str | Path,
    session_id: str,
    filename: str | None,
    content_type: str | None = None,
    probe_result: MediaProbeResult | dict | None = None,
    sha256: str | None = None,
    *,
    storage_backend: StorageBackend | None = None,
    cur=None,
) -> dict:
    """
    Persist `local_path` into the active `StorageBackend` and insert an `ACTIVE` row
    in `media_objects`. If `cur` is provided, inserts inside the caller's transaction
    (the caller should delete `object_key` if it later rolls back); otherwise commits
    its own transaction and rolls back storage on DB failure.
    """
    backend = storage_backend if storage_backend is not None else get_storage_backend()
    probe_fields = _extract_probe_fields(probe_result)
    eff_sha256 = sha256 or probe_fields["sha256"] or compute_file_sha256(local_path)
    eff_content_type = (content_type or "").strip() or infer_video_content_type(filename)
    media_id, object_key = build_media_object_key(session_id, filename)

    put_res = backend.put_file(local_path, object_key, eff_content_type)

    insert_sql = """
        INSERT INTO media_objects (
            id, storage_backend, bucket, object_key, content_type,
            size_bytes, sha256, duration_seconds, has_video, has_audio,
            video_codec, audio_codec, width, height, probe_metadata, status
        )
        VALUES (
            %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, 'ACTIVE'
        )
        RETURNING id, storage_backend, bucket, object_key, content_type,
                  size_bytes, sha256, duration_seconds, has_video, has_audio,
                  video_codec, audio_codec, width, height, probe_metadata,
                  status, created_at, deleted_at
    """
    probe_json = (
        json.dumps(probe_fields["probe_metadata"])
        if probe_fields["probe_metadata"] is not None
        else None
    )
    params = (
        media_id,
        put_res.storage_backend,
        put_res.bucket,
        put_res.object_key,
        put_res.content_type,
        int(put_res.size_bytes),
        eff_sha256,
        probe_fields["duration_seconds"],
        probe_fields["has_video"],
        probe_fields["has_audio"],
        probe_fields["video_codec"],
        probe_fields["audio_codec"],
        probe_fields["width"],
        probe_fields["height"],
        probe_json,
    )

    def _insert_with_cursor(active_cur) -> dict:
        active_cur.execute(insert_sql, params)
        row = active_cur.fetchone()
        if isinstance(row, dict):
            return dict(row)
        cols = [d[0] for d in active_cur.description]
        return dict(zip(cols, row))

    try:
        if cur is not None:
            return _insert_with_cursor(cur)

        with get_conn() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as managed_cur:
                record = _insert_with_cursor(managed_cur)
            conn.commit()
            return record
    except Exception:
        try:
            backend.delete_object(put_res.object_key)
        except Exception as cleanup_exc:
            logger.warning(
                f"services.storage - Failed cleaning up {put_res.object_key} after DB error: {cleanup_exc}"
            )
        raise


def get_media_object(media_object_id: str | None, *, conn=None) -> dict | None:
    """Fetch a `media_objects` row by UUID, or `None` if absent."""
    if not media_object_id:
        return None

    sql = """
        SELECT id, storage_backend, bucket, object_key, content_type,
               size_bytes, sha256, duration_seconds, has_video, has_audio,
               video_codec, audio_codec, width, height, probe_metadata,
               status, created_at, deleted_at
        FROM media_objects
        WHERE id = %s
    """

    def _fetch(active_conn) -> dict | None:
        with active_conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(sql, (str(media_object_id),))
            row = cur.fetchone()
            return dict(row) if row else None

    if conn is not None:
        return _fetch(conn)
    with get_conn() as managed_conn:
        return _fetch(managed_conn)


def delete_media_object(
    media_object_id: str | None,
    *,
    storage_backend: StorageBackend | None = None,
) -> bool:
    """
    Idempotently delete a media object's underlying bytes from its storage backend
    and mark `media_objects.status = 'DELETED'`, `deleted_at = CURRENT_TIMESTAMP`.
    """
    if not media_object_id:
        return False

    row = get_media_object(media_object_id)
    if not row:
        return False

    backend = (
        storage_backend
        if storage_backend is not None
        else get_storage_backend(row["storage_backend"], bucket=row.get("bucket"))
    )
    backend.delete_object(row["object_key"])

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE media_objects
                SET status = 'DELETED',
                    deleted_at = COALESCE(deleted_at, CURRENT_TIMESTAMP)
                WHERE id = %s
                """,
                (str(media_object_id),),
            )
        conn.commit()
    return True


def get_latest_session_media_object(
    session_id: str,
    task_type: str | None = None,
    *,
    active_only: bool = True,
    conn=None,
) -> dict | None:
    """
    Look up the most recent `media_objects` record linked to `submissions` for `session_id`
    (optionally scoped to `task_type`).
    """
    if not session_id:
        return None

    clauses = ["sub.session_id = %s", "sub.media_object_id IS NOT NULL"]
    params: list = [session_id]
    if task_type:
        clauses.append("sub.task_type = %s")
        params.append(task_type)
    if active_only:
        clauses.append("mo.status = 'ACTIVE'")

    sql = f"""
        SELECT mo.id, mo.storage_backend, mo.bucket, mo.object_key, mo.content_type,
               mo.size_bytes, mo.sha256, mo.duration_seconds, mo.has_video, mo.has_audio,
               mo.video_codec, mo.audio_codec, mo.width, mo.height, mo.probe_metadata,
               mo.status, mo.created_at, mo.deleted_at,
               sub.id AS submission_id, sub.task_type
        FROM submissions sub
        JOIN media_objects mo ON mo.id = sub.media_object_id
        WHERE {' AND '.join(clauses)}
        ORDER BY sub.created_at DESC, mo.created_at DESC
        LIMIT 1
    """

    def _run(active_conn) -> dict | None:
        with active_conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(sql, tuple(params))
            row = cur.fetchone()
            return dict(row) if row else None

    if conn is not None:
        return _run(conn)
    with get_conn() as managed_conn:
        return _run(managed_conn)


def session_has_retained_media(
    session_id: str,
    *,
    task_type: str | None = None,
    retained_video_dir: str | Path = RETAINED_VIDEO_DIR,
    storage_backend: StorageBackend | None = None,
) -> bool:
    """
    Return True if `session_id` has either:
    1. An `ACTIVE` `media_objects` row whose object exists in its storage backend, OR
    2. A legacy retained file at `<retained_video_dir>/<session_id>.mp4`.
    """
    if not session_id:
        return False

    retained_path = Path(retained_video_dir) / f"{session_id}.mp4"
    if retained_path.is_file():
        return True

    mobj = get_latest_session_media_object(
        session_id, task_type=task_type, active_only=True
    )
    if mobj is None and task_type is not None:
        mobj = get_latest_session_media_object(session_id, active_only=True)
    if not mobj:
        return False

    try:
        backend = (
            storage_backend
            if storage_backend is not None
            else get_storage_backend(mobj["storage_backend"], bucket=mobj.get("bucket"))
        )
        return backend.exists(mobj["object_key"])
    except Exception as exc:
        logger.warning(
            f"services.storage - Error checking retained media for session {session_id}: {exc}"
        )
        return False


def resolve_submission_media_path(
    submission_row: dict | None,
    *,
    storage_backend: StorageBackend | None = None,
    retained_video_dir: str | Path = RETAINED_VIDEO_DIR,
    expires_in: int | None = None,
) -> str | Path | None:
    """
    Resolve playback or local file location for a submission dict/row:
    - New Phase 0.5 rows with `media_object_id`: resolves via `media_objects` +
      `backend.get_playback_source(...)` (local `Path` for `LOCAL`, presigned URL `str` for `S3`).
    - Legacy rows without `media_object_id`: falls back cleanly to `submission_row["file_path"]`
      or `<retained_video_dir>/<session_id>.mp4` when present on disk.
    """
    if not isinstance(submission_row, dict):
        return None

    media_object_id = submission_row.get("media_object_id")
    if media_object_id:
        # Allow pre-joined submission rows to avoid an extra query when fields are already present
        if (
            submission_row.get("object_key")
            and submission_row.get("storage_backend")
            and submission_row.get("media_status", "ACTIVE") == "ACTIVE"
        ):
            mobj = {
                "storage_backend": submission_row["storage_backend"],
                "bucket": submission_row.get("bucket"),
                "object_key": submission_row["object_key"],
                "status": submission_row.get("media_status", "ACTIVE"),
            }
        else:
            mobj = get_media_object(media_object_id)

        if mobj and mobj.get("status") == "ACTIVE":
            backend = (
                storage_backend
                if storage_backend is not None
                else get_storage_backend(
                    mobj["storage_backend"], bucket=mobj.get("bucket")
                )
            )
            src = backend.get_playback_source(mobj["object_key"], expires_in=expires_in)
            if src is not None:
                return src

    legacy_fp = submission_row.get("file_path")
    if legacy_fp:
        legacy_path = Path(str(legacy_fp))
        if legacy_path.is_file():
            return legacy_path

    sid = submission_row.get("session_id")
    if sid:
        retained_path = Path(retained_video_dir) / f"{sid}.mp4"
        if retained_path.is_file():
            return retained_path

    return None
