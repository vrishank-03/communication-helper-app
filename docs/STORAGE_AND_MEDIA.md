# Storage Abstraction, `ffprobe` Preflight & Worker Timeouts (Phase 0.5 Ops Guide)

This reference covers production media storage (`Cloudflare R2` / `AWS S3` vs `LOCAL`), `ffprobe` upload preflight enforcement, and Celery worker timeout alignment.

---

## 1. Switching to S3 / Cloudflare R2 (`STORAGE_BACKEND=S3`)

By default, local development stores uploaded videos on disk (`STORAGE_BACKEND=LOCAL` under `LOCAL_STORAGE_ROOT`, defaulting to `data/media`). When running Streamlit and Celery workers across separate containers or hosts, enable shared S3-compatible object storage:

```bash
# Required for Cloudflare R2 / AWS S3 / MinIO
STORAGE_BACKEND=S3
S3_BUCKET=oll-educator-eval-prod
S3_ACCESS_KEY_ID=<access-key-id>
S3_SECRET_ACCESS_KEY=<secret-access-key>

# Cloudflare R2 endpoint & region ("auto" is default)
S3_ENDPOINT_URL=https://<cloudflare-account-id>.r2.cloudflarestorage.com
S3_REGION=auto

# For AWS S3 instead of R2, omit S3_ENDPOINT_URL and set your AWS region:
# S3_REGION=ap-south-1

# Optional key namespace & admin playback presigned URL expiry
S3_PREFIX=educator-eval
S3_PRESIGNED_TTL_SECONDS=900
```

### Cloudflare R2 / S3 Bucket Notes
- **Signature & Checksums:** `S3StorageBackend` automatically configures `signature_version="s3v4"` with `request_checksum_calculation="when_required"` and `response_checksum_validation="when_required"`, avoiding R2 flexible-checksum signature errors out of the box.
- **Browser CORS (Admin Video Playback):** Admin session detail plays retained videos (`ERROR`, `ESCALATED_CONDUCT`, `ESCALATED_PLAGIARISM`) via short-lived presigned `GET` URLs (`S3_PRESIGNED_TTL_SECONDS`, default 15 min). Allow `GET` and `HEAD` (including `Range` headers for scrubbing) from your admin portal origin:
  ```json
  [
    {
      "AllowedOrigins": ["https://eval.oll.co"],
      "AllowedMethods": ["GET", "HEAD"],
      "AllowedHeaders": ["Range", "*"],
      "ExposeHeaders": ["Content-Length", "Content-Range", "Accept-Ranges"],
      "MaxAgeSeconds": 3600
    }
  ]
  ```
- **Bucket Lifecycle Safety Net:** Normal evaluations delete processed objects automatically (`media_objects.status = 'DELETED'`). Add a bucket lifecycle rule on prefix `educator-eval/uploads/` to abort incomplete multipart uploads after **1 day** and expire retained hold/error objects after your compliance retention window (e.g., **30–90 days**).

---

## 2. `ffprobe` Media Preflight in Docker / Linux

Every uploaded video is inspected **before** creating `submissions` rows or dispatching Celery jobs—rejecting empty files, corrupt containers, silent videos (`has_audio=false`), audio-only files (`has_video=false`), and out-of-range durations immediately in the UI.

### Docker / Debian / Ubuntu Installation
```dockerfile
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
```

### Production Environment Variables
```bash
# Enforce strict fail-closed preflight in staging/production (default False in local dev)
MEDIA_REQUIRE_FFPROBE=true
FFPROBE_BIN=ffprobe
FFPROBE_TIMEOUT_SECONDS=20

# Educator upload bounds
VIDEO_MIN_DURATION_SECONDS=5.0
VIDEO_MAX_DURATION_SECONDS=240.0
VIDEO_MAX_SIZE_MB=200
```

> **Note:** Keep Streamlit's upload limit aligned in `.streamlit/config.toml` (`[server] maxUploadSize = 200`) and reverse-proxy body limits (`client_max_body_size 210m;` in Nginx).

---

## 3. Worker Timeout & Lease Alignment

All worker deadlines, Celery limits, lease heartbeats, and UI polling thresholds derive from `core/config.py` with strict ordering invariants (`JOB_HEARTBEAT_SECONDS < JOB_RUNNING_LEASE_SECONDS` and `JOB_DEADLINE_S < CELERY_TASK_SOFT_TIME_LIMIT_S < CELERY_TASK_TIME_LIMIT_S < CELERY_VISIBILITY_TIMEOUT_S`):

| Variable | Default | Purpose |
| :--- | :---: | :--- |
| `JOB_DEADLINE_S` | `900` (15m) | Cooperative stage deadline inside `process_video_submission` (works on `--pool=solo` & `prefork`). |
| `CELERY_TASK_SOFT_TIME_LIMIT_S` | `960` (`JOB_DEADLINE_S + 60`) | Raises `SoftTimeLimitExceeded`; worker catches it and writes fenced `ERROR` state cleanly while retaining video for 1-click retry. |
| `CELERY_TASK_TIME_LIMIT_S` | `1020` (`SOFT + 60`) | Hard `SIGKILL` backstop if an underlying C/network socket hangs completely. |
| `CELERY_VISIBILITY_TIMEOUT_S` | `7200` (`>= 2 * HARD`) | Redis broker visibility timeout preventing duplicate redelivery of in-flight tasks. |
| `JOB_RUNNING_LEASE_SECONDS` | `90` | Rolling PostgreSQL lease TTL on `processing_jobs`. |
| `JOB_HEARTBEAT_SECONDS` | `25` | Background lease renewal interval while the worker is alive (stops at `CELERY_TASK_SOFT_TIME_LIMIT_S`). |
| `UPLOAD_TIMEOUT_S` | `180` | Max wait for Gemini File API video processing (`ACTIVE` state). |
