# tests/test_phase_0_5_storage_media.py
"""
Phase 0.5 automated tests:
- `LocalStorageBackend` atomic put/exists/download_to_temp/delete + path-traversal rejection
- `S3StorageBackend` lazy `boto3` client configuration (Cloudflare R2 `s3v4` + `when_required`
  checksums) + put/download/presigned URL/exists/idempotent delete
- `ffprobe` preflight parsing & educator video validation (valid video+audio, stream duration
  fallback, attached cover-art rejection, missing audio/video, too-short/too-long, oversized,
  corrupt exit, timeout, missing `ffprobe` strict vs local-dev mode)
- Streaming SHA-256 + `store_media_file` / `delete_media_object` PostgreSQL persistence,
  `submit_video` preflight gate & `submissions.media_object_id` linkage, legacy fallback
  in `resolve_submission_media_path` & `ui.admin._resolve_session_playback_sources`
- Celery worker `media_object_id` resolution, cleanup vs retention, `SoftTimeLimitExceeded`
  fenced `ERROR` handling, and config/Celery timeout alignment invariants
"""

import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import MagicMock, patch
import uuid

from celery.exceptions import SoftTimeLimitExceeded
from psycopg2.extras import RealDictCursor

from core import config
from core.database import get_conn
from services import media, storage
from services.jobs import create_queued_job_in_tx, enqueue_retry_submission
from services.media import (
    MediaValidationError,
    compute_file_sha256,
    probe_media_file,
    validate_video_submission,
)
from services.storage import (
    LocalStorageBackend,
    S3StorageBackend,
    StorageError,
    StoragePathError,
    delete_media_object,
    get_media_object,
    resolve_submission_media_path,
    store_media_file,
)
from services.submission import revert_submission, submit_video
from ui.admin import _resolve_session_playback_sources
from worker import task as worker_task
from worker.celery_app import UpstreamUnavailable, celery_app


def _sample_ffprobe_json(
    *,
    duration="42.5",
    stream_duration=None,
    has_video=True,
    has_audio=True,
    attached_pic_only=False,
) -> str:
    streams = []
    if has_video:
        v_stream = {
            "index": 0,
            "codec_type": "video",
            "codec_name": "mjpeg" if attached_pic_only else "h264",
            "width": 1280,
            "height": 720,
            "disposition": {"attached_pic": 1 if attached_pic_only else 0},
        }
        if stream_duration is not None:
            v_stream["duration"] = str(stream_duration)
        streams.append(v_stream)
    if has_audio:
        a_stream = {
            "index": 1,
            "codec_type": "audio",
            "codec_name": "aac",
            "channels": 2,
            "sample_rate": "48000",
        }
        if stream_duration is not None:
            a_stream["duration"] = str(stream_duration)
        streams.append(a_stream)

    fmt: dict = {"format_name": "mov,mp4,m4a,3gp,3g2,mj2"}
    if duration is not None:
        fmt["duration"] = str(duration)

    return json.dumps({"streams": streams, "format": fmt})


class _UploadedFileStub:
    """File-like upload stub that verifies streaming `read(chunk_size)` support."""

    def __init__(self, data: bytes, name: str = "lesson_demo.mp4", mime: str = "video/mp4"):
        self._buf = io.BytesIO(data)
        self.name = name
        self.type = mime
        self.getvalue_called = False

    def seek(self, pos: int, whence: int = 0):
        return self._buf.seek(pos, whence)

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def getvalue(self) -> bytes:
        self.getvalue_called = True
        return self._buf.getvalue()


class _Phase05DBMixin:
    def setUp(self):
        super().setUp()
        self._created_sessions: list[str] = []
        self._created_educators: list[str] = []
        self._created_media_ids: list[str] = []

    def tearDown(self):
        with get_conn() as conn:
            with conn.cursor() as cur:
                if self._created_sessions:
                    cur.execute(
                        "SELECT media_object_id FROM submissions "
                        "WHERE session_id = ANY(%s) AND media_object_id IS NOT NULL",
                        (self._created_sessions,),
                    )
                    for (mid,) in cur.fetchall():
                        if mid and str(mid) not in self._created_media_ids:
                            self._created_media_ids.append(str(mid))

                    cur.execute(
                        "DELETE FROM processing_jobs WHERE session_id = ANY(%s)",
                        (self._created_sessions,),
                    )
                    cur.execute(
                        "DELETE FROM processing_events WHERE session_id = ANY(%s)",
                        (self._created_sessions,),
                    )
                    cur.execute(
                        "DELETE FROM evaluation_flags WHERE session_id = ANY(%s)",
                        (self._created_sessions,),
                    )
                    cur.execute(
                        "DELETE FROM submissions WHERE session_id = ANY(%s)",
                        (self._created_sessions,),
                    )
                    cur.execute(
                        "DELETE FROM evaluation_sessions WHERE id = ANY(%s)",
                        (self._created_sessions,),
                    )
                if self._created_media_ids:
                    cur.execute(
                        "DELETE FROM media_objects WHERE id = ANY(%s::uuid[])",
                        (self._created_media_ids,),
                    )
                if self._created_educators:
                    cur.execute(
                        "DELETE FROM educators WHERE id = ANY(%s)",
                        (self._created_educators,),
                    )
            conn.commit()
        super().tearDown()

    def _create_educator(self, label: str = "P05") -> str:
        ed_id = f"TEST_{label}_ED_{uuid.uuid4().hex[:8]}"
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO educators (id, name) VALUES (%s, %s)",
                    (ed_id, f"Educator {label}"),
                )
            conn.commit()
        self._created_educators.append(ed_id)
        return ed_id

    def _create_session(
        self,
        educator_id: str,
        *,
        phase: str = "AWAITING_VIDEO",
        round_number: int = 1,
        conversation: list | None = None,
        state_data: dict | None = None,
    ) -> str:
        sid = f"TEST_P05_SES_{uuid.uuid4().hex[:10]}"
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO evaluation_sessions
                        (id, educator_id, scenario, nonce, phase, round_number, conversation, state_data)
                    VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb)
                    """,
                    (
                        sid,
                        educator_id,
                        "Scenario: Explain Ohm's Law to Grade 7 students.",
                        "Raise two fingers at the start.",
                        phase,
                        round_number,
                        json.dumps(conversation or []),
                        json.dumps(state_data or {}),
                    ),
                )
            conn.commit()
        self._created_sessions.append(sid)
        return sid


class TestLocalStorageBackend(unittest.TestCase):
    def test_put_exists_download_to_temp_playback_and_idempotent_delete(self):
        with tempfile.TemporaryDirectory() as tmp_root, tempfile.TemporaryDirectory() as src_dir:
            backend = LocalStorageBackend(root_dir=tmp_root)
            payload = b"valid-mp4-video-stream-bytes-" * 128
            src_file = Path(src_dir) / "sample.mp4"
            src_file.write_bytes(payload)

            key = "uploads/SES_101/clip.mp4"
            self.assertFalse(backend.exists(key))
            self.assertIsNone(backend.get_playback_source(key))

            res = backend.put_file(src_file, key, "video/mp4")
            self.assertEqual(res.storage_backend, "LOCAL")
            self.assertIsNone(res.bucket)
            self.assertEqual(res.object_key, key)
            self.assertEqual(res.size_bytes, len(payload))
            self.assertTrue(backend.exists(key))

            playback_path = backend.get_playback_source(key)
            self.assertIsInstance(playback_path, Path)
            self.assertTrue(playback_path.is_file())

            with backend.download_to_temp(key, suffix=".mp4") as temp_copy:
                self.assertTrue(temp_copy.is_file())
                self.assertNotEqual(temp_copy.resolve(), playback_path.resolve())
                self.assertEqual(temp_copy.read_bytes(), payload)

            # Temp copy cleaned up on context exit, while stored object remains intact!
            self.assertFalse(temp_copy.exists())
            self.assertTrue(backend.exists(key))

            # Overwrite atomically via put_bytes
            updated = b"replacement-video-payload"
            res2 = backend.put_bytes(updated, key, "video/mp4")
            self.assertEqual(res2.size_bytes, len(updated))
            self.assertEqual(playback_path.read_bytes(), updated)

            # Idempotent delete succeeds both times
            self.assertTrue(backend.delete_object(key))
            self.assertFalse(backend.exists(key))
            self.assertIsNone(backend.get_playback_source(key))
            self.assertTrue(backend.delete_object(key))

    def test_path_traversal_and_absolute_keys_rejected(self):
        with tempfile.TemporaryDirectory() as tmp_root:
            backend = LocalStorageBackend(root_dir=tmp_root)
            bad_keys = [
                "",
                "   ",
                "../escape.mp4",
                "uploads/../../escape.mp4",
                "./clip.mp4",
                "uploads/./clip.mp4",
                "/etc/passwd",
                r"uploads\..\escape.mp4",
                r"C:\Windows\win.ini",
                "uploads//double.mp4",
                "uploads/null\x00byte.mp4",
            ]
            for bad in bad_keys:
                with self.subTest(bad_key=bad):
                    with self.assertRaises(StoragePathError):
                        backend.put_bytes(b"abc", bad, "video/mp4")
                    with self.assertRaises(StoragePathError):
                        backend.exists(bad)
                    with self.assertRaises(StoragePathError):
                        backend.delete_object(bad)
                    with self.assertRaises(StoragePathError):
                        backend.get_playback_source(bad)
                    with self.assertRaises(StoragePathError):
                        with backend.download_to_temp(bad):
                            pass


class TestS3StorageBackendMockedBoto3(unittest.TestCase):
    def _install_fake_boto_modules(self):
        fake_client = MagicMock(name="s3_client")
        captured_configs: list[dict] = []

        class FakeConfig:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
                captured_configs.append(kwargs)

        fake_boto3 = ModuleType("boto3")
        fake_boto3.client = MagicMock(return_value=fake_client)

        fake_botocore = ModuleType("botocore")
        fake_botocore_cfg = ModuleType("botocore.config")
        fake_botocore_cfg.Config = FakeConfig

        modules = {
            "boto3": fake_boto3,
            "botocore": fake_botocore,
            "botocore.config": fake_botocore_cfg,
        }
        return modules, fake_boto3, fake_client, captured_configs

    def test_s3_client_r2_config_and_full_crud_lifecycle(self):
        modules, fake_boto3, fake_client, captured_configs = self._install_fake_boto_modules()

        with (
            patch.dict(sys.modules, modules),
            tempfile.TemporaryDirectory() as tmp_dir,
        ):
            backend = S3StorageBackend(
                bucket="oll-r2-bucket",
                endpoint_url="https://acct123.r2.cloudflarestorage.com",
                access_key_id="AKIA_TEST",
                secret_access_key="SECRET_TEST",
                region="auto",
                prefix="educator-eval",
                presigned_ttl_seconds=900,
            )

            self.assertEqual(len(captured_configs), 1)
            self.assertEqual(
                captured_configs[0],
                {
                    "signature_version": "s3v4",
                    "request_checksum_calculation": "when_required",
                    "response_checksum_validation": "when_required",
                },
            )
            fake_boto3.client.assert_called_once()
            args, kwargs = fake_boto3.client.call_args
            self.assertEqual(args, ("s3",))
            self.assertEqual(kwargs["endpoint_url"], "https://acct123.r2.cloudflarestorage.com")
            self.assertEqual(kwargs["region_name"], "auto")
            self.assertEqual(kwargs["aws_access_key_id"], "AKIA_TEST")
            self.assertEqual(kwargs["aws_secret_access_key"], "SECRET_TEST")
            self.assertIs(kwargs["config"].kwargs, captured_configs[0])

            # 1. put_file
            local_video = Path(tmp_dir) / "answer.mp4"
            local_video.write_bytes(b"s3-video-content-12345")
            put_res = backend.put_file(local_video, "uploads/SES_9/uid1.mp4", "video/mp4")
            self.assertEqual(put_res.storage_backend, "S3")
            self.assertEqual(put_res.bucket, "oll-r2-bucket")
            self.assertEqual(put_res.object_key, "uploads/SES_9/uid1.mp4")
            fake_client.upload_file.assert_called_once_with(
                str(local_video),
                "oll-r2-bucket",
                "educator-eval/uploads/SES_9/uid1.mp4",
                ExtraArgs={"ContentType": "video/mp4"},
            )

            # 2. put_bytes
            backend.put_bytes(b"raw-bytes", "uploads/SES_9/uid2.webm", "video/webm")
            fake_client.put_object.assert_called_once_with(
                Bucket="oll-r2-bucket",
                Key="educator-eval/uploads/SES_9/uid2.webm",
                Body=b"raw-bytes",
                ContentType="video/webm",
            )

            # 3. exists (True + 404 False)
            fake_client.head_object.return_value = {"ContentLength": 22}
            self.assertTrue(backend.exists("uploads/SES_9/uid1.mp4"))

            not_found_exc = Exception("Not Found")
            not_found_exc.response = {"Error": {"Code": "404"}, "ResponseMetadata": {"HTTPStatusCode": 404}}
            fake_client.head_object.side_effect = not_found_exc
            self.assertFalse(backend.exists("uploads/SES_9/missing.mp4"))

            # 4. download_to_temp writes streamed bytes and cleans up temp file even on exception
            def _fake_download(bucket, key, dest_filename):
                Path(dest_filename).write_bytes(b"downloaded-from-r2")

            fake_client.download_file.side_effect = _fake_download
            observed_tmp: Path | None = None
            with self.assertRaises(RuntimeError):
                with backend.download_to_temp("uploads/SES_9/uid1.mp4", suffix=".mp4") as dl_path:
                    observed_tmp = dl_path
                    self.assertTrue(dl_path.is_file())
                    self.assertEqual(dl_path.read_bytes(), b"downloaded-from-r2")
                    raise RuntimeError("boom inside worker block")
            self.assertIsNotNone(observed_tmp)
            self.assertFalse(observed_tmp.exists())

            # 5. get_playback_source -> presigned GET URL
            fake_client.generate_presigned_url.return_value = "https://r2.example/signed.mp4?X-Amz-Expires=900"
            url = backend.get_playback_source("uploads/SES_9/uid1.mp4")
            self.assertEqual(url, "https://r2.example/signed.mp4?X-Amz-Expires=900")
            fake_client.generate_presigned_url.assert_called_once_with(
                "get_object",
                Params={
                    "Bucket": "oll-r2-bucket",
                    "Key": "educator-eval/uploads/SES_9/uid1.mp4",
                },
                ExpiresIn=900,
            )

            # 6. delete_object is idempotent even on NoSuchKey
            no_key_exc = Exception("NoSuchKey")
            no_key_exc.response = {"Error": {"Code": "NoSuchKey"}}
            fake_client.delete_object.side_effect = [None, no_key_exc]
            self.assertTrue(backend.delete_object("uploads/SES_9/uid1.mp4"))
            self.assertTrue(backend.delete_object("uploads/SES_9/uid1.mp4"))

    def test_missing_boto3_raises_clear_storage_error(self):
        with patch.dict(sys.modules, {"boto3": None, "botocore": None, "botocore.config": None}):
            with self.assertRaises(StorageError):
                S3StorageBackend(bucket="oll-r2-bucket")


class TestFfprobeMediaValidation(unittest.TestCase):
    def test_valid_video_and_stream_duration_fallback_and_streaming_sha256(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            vid_path = Path(tmp_dir) / "teaching.mp4"
            payload = os.urandom(200_000)  # spans multiple 64KB chunks
            vid_path.write_bytes(payload)
            expected_sha = hashlib.sha256(payload).hexdigest()

            self.assertEqual(compute_file_sha256(vid_path, chunk_size=16_384), expected_sha)

            ok_proc = subprocess.CompletedProcess(
                args=["ffprobe"],
                returncode=0,
                stdout=_sample_ffprobe_json(duration="68.4"),
                stderr="",
            )
            with patch("services.media.subprocess.run", return_value=ok_proc) as mock_run:
                res = validate_video_submission(
                    vid_path,
                    max_size_mb=50,
                    min_duration_s=5.0,
                    max_duration_s=240.0,
                )

            self.assertTrue(res.probed)
            self.assertAlmostEqual(res.duration_seconds, 68.4)
            self.assertTrue(res.has_video)
            self.assertTrue(res.has_audio)
            self.assertEqual(res.video_codec, "h264")
            self.assertEqual(res.audio_codec, "aac")
            self.assertEqual(res.width, 1280)
            self.assertEqual(res.height, 720)
            self.assertEqual(res.audio_channels, 2)
            self.assertEqual(res.audio_sample_rate, 48000)
            self.assertEqual(res.sha256, expected_sha)
            self.assertFalse(mock_run.call_args.kwargs.get("shell", True))

            # Fallback to stream duration when format.duration is N/A
            fallback_proc = subprocess.CompletedProcess(
                args=["ffprobe"],
                returncode=0,
                stdout=_sample_ffprobe_json(duration="N/A", stream_duration="31.25"),
                stderr="",
            )
            with patch("services.media.subprocess.run", return_value=fallback_proc):
                res_fb = validate_video_submission(vid_path)
            self.assertAlmostEqual(res_fb.duration_seconds, 31.25)

    def test_rejects_missing_audio_missing_video_cover_art_duration_corrupt_timeout_and_size(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            vid_path = Path(tmp_dir) / "candidate.mp4"
            vid_path.write_bytes(b"fake-video-container-bytes" * 100)

            empty_path = Path(tmp_dir) / "empty.mp4"
            empty_path.write_bytes(b"")
            with self.assertRaises(MediaValidationError):
                validate_video_submission(empty_path)

            # Oversized check fails fast before calling ffprobe
            with patch("services.media.subprocess.run") as mock_run:
                with self.assertRaises(MediaValidationError) as ctx_big:
                    validate_video_submission(vid_path, max_size_mb=0.0001)
                self.assertIn("exceeds", str(ctx_big.exception))
                mock_run.assert_not_called()

            cases = [
                ("no_audio", _sample_ffprobe_json(has_video=True, has_audio=False), "audio"),
                ("no_video", _sample_ffprobe_json(has_video=False, has_audio=True), "audio only"),
                (
                    "attached_cover_art_mp3",
                    _sample_ffprobe_json(has_video=True, has_audio=True, attached_pic_only=True),
                    "audio only",
                ),
                ("too_short", _sample_ffprobe_json(duration="2.4"), "too short"),
                ("too_long", _sample_ffprobe_json(duration="305.0"), "too long"),
            ]
            for label, stdout_json, expected_phrase in cases:
                with self.subTest(case=label):
                    proc = subprocess.CompletedProcess(
                        args=["ffprobe"], returncode=0, stdout=stdout_json, stderr=""
                    )
                    with patch("services.media.subprocess.run", return_value=proc):
                        with self.assertRaises(MediaValidationError) as ctx:
                            validate_video_submission(
                                vid_path, min_duration_s=5.0, max_duration_s=240.0
                            )
                        self.assertIn(expected_phrase.lower(), str(ctx.exception).lower())

            # Corrupt ffprobe non-zero exit
            corrupt_proc = subprocess.CompletedProcess(
                args=["ffprobe"],
                returncode=1,
                stdout="",
                stderr="moov atom not found",
            )
            with patch("services.media.subprocess.run", return_value=corrupt_proc):
                with self.assertRaises(MediaValidationError) as ctx_corrupt:
                    validate_video_submission(vid_path)
                self.assertIn("valid video", str(ctx_corrupt.exception).lower())

            # TimeoutExpired
            with patch(
                "services.media.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd=["ffprobe"], timeout=20),
            ):
                with self.assertRaises(MediaValidationError) as ctx_to:
                    validate_video_submission(vid_path)
                self.assertIn("timed out", str(ctx_to.exception).lower())

    def test_missing_ffprobe_binary_strict_vs_dev_mode(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            vid_path = Path(tmp_dir) / "local_dev.mp4"
            vid_path.write_bytes(b"dev-video-payload-12345")

            with patch("services.media.subprocess.run", side_effect=FileNotFoundError("ffprobe")):
                # Strict production mode -> raises MediaValidationError
                with patch.object(media, "MEDIA_REQUIRE_FFPROBE", True):
                    with self.assertRaises(MediaValidationError) as ctx:
                        validate_video_submission(vid_path)
                    self.assertIn("ffprobe", str(ctx.exception).lower())

                # Local dev mode -> logs warning, returns probed=False with valid SHA-256
                with patch.object(media, "MEDIA_REQUIRE_FFPROBE", False):
                    probe = probe_media_file(vid_path)
                    self.assertFalse(probe.probed)
                    validated = validate_video_submission(vid_path)
                    self.assertFalse(validated.probed)
                    self.assertEqual(
                        validated.sha256,
                        hashlib.sha256(b"dev-video-payload-12345").hexdigest(),
                    )


class TestMediaPersistenceSubmissionAndWorker(_Phase05DBMixin, unittest.TestCase):
    def test_store_get_delete_media_object_and_playback_resolution(self):
        ed_id = self._create_educator("STORE")
        sid = self._create_session(ed_id)

        with tempfile.TemporaryDirectory() as storage_root, tempfile.TemporaryDirectory() as src_dir:
            local_backend = LocalStorageBackend(root_dir=storage_root)
            src_video = Path(src_dir) / "demo.mp4"
            raw = f"demo-video-{uuid.uuid4().hex}".encode("utf-8")
            src_video.write_bytes(raw)

            ok_proc = subprocess.CompletedProcess(
                args=["ffprobe"],
                returncode=0,
                stdout=_sample_ffprobe_json(duration="55.0"),
                stderr="",
            )
            with patch("services.media.subprocess.run", return_value=ok_proc):
                probe = validate_video_submission(src_video)

            record = store_media_file(
                src_video,
                session_id=sid,
                filename="demo.mp4",
                content_type="video/mp4",
                probe_result=probe,
                storage_backend=local_backend,
            )
            self._created_media_ids.append(str(record["id"]))

            self.assertEqual(record["storage_backend"], "LOCAL")
            self.assertEqual(record["status"], "ACTIVE")
            self.assertAlmostEqual(record["duration_seconds"], 55.0)
            self.assertEqual(record["video_codec"], "h264")
            self.assertEqual(record["audio_codec"], "aac")
            self.assertTrue(local_backend.exists(record["object_key"]))

            fetched = get_media_object(record["id"])
            self.assertIsNotNone(fetched)
            self.assertEqual(fetched["sha256"], probe.sha256)

            resolved = resolve_submission_media_path(
                {"media_object_id": record["id"]},
                storage_backend=local_backend,
            )
            self.assertIsInstance(resolved, Path)
            self.assertTrue(resolved.is_file())

            # Legacy fallback when media_object_id is None
            legacy_file = Path(src_dir) / "legacy_clip.mp4"
            legacy_file.write_bytes(b"legacy-bytes")
            self.assertEqual(
                resolve_submission_media_path({"media_object_id": None, "file_path": str(legacy_file)}),
                legacy_file,
            )
            admin_sources = _resolve_session_playback_sources(
                {
                    "id": sid,
                    "phase": "ESCALATED_CONDUCT",
                    "submissions": [{"task_type": "INITIAL", "file_path": str(legacy_file)}],
                }
            )
            self.assertEqual(len(admin_sources), 1)
            self.assertEqual(Path(admin_sources[0]["source"]), legacy_file)

            # Delete marks DELETED and removes stored bytes; playback resolves to None
            self.assertTrue(delete_media_object(record["id"], storage_backend=local_backend))
            self.assertFalse(local_backend.exists(record["object_key"]))
            deleted_row = get_media_object(record["id"])
            self.assertEqual(deleted_row["status"], "DELETED")
            self.assertIsNotNone(deleted_row["deleted_at"])
            self.assertIsNone(
                resolve_submission_media_path(
                    {"media_object_id": record["id"]},
                    storage_backend=local_backend,
                )
            )

    def test_submit_video_rejects_invalid_before_db_and_persists_valid_submission(self):
        ed_id = self._create_educator("SUB")
        sid = self._create_session(ed_id)

        with tempfile.TemporaryDirectory() as storage_root:
            local_backend = LocalStorageBackend(root_dir=storage_root)

            # 1. Invalid silent video -> rejected BEFORE any DB row or storage object is created
            silent_proc = subprocess.CompletedProcess(
                args=["ffprobe"],
                returncode=0,
                stdout=_sample_ffprobe_json(has_video=True, has_audio=False),
                stderr="",
            )
            bad_upload = _UploadedFileStub(
                f"silent-bytes-{uuid.uuid4().hex}".encode("utf-8"),
                name="silent.mp4",
            )
            conv: list = []
            with patch("services.media.subprocess.run", return_value=silent_proc):
                with self.assertRaises(MediaValidationError):
                    submit_video(
                        bad_upload,
                        sid,
                        ed_id,
                        "INITIAL",
                        conv,
                        return_job=True,
                        storage_backend=local_backend,
                    )

            with get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT COUNT(*) FROM submissions WHERE session_id = %s", (sid,))
                    self.assertEqual(cur.fetchone()[0], 0)
                    cur.execute("SELECT COUNT(*) FROM processing_jobs WHERE session_id = %s", (sid,))
                    self.assertEqual(cur.fetchone()[0], 0)

            # 2. Valid video -> streams upload, creates media_objects + submissions.media_object_id + QUEUED job
            valid_proc = subprocess.CompletedProcess(
                args=["ffprobe"],
                returncode=0,
                stdout=_sample_ffprobe_json(duration="48.0"),
                stderr="",
            )
            good_payload = f"good-teaching-video-{uuid.uuid4().hex}".encode("utf-8")
            good_upload = _UploadedFileStub(good_payload, name="lesson.mp4")

            with patch("services.media.subprocess.run", return_value=valid_proc):
                legacy_ref, job_id = submit_video(
                    good_upload,
                    sid,
                    ed_id,
                    "INITIAL",
                    conv,
                    return_job=True,
                    storage_backend=local_backend,
                )

            self.assertFalse(good_upload.getvalue_called, "Upload must stream via read(), not getvalue()")
            self.assertTrue(Path(legacy_ref).is_file())
            self.assertIsNotNone(job_id)

            with get_conn() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(
                        "SELECT id, media_object_id, file_sha256 FROM submissions WHERE session_id = %s",
                        (sid,),
                    )
                    sub_row = cur.fetchone()

            self.assertIsNotNone(sub_row)
            self.assertIsNotNone(sub_row["media_object_id"])
            media_id = str(sub_row["media_object_id"])
            self._created_media_ids.append(media_id)

            mobj = get_media_object(media_id)
            self.assertEqual(mobj["status"], "ACTIVE")
            self.assertEqual(mobj["sha256"], hashlib.sha256(good_payload).hexdigest())

            # 3. revert_submission cancels queued job, removes submission, and marks media_object DELETED
            with patch.object(storage, "get_storage_backend", return_value=local_backend):
                revert_submission(sid, cancel_job_id=job_id)

            mobj_after = get_media_object(media_id)
            self.assertEqual(mobj_after["status"], "DELETED")
            self.assertFalse(local_backend.exists(mobj["object_key"]))

    def test_worker_resolves_media_object_deletes_on_success_and_retains_on_soft_timeout(self):
        ed_id = self._create_educator("WRK")
        sid_ok = self._create_session(ed_id)
        sid_to = self._create_session(ed_id)

        with tempfile.TemporaryDirectory() as storage_root:
            local_backend = LocalStorageBackend(root_dir=storage_root)
            valid_proc = subprocess.CompletedProcess(
                args=["ffprobe"],
                returncode=0,
                stdout=_sample_ffprobe_json(duration="60.0"),
                stderr="",
            )

            # A) Success flow (`INITIAL` -> `FOLLOW_UP`, not in RETAIN_PHASES -> deletes media_object)
            up_ok = _UploadedFileStub(
                f"worker-ok-{uuid.uuid4().hex}".encode("utf-8"),
                name="initial_ok.mp4",
            )
            with patch("services.media.subprocess.run", return_value=valid_proc):
                _, job_ok = submit_video(
                    up_ok,
                    sid_ok,
                    ed_id,
                    "INITIAL",
                    [],
                    return_job=True,
                    storage_backend=local_backend,
                )

            with get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT media_object_id FROM submissions WHERE session_id = %s",
                        (sid_ok,),
                    )
                    mid_ok = str(cur.fetchone()[0])
            self._created_media_ids.append(mid_ok)

            uploaded_temp_paths: list[Path] = []
            fake_remote = MagicMock()
            fake_remote.name = "files/gemini-temp-ok"
            fake_remote.state.name = "ACTIVE"

            def _capture_gemini_upload(*, file):
                p = Path(file)
                self.assertTrue(p.is_file())
                uploaded_temp_paths.append(p)
                return fake_remote

            mock_model_calls = [
                (
                    {
                        "transcript": (
                            "Today we will connect an LED and resistor in series and observe how "
                            "increasing resistance lowers the current flowing through our circuit."
                        ),
                        "duration_seconds": 60.0,
                        "word_count": 23,
                        "content_type": "CLASSROOM_TEACHING_SPEECH",
                    },
                    "gemini-3.8-flash",
                ),
                (
                    {
                        "severity": "NONE",
                        "categories": [],
                        "directed_at_students": False,
                        "involves_minors": False,
                        "educator_is_source": True,
                        "evidence": [],
                        "rationale": "Safe teaching demonstration.",
                        "confidence": "HIGH",
                    },
                    "gemini-3.8-flash",
                ),
                (
                    {
                        "pedagogy_score": 8,
                        "pedagogy_reasoning": "Good scaffolding.",
                        "tech_accuracy_score": 8,
                        "tech_accuracy_reasoning": "Accurate Ohm's Law explanation.",
                        "communication_score": 8,
                        "communication_reasoning": "Clear delivery.",
                        "next_question": "What happens if a student omits the resistor?",
                    },
                    "gemini-3.8-flash",
                ),
            ]

            with (
                patch.object(worker_task, "get_storage_backend", return_value=local_backend),
                patch.object(worker_task.gemini_client.files, "upload", side_effect=_capture_gemini_upload),
                patch.object(worker_task.gemini_client.files, "delete", return_value=None),
                patch.object(worker_task, "call_model", side_effect=mock_model_calls),
            ):
                outcome_ok = worker_task.process_video_submission.run(
                    session_id=sid_ok,
                    file_path=None,
                    task_type="INITIAL",
                    job_id=job_ok,
                )

            self.assertEqual(outcome_ok["phase"], "FOLLOW_UP")
            self.assertEqual(len(uploaded_temp_paths), 1)
            # Worker temp download file cleaned up in finally
            self.assertFalse(uploaded_temp_paths[0].exists())
            # Media object deleted because FOLLOW_UP is not in RETAIN_PHASES
            mobj_ok = get_media_object(mid_ok)
            self.assertEqual(mobj_ok["status"], "DELETED")
            self.assertFalse(local_backend.exists(mobj_ok["object_key"]))

            # B) SoftTimeLimitExceeded flow -> fenced ERROR write + media_object retained + 1-click retry works
            up_to = _UploadedFileStub(
                f"worker-timeout-{uuid.uuid4().hex}".encode("utf-8"),
                name="initial_timeout.mp4",
            )
            with patch("services.media.subprocess.run", return_value=valid_proc):
                _, job_to = submit_video(
                    up_to,
                    sid_to,
                    ed_id,
                    "INITIAL",
                    [],
                    return_job=True,
                    storage_backend=local_backend,
                )

            with get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT media_object_id FROM submissions WHERE session_id = %s",
                        (sid_to,),
                    )
                    mid_to = str(cur.fetchone()[0])
            self._created_media_ids.append(mid_to)

            timeout_temp_paths: list[Path] = []

            def _upload_then_capture(*, file):
                timeout_temp_paths.append(Path(file))
                return fake_remote

            with (
                patch.object(worker_task, "get_storage_backend", return_value=local_backend),
                patch.object(worker_task.gemini_client.files, "upload", side_effect=_upload_then_capture),
                patch.object(worker_task.gemini_client.files, "delete", return_value=None),
                patch.object(worker_task, "call_model", side_effect=SoftTimeLimitExceeded()),
            ):
                outcome_to = worker_task.process_video_submission.run(
                    session_id=sid_to,
                    file_path=None,
                    task_type="INITIAL",
                    job_id=job_to,
                )

            self.assertEqual(outcome_to["phase"], "ERROR")
            self.assertEqual(outcome_to["reason"], "timeout")
            self.assertFalse(timeout_temp_paths[0].exists())

            # Media object remains ACTIVE in storage so educator retry works without RETAINED_VIDEO_DIR!
            mobj_to = get_media_object(mid_to)
            self.assertEqual(mobj_to["status"], "ACTIVE")
            self.assertTrue(local_backend.exists(mobj_to["object_key"]))

            with get_conn() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute("SELECT status, error_kind FROM processing_jobs WHERE id = %s", (job_to,))
                    jrow = cur.fetchone()
            self.assertEqual(jrow["status"], "FAILED")
            self.assertEqual(jrow["error_kind"], "timeout")

            # Verify 1-click retry finds retained media via media_objects even with an empty retained_video_dir
            dispatched: list[dict] = []
            with (
                tempfile.TemporaryDirectory() as empty_retained_dir,
                patch.object(storage, "get_storage_backend", return_value=local_backend),
            ):
                retry_res = enqueue_retry_submission(
                    sid_to,
                    dispatch_fn=lambda **kw: dispatched.append(kw),
                    retained_video_dir=empty_retained_dir,
                )
            self.assertTrue(retry_res["dispatched"])
            self.assertEqual(len(dispatched), 1)


class TestWorkerTimeoutAlignment(unittest.TestCase):
    def test_timeout_and_lease_constants_are_aligned_across_config_celery_and_task(self):
        self.assertGreater(config.JOB_DEADLINE_S, 0)
        self.assertGreaterEqual(
            config.CELERY_TASK_SOFT_TIME_LIMIT_S,
            config.JOB_DEADLINE_S + 30,
        )
        self.assertGreater(
            config.CELERY_TASK_TIME_LIMIT_S,
            config.CELERY_TASK_SOFT_TIME_LIMIT_S,
        )
        self.assertGreaterEqual(
            config.CELERY_VISIBILITY_TIMEOUT_S,
            config.CELERY_TASK_TIME_LIMIT_S * 2,
        )
        self.assertLess(config.JOB_HEARTBEAT_SECONDS, config.JOB_RUNNING_LEASE_SECONDS)
        self.assertGreaterEqual(config.PROCESSING_STALE_SECONDS, config.JOB_DEADLINE_S)

        self.assertEqual(
            celery_app.conf.task_soft_time_limit,
            config.CELERY_TASK_SOFT_TIME_LIMIT_S,
        )
        self.assertEqual(
            celery_app.conf.task_time_limit,
            config.CELERY_TASK_TIME_LIMIT_S,
        )
        self.assertEqual(
            celery_app.conf.broker_transport_options["visibility_timeout"],
            config.CELERY_VISIBILITY_TIMEOUT_S,
        )
        self.assertEqual(
            worker_task.process_video_submission.soft_time_limit,
            config.CELERY_TASK_SOFT_TIME_LIMIT_S,
        )
        self.assertEqual(
            worker_task.process_video_submission.time_limit,
            config.CELERY_TASK_TIME_LIMIT_S,
        )


if __name__ == "__main__":
    unittest.main()
