# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Photo Archive contributors

"""Photo Archive — FastAPI backend for uploading, tagging and publishing.

A single app serves both the static site and the admin API, so the cookie
and uploads share an origin. Publishing reuses scripts/build.py.

Start:     uvicorn server.app:app --host 127.0.0.1 --port 8080
Requires:  users.json with at least one user (see server/users.py), optionally PHOTO_ARCHIVE_SECRET.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import hmac
import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from PIL import Image, ImageOps, UnidentifiedImageError

from . import users as users_store

ROOT = Path(__file__).resolve().parent.parent
ROOT_REAL = ROOT.resolve()
PHOTOS = ROOT / "photos"
MEDIA = ROOT / "media"
UPLOADS = ROOT / "uploads"
PENDING = UPLOADS / "pending"
LIBRARY = ROOT / "library.json"
TECH_CACHE = ROOT / ".cache" / "index.json"
BUILD_SCRIPT = ROOT / "scripts" / "build.py"

MAX_UPLOAD = 80 * 1024 * 1024  # 80 MB
SESSION_TTL = 12 * 3600
PREVIEW_WIDTH = 480
ALLOWED_FORMATS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "TIFF": ".tif"}
HEIC_SUFFIXES = {".heic", ".heif"}
GZIP_TYPES = {"text/html", "text/css", "application/javascript", "application/json"}
EXTS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff"}
BLOCKED_ROOTS = {"scripts", "uploads", "server", "api", ".cache", ".git", ".venv"}

ID_RE = re.compile(r"^[0-9a-f]{16}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
UNSAFE_NAME_RE = re.compile(r"[^\w\-. ()]+", re.UNICODE)

log = logging.getLogger("photo-archive")

# ---------------------------------------------------------------------------
# Helpers: files, JSON, .env, slug
# ---------------------------------------------------------------------------


def slugify(text: str) -> str:
    """Same slug rule as scripts/build.py, so album slugs match the folders."""
    # Norwegian characters transliterate to ASCII (functional, not text).
    text = text.lower().strip()
    text = re.sub(r"[\u00e6\u00e5]", "a", text)
    text = re.sub(r"\u00f8", "o", text)
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-") or "album"


def prettify(name: str) -> str:
    name = re.sub(r"[-_]+", " ", name).strip()
    if name.islower() or name.isupper():
        name = name.capitalize()
    return name


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (json.JSONDecodeError, OSError) as exc:
        log.warning("could not read %s: %s", path, exc)
        return default


def write_json_atomic(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def require_users_file() -> None:
    """Refuses to start without users.json, with a message showing the add command."""
    try:
        users_store.load_document()
        try:
            os.chmod(users_store.USERS_FILE, 0o600)
        except OSError:
            pass
    except users_store.UsersError as exc:
        message = str(exc)
        if "server.users" not in message:
            message += f"\n\nCreate users with:\n  {users_store.START_HELP}"
        message += "\nSee server/users.py for list, passwd and remove."
        log.error(message)
        raise RuntimeError(message) from exc


def load_secret() -> bytes:
    env_secret = os.environ.get("PHOTO_ARCHIVE_SECRET", "").strip()
    if env_secret:
        return env_secret.encode("utf-8")
    key_file = ROOT / ".cache" / "session.key"
    try:
        existing = key_file.read_text(encoding="utf-8").strip()
    except OSError:
        existing = ""
    if existing:
        return existing.encode("utf-8")
    key = secrets.token_hex(32)
    key_file.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(key)
    return key.encode("utf-8")


def resolve_album_dir(slug: str) -> Path:
    """Slug → actual folder under photos/ (the folder name may differ from the slug)."""
    if not isinstance(slug, str) or not SLUG_RE.match(slug):
        raise HTTPException(400, "Invalid album.")
    if PHOTOS.is_dir():
        for folder in sorted(PHOTOS.iterdir()):
            if folder.is_dir() and not folder.name.startswith(".") and slugify(folder.name) == slug:
                return folder
    return PHOTOS / slug


def album_exists(slug: str) -> bool:
    return resolve_album_dir(slug).is_dir()


def safe_filename(original: str, ext: str) -> str:
    name = Path(original or "").name
    name = name.replace("\x00", "").replace("\\", "/")
    name = name.rsplit("/", 1)[-1]
    stem = Path(name).stem
    stem = UNSAFE_NAME_RE.sub("_", stem).strip(" .")
    stem = stem[:100].strip(" .") or "bilde"
    return stem + ext


# ---------------------------------------------------------------------------
# Session
# ---------------------------------------------------------------------------


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def make_token(secret: bytes, email: str) -> str:
    payload = json.dumps(
        {"email": email, "exp": int(time.time()) + SESSION_TTL}, separators=(",", ":")
    ).encode("utf-8")
    body = _b64encode(payload)
    signature = hmac.new(secret, body.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{body}.{signature}"


def token_payload(token: str | None, secret: bytes) -> dict | None:
    if not token or "." not in token:
        return None
    body, signature = token.rsplit(".", 1)
    expected = hmac.new(secret, body.encode("ascii", "ignore"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        return None
    try:
        payload = json.loads(_b64decode(body))
    except (ValueError, json.JSONDecodeError):
        return None
    if (
        not isinstance(payload, dict)
        or not isinstance(payload.get("email"), str)
        or not isinstance(payload.get("exp"), int)
        or payload["exp"] <= time.time()
    ):
        return None
    return payload


def session_user(request: Request) -> dict | None:
    """Valid cookie + the user still exists in users.json."""
    payload = token_payload(request.cookies.get("bb_session"), request.app.state.secret)
    if not payload:
        return None
    try:
        user = users_store.users_by_email().get(users_store.normalize_email(payload["email"]))
    except users_store.UsersError:
        return None
    if not user:
        return None
    return {
        "email": user.get("email", ""),
        "name": user.get("name", ""),
        "role": user.get("role", "admin"),
    }


def require_auth(request: Request) -> dict:
    user = session_user(request)
    if user is None:
        raise HTTPException(401, "Not logged in.")
    return user


def request_is_https(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    forwarded = request.headers.get("x-forwarded-proto", "")
    return forwarded.split(",")[0].strip().lower() == "https"


# ---------------------------------------------------------------------------
# Login rate limiting (5 failures per minute per IP + email)
# ---------------------------------------------------------------------------

_FAILURES: dict[str, list[float]] = {}
RATE_LIMIT = 5
RATE_WINDOW = 60.0


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def rate_ok(ip: str) -> bool:
    now = time.time()
    recent = [t for t in _FAILURES.get(ip, []) if now - t < RATE_WINDOW]
    if recent:
        _FAILURES[ip] = recent
    else:
        _FAILURES.pop(ip, None)
    return len(recent) < RATE_LIMIT


def record_failure(ip: str) -> None:
    _FAILURES.setdefault(ip, []).append(time.time())
    if len(_FAILURES) > 2000:
        now = time.time()
        stale = [key for key, times in _FAILURES.items() if not times or now - times[-1] > RATE_WINDOW]
        for key in stale:
            _FAILURES.pop(key, None)
        if len(_FAILURES) > 2000:
            _FAILURES.clear()


# ---------------------------------------------------------------------------
# Pending queue
# ---------------------------------------------------------------------------


def pending_dir(upload_id: str) -> Path:
    if not isinstance(upload_id, str) or not ID_RE.match(upload_id):
        raise HTTPException(404, "Upload not found.")
    return PENDING / upload_id


def load_meta(upload_id: str) -> dict:
    folder = pending_dir(upload_id)
    meta = read_json(folder / "meta.json", None)
    if not isinstance(meta, dict):
        raise HTTPException(404, "Upload not found.")
    meta.setdefault("id", upload_id)
    meta.setdefault("title", "")
    meta.setdefault("description", "")
    meta.setdefault("tags", [])
    meta.setdefault("place", "")
    meta.setdefault("width", 0)
    meta.setdefault("height", 0)
    return meta


def preview_url(meta: dict) -> str:
    preview = PENDING / meta["id"] / "preview.webp"
    try:
        version = int(preview.stat().st_mtime)
    except OSError:
        version = 0
    return f"/api/uploads/{meta['id']}/preview?v={version}"


def item_from_meta(meta: dict) -> dict:
    tags = meta.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    return {
        "id": meta["id"],
        "album": meta.get("album", ""),
        "filename": meta.get("filename", ""),
        "size": int(meta.get("size", 0) or 0),
        "width": int(meta.get("width", 0) or 0),
        "height": int(meta.get("height", 0) or 0),
        "uploaded": meta.get("uploaded", ""),
        "title": meta.get("title", ""),
        "description": meta.get("description", ""),
        "tags": list(tags),
        "place": meta.get("place", ""),
        "preview": preview_url(meta),
    }


def clean_tags(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts = value.split(",")
    elif isinstance(value, (list, tuple)):
        parts = [str(part) for part in value]
    else:
        raise HTTPException(400, "Tags must be a list or a comma-separated string.")
    tags: list[str] = []
    seen: set[str] = set()
    for part in parts:
        tag = str(part).strip()
        if not tag:
            continue
        tag = tag[:40]
        key = tag.casefold()
        if key in seen:
            continue
        seen.add(key)
        tags.append(tag)
        if len(tags) >= 50:
            break
    return tags


def list_pending_meta() -> list[dict]:
    if not PENDING.is_dir():
        return []
    metas: list[dict] = []
    for folder in PENDING.iterdir():
        if not folder.is_dir() or not ID_RE.match(folder.name):
            continue
        meta = read_json(folder / "meta.json", None)
        if isinstance(meta, dict):
            meta.setdefault("id", folder.name)
            metas.append(meta)
    metas.sort(key=lambda m: (str(m.get("uploaded", "")), m.get("id", "")), reverse=True)
    return metas


# ---------------------------------------------------------------------------
# Settings for static serving
# ---------------------------------------------------------------------------

_IMMUTABLE = "public, max-age=31536000, immutable"
_SHORT = "public, max-age=300"
_NO_CACHE = "no-cache"

_CONTENT_TYPES = {
    ".html": "text/html",
    ".css": "text/css",
    ".js": "application/javascript",
    ".mjs": "application/javascript",
    ".json": "application/json",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".txt": "text/plain",
    ".md": "text/plain",
    ".xml": "application/xml",
}

_GZIP_CACHE: dict[str, tuple[int, int, bytes]] = {}
_GZIP_CACHE_LIMIT = 64 * 1024 * 1024


def content_type_for(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in _CONTENT_TYPES:
        return _CONTENT_TYPES[ext]
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def cache_control_for(rel: str) -> str:
    if rel.startswith("media/") or rel.startswith("assets/fonts/"):
        return _IMMUTABLE
    if rel.startswith(("assets/css/", "assets/js/", "assets/data/")):
        return _SHORT
    if rel.startswith("assets/"):
        return _SHORT
    if rel in ("index.html", "admin.html", "library.json"):
        return _NO_CACHE
    if rel.endswith((".html", ".json")):
        return _NO_CACHE
    return _SHORT


def gzip_bytes(path: Path, st: os.stat_result) -> bytes:
    key = str(path)
    cached = _GZIP_CACHE.get(key)
    if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    data = path.read_bytes()
    compressed = gzip.compress(data, compresslevel=6, mtime=0)
    if sum(len(v[2]) for v in _GZIP_CACHE.values()) > _GZIP_CACHE_LIMIT:
        _GZIP_CACHE.clear()
    _GZIP_CACHE[key] = (st.st_mtime_ns, st.st_size, compressed)
    return compressed


def etag_matches(header: str, etag: str) -> bool:
    for candidate in header.split(","):
        candidate = candidate.strip()
        if candidate == "*":
            return True
        if candidate.startswith("W/"):
            candidate = candidate[2:]
        if candidate == etag:
            return True
    return False


def safe_static_path(rel: str) -> Path:
    """Maps a URL path to a file under the project root, or 404."""
    parts = [part for part in rel.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise HTTPException(404, "Not found.")
    if parts and parts[0] in BLOCKED_ROOTS:
        raise HTTPException(404, "Not found.")
    # Dotfiles anywhere (.env, .cache/session.key, .build-state.json, …)
    if any(part.startswith(".") for part in parts):
        raise HTTPException(404, "Not found.")
    # The user list with password hashes must never be served.
    if any(part == "users.json" for part in parts):
        raise HTTPException(404, "Not found.")
    target = ROOT / Path(*parts) if parts else ROOT / "index.html"
    try:
        resolved = target.resolve()
    except OSError:
        raise HTTPException(404, "Not found.")
    if resolved != ROOT_REAL and ROOT_REAL not in resolved.parents:
        raise HTTPException(404, "Not found.")
    if not resolved.is_file():
        raise HTTPException(404, "Not found.")
    return resolved


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(app: FastAPI):
    require_users_file()
    app.state.secret = load_secret()
    app.state.publish_lock = asyncio.Lock()
    PENDING.mkdir(parents=True, exist_ok=True)
    yield


app = FastAPI(title="Photo Archive", lifespan=lifespan, docs_url=None, redoc_url=None)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    message = exc.detail if isinstance(exc.detail, str) else "The request failed."
    return JSONResponse({"error": message}, status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(
        {"error": "Invalid request: file and album are required."}, status_code=400
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    log.exception("unexpected error on %s %s", request.method, request.url.path)
    return JSONResponse({"error": "Internal server error."}, status_code=500)


@app.middleware("http")
async def no_store_api(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path.startswith(("/api/", "/uploads/")) and "cache-control" not in response.headers:
        response.headers["Cache-Control"] = "no-store"
    return response


# --- Session ----------------------------------------------------------------


@app.get("/api/session")
async def api_session(request: Request):
    user = session_user(request)
    return {"authenticated": user is not None, "user": user}


@app.post("/api/login")
async def api_login(request: Request):
    try:
        payload = await request.json()
    except (ValueError, json.JSONDecodeError):
        payload = {}
    email = str(payload.get("email", "")).strip() if isinstance(payload, dict) else ""
    password = str(payload.get("password", "")) if isinstance(payload, dict) else ""
    if not email or not password:
        raise HTTPException(400, "Email and password are required.")

    ip = _client_ip(request)
    rate_key = f"{ip}|{users_store.normalize_email(email)}"
    if not rate_ok(rate_key):
        raise HTTPException(429, "Too many login attempts. Try again in a minute.")

    try:
        user = users_store.users_by_email().get(users_store.normalize_email(email))
    except users_store.UsersError as exc:
        raise HTTPException(500, f"Could not read the user list: {exc}")
    stored = user.get("hash", "") if user else users_store.dummy_hash()
    password_ok = users_store.verify_password(password, stored)
    if not user or not password_ok:
        record_failure(rate_key)
        raise HTTPException(401, "Wrong email or password.")

    _FAILURES.pop(rate_key, None)
    user_public = {
        "email": user.get("email", ""),
        "name": user.get("name", ""),
        "role": user.get("role", "admin"),
    }
    response = JSONResponse({"ok": True, "user": user_public})
    response.set_cookie(
        "bb_session",
        make_token(request.app.state.secret, user_public["email"]),
        max_age=SESSION_TTL,
        httponly=True,
        samesite="lax",
        path="/",
        secure=request_is_https(request),
    )
    return response


@app.post("/api/logout")
async def api_logout(request: Request):
    response = JSONResponse({"ok": True})
    response.delete_cookie("bb_session", path="/", samesite="lax")
    return response


# --- Album ---------------------------------------------------------------


@app.get("/api/albums")
async def api_albums(request: Request):
    require_auth(request)
    library = read_json(LIBRARY, {}) or {}
    albums = library.get("albums", []) if isinstance(library, dict) else []
    return [
        {
            "slug": album.get("slug", ""),
            "title": album.get("title", ""),
            "count": int(album.get("count", 0) or 0),
        }
        for album in albums
        if album.get("slug")
    ]


# --- Uploads --------------------------------------------------------


@app.get("/api/uploads")
async def api_list_uploads(request: Request):
    require_auth(request)
    return {"items": [item_from_meta(meta) for meta in list_pending_meta()]}


def _process_image_file(tmp_path: Path, target: Path) -> tuple[str, int, int]:
    """Validates the image, creates a 480 px webp preview and saves the original.

    Called in a worker thread (Pillow is synchronous and can be heavy).
    """
    try:
        with Image.open(tmp_path) as raw:
            fmt = raw.format
            if fmt not in ALLOWED_FORMATS:
                raise HTTPException(415, "Unsupported file type. Use JPEG, PNG, WEBP or TIFF.")
            raw.load()
            image = ImageOps.exif_transpose(raw)
            width, height = image.size
            preview_width = min(PREVIEW_WIDTH, width)
            preview_height = max(1, round(height * preview_width / width))
            preview = image.convert("RGB").resize(
                (preview_width, preview_height), Image.Resampling.LANCZOS
            )
            preview.save(tmp_path.with_name("preview.webp"), "WEBP", quality=80, method=6)
    except HTTPException:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError):
        raise HTTPException(415, "The file is not a valid image.")
    except (OSError, ValueError):
        raise HTTPException(415, "The file is not a valid image.")
    if preview_width < 1 or preview_height < 1:
        raise HTTPException(415, "The image has invalid dimensions.")
    os.replace(tmp_path, target)
    return ALLOWED_FORMATS[fmt], width, height


@app.post("/api/uploads", status_code=201)
async def api_upload(
    request: Request,
    file: UploadFile = File(...),
    album: str = Form(...),
):
    require_auth(request)
    slug = (album or "").strip()
    if not SLUG_RE.match(slug):
        raise HTTPException(400, "Invalid album.")
    if not album_exists(slug):
        raise HTTPException(404, "The album does not exist.")

    original = file.filename or "bilde"
    suffix = Path(original).suffix.lower()
    if suffix in HEIC_SUFFIXES:
        raise HTTPException(415, "HEIC/HEIF is not supported. Export the image as JPEG first.")

    upload_id = secrets.token_hex(8)
    folder = PENDING / upload_id
    folder.mkdir(parents=True, exist_ok=False)
    tmp_path = folder / "file.upload"
    size = 0
    try:
        with tmp_path.open("wb") as handle:
            while True:
                chunk = await file.read(1 << 20)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_UPLOAD:
                    raise HTTPException(413, "The file is larger than 80 MB.")
                handle.write(chunk)
        if size == 0:
            raise HTTPException(400, "The file is empty.")
        target = folder / "file"
        ext, width, height = await asyncio.to_thread(_process_image_file, tmp_path, target)
        final_name = safe_filename(original, ext)
        os.replace(target, folder / f"file{ext}")
        meta = {
            "id": upload_id,
            "album": slug,
            "filename": final_name,
            "size": size,
            "width": width,
            "height": height,
            "uploaded": datetime.now().isoformat(timespec="milliseconds"),
            "title": "",
            "description": "",
            "tags": [],
            "place": "",
        }
        write_json_atomic(folder / "meta.json", meta)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    finally:
        await file.close()

    return JSONResponse({"item": item_from_meta(meta)}, status_code=201)


@app.get("/api/uploads/{upload_id}/preview")
async def api_preview(upload_id: str, request: Request):
    require_auth(request)
    folder = pending_dir(upload_id)
    preview = folder / "preview.webp"
    if not preview.is_file():
        raise HTTPException(404, "Preview not found.")
    data = preview.read_bytes()
    return Response(
        content=data,
        media_type="image/webp",
        headers={"Cache-Control": "private, max-age=60"},
    )


@app.patch("/api/uploads/{upload_id}")
async def api_patch(upload_id: str, request: Request):
    require_auth(request)
    meta = load_meta(upload_id)
    try:
        payload = await request.json()
    except (ValueError, json.JSONDecodeError):
        raise HTTPException(400, "Invalid JSON.")
    if not isinstance(payload, dict):
        raise HTTPException(400, "Invalid request.")

    if "title" in payload:
        meta["title"] = str(payload.get("title") or "")[:300]
    if "description" in payload:
        meta["description"] = str(payload.get("description") or "")[:4000]
    if "place" in payload:
        meta["place"] = str(payload.get("place") or "")[:300]
    if "tags" in payload:
        meta["tags"] = clean_tags(payload.get("tags"))
    if "album" in payload:
        new_album = str(payload.get("album") or "").strip()
        if not SLUG_RE.match(new_album):
            raise HTTPException(400, "Invalid album.")
        if not album_exists(new_album):
            raise HTTPException(404, "The album does not exist.")
        meta["album"] = new_album

    write_json_atomic(pending_dir(upload_id) / "meta.json", meta)
    return {"item": item_from_meta(meta)}


@app.delete("/api/uploads/{upload_id}")
async def api_delete_upload(upload_id: str, request: Request):
    require_auth(request)
    folder = pending_dir(upload_id)
    if not (folder / "meta.json").is_file():
        raise HTTPException(404, "Upload not found.")
    shutil.rmtree(folder, ignore_errors=True)
    return {"ok": True}


# --- Publishing -----------------------------------------------------------


def unique_destination(folder: Path, filename: str) -> Path:
    stem, ext = Path(filename).stem, Path(filename).suffix
    candidate = folder / filename
    counter = 2
    while candidate.exists():
        candidate = folder / f"{stem}-{counter}{ext}"
        counter += 1
    return candidate


def _run_build() -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), "--if-new"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        # Generous: a cold cache (e.g. the first build on a new server) can take
        # several minutes for 2000 images, and publishing must not fail because of it.
        timeout=600,
    )


def _photo_payload(photo: dict) -> dict:
    return {
        "id": photo.get("id", ""),
        "album": photo.get("album", ""),
        "name": photo.get("name", ""),
        "srcs": photo.get("srcs", []),
        "title": photo.get("title", ""),
        "tags": photo.get("tags", []),
        "color": photo.get("color", ""),
        "aspect": photo.get("aspect", 1),
    }


async def _publish_locked(ids: list[str]) -> dict:
    metas = [load_meta(upload_id) for upload_id in ids]  # 404 before anything is moved
    # Validate the original files too, so a missing file does not cause a partial publish.
    for meta in metas:
        source = pending_dir(meta["id"]) / f"file{Path(meta['filename']).suffix}"
        if not source.is_file():
            raise HTTPException(404, "Original file not found in the pending queue.")
    edits: dict[Path, dict] = {}
    moved: list[tuple[dict, Path]] = []

    for meta in metas:
        folder = resolve_album_dir(meta["album"])
        folder.mkdir(parents=True, exist_ok=True)
        source = pending_dir(meta["id"]) / f"file{Path(meta['filename']).suffix}"
        destination = unique_destination(folder, meta["filename"])
        os.replace(source, destination)

        album_file = folder / "album.json"
        data = edits.get(album_file)
        if data is None:
            data = read_json(album_file, {})
            if not isinstance(data, dict):
                data = {}
            if not isinstance(data.get("photos"), dict):
                data["photos"] = {}
            data.setdefault("title", prettify(folder.name))
            edits[album_file] = data
        entry = {
            "title": meta.get("title", ""),
            "description": meta.get("description", ""),
            "tags": meta.get("tags") or [],
            "place": meta.get("place", ""),
        }
        data["photos"][destination.name] = {k: v for k, v in entry.items() if v}
        moved.append((meta, destination))

    for album_file, data in edits.items():
        write_json_atomic(album_file, data)

    build_error = ""
    try:
        proc = await asyncio.to_thread(_run_build)
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
            build_error = "Build failed" + (": " + " | ".join(tail) if tail else ".")
    except subprocess.TimeoutExpired:
        build_error = "The build took too long (over 120 s)."

    for meta, _ in moved:
        shutil.rmtree(pending_dir(meta["id"]), ignore_errors=True)

    if build_error:
        raise HTTPException(500, build_error + " The images are in photos/ and will appear in the next build.")

    library = read_json(LIBRARY, {}) or {}
    photos: list[dict] = []
    for meta, destination in moved:
        found = None
        for album in library.get("albums", []):
            if album.get("slug") != meta["album"]:
                continue
            for photo in album.get("photos", []):
                if photo.get("name") == destination.name:
                    found = photo
                    break
            if found:
                break
        if found is None:
            log.warning("published %s/%s is missing from library.json", meta["album"], destination.name)
            continue
        photos.append(_photo_payload(found))

    return {
        "published": len(moved),
        "photos": photos,
        "total": int(library.get("total", 0) or 0),
    }


@app.post("/api/publish")
async def api_publish(request: Request):
    require_auth(request)
    try:
        payload = await request.json()
    except (ValueError, json.JSONDecodeError):
        raise HTTPException(400, "Invalid JSON.")
    ids = payload.get("ids") if isinstance(payload, dict) else None
    if not isinstance(ids, list) or not ids:
        raise HTTPException(400, "ids must be a list of upload ids.")
    if len(ids) > 500:
        raise HTTPException(400, "Too many images in one publish (max 500).")
    clean_ids: list[str] = []
    for upload_id in ids:
        if not isinstance(upload_id, str) or not ID_RE.match(upload_id):
            raise HTTPException(404, "Unknown upload.")
        if upload_id not in clean_ids:
            clean_ids.append(upload_id)

    async with request.app.state.publish_lock:
        return await _publish_locked(clean_ids)


# --- Library: editing, hiding and deleting --------------------------

NAME_RE = re.compile(r"^[\w\-. ()]{1,180}\.(?:jpe?g|png|webp|tif|tiff)$", re.IGNORECASE)


def _album_folders() -> list[Path]:
    if not PHOTOS.exists():
        return []
    return [
        folder
        for folder in sorted(PHOTOS.iterdir())
        if folder.is_dir() and not folder.name.startswith(".")
    ]


def _album_meta(folder: Path) -> dict:
    data = read_json(folder / "album.json", {}) or {}
    return data if isinstance(data, dict) else {}


def _tech_cache() -> dict:
    data = read_json(TECH_CACHE, {}) or {}
    return data if isinstance(data, dict) else {}


def _save_tech_cache(cache: dict) -> None:
    write_json_atomic(TECH_CACHE, cache)


def _check_photo_name(name: str) -> str:
    if not NAME_RE.match(name) or ".." in name:
        raise HTTPException(404, "Unknown image.")
    return name


def _photo_item(folder: Path, name: str, meta: dict, tech: dict) -> dict:
    slug = slugify(folder.name)
    per = (meta.get("photos", {}) or {}).get(name, {}) or {}
    info = tech.get(f"{slug}/{name}", {}) or {}
    srcs = info.get("srcs") or []
    thumb = srcs[0]["url"] if srcs else f"photos/{folder.name}/{name}"
    full = srcs[-1]["url"] if srcs else thumb
    title = per.get("title") or ""
    return {
        "id": f"{slug}/{info.get('stem') or Path(name).stem}",
        "album": slug,
        "albumTitle": meta.get("title") or prettify(folder.name),
        "name": name,
        "title": title,
        "place": per.get("place", ""),
        "description": per.get("description", ""),
        "tags": per.get("tags") or [],
        "date": per.get("date")
        or (info.get("info", {}) or {}).get("date", "")
        or info.get("added", ""),
        "hidden": bool(per.get("hidden")),
        "w": info.get("w", 0),
        "h": info.get("h", 0),
        "thumb": thumb,
        "full": full,
        "size": info.get("size", 0),
    }


def _library_items(album: str = "", query: str = "", hidden: str = "all") -> list[dict]:
    tech = _tech_cache()
    needle = query.strip().lower()
    items: list[dict] = []
    for folder in _album_folders():
        slug = slugify(folder.name)
        if album and slug != album:
            continue
        meta = _album_meta(folder)
        for path in sorted(folder.iterdir()):
            if not path.is_file() or path.suffix.lower() not in EXTS:
                continue
            item = _photo_item(folder, path.name, meta, tech)
            if hidden == "only" and not item["hidden"]:
                continue
            if hidden == "visible" and item["hidden"]:
                continue
            if needle:
                haystack = " ".join(
                    [
                        item["name"],
                        item["title"],
                        item["place"],
                        " ".join(item["tags"] if isinstance(item["tags"], list) else []),
                        item["albumTitle"],
                    ]
                ).lower()
                if needle not in haystack:
                    continue
            items.append(item)
    items.sort(key=lambda p: (p["date"] or "", p["name"]), reverse=True)
    return items


async def _rebuild_or_500() -> None:
    """Rebuilds the archive. Called after every change in photos/."""
    try:
        proc = await asyncio.to_thread(_run_build)
    except subprocess.TimeoutExpired:
        raise HTTPException(500, "The build took too long. The change is stored in album.json.")
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
        raise HTTPException(500, "Build failed" + (": " + " | ".join(tail) if tail else "."))


@app.get("/api/library")
async def api_library(request: Request, album: str = "", q: str = "", hidden: str = "all"):
    require_auth(request)
    if album and not SLUG_RE.match(album):
        raise HTTPException(400, "Invalid album.")
    if hidden not in {"all", "only", "visible"}:
        hidden = "all"
    items = _library_items(album, q, hidden)
    total = len(_library_items()) if album else len(items)
    albums = []
    for folder in _album_folders():
        meta = _album_meta(folder)
        albums.append(
            {
                "slug": slugify(folder.name),
                "title": meta.get("title") or prettify(folder.name),
            }
        )
    return {"items": items, "albums": albums, "total": total, "matched": len(items)}


@app.patch("/api/library/{album}/{name}")
async def api_library_patch(album: str, name: str, request: Request):
    require_auth(request)
    if not SLUG_RE.match(album):
        raise HTTPException(400, "Invalid album.")
    _check_photo_name(name)
    folder = resolve_album_dir(album)
    source = folder / name
    if not source.is_file():
        raise HTTPException(404, "Image not found.")

    try:
        payload = await request.json()
    except (ValueError, json.JSONDecodeError):
        raise HTTPException(400, "Invalid JSON.")
    if not isinstance(payload, dict):
        raise HTTPException(400, "Invalid request.")

    async with request.app.state.publish_lock:
        meta = _album_meta(folder)
        photos = meta.get("photos")
        if not isinstance(photos, dict):
            photos = {}
            meta["photos"] = photos
        entry = dict(photos.get(name) or {})

        if "title" in payload:
            entry["title"] = str(payload.get("title") or "").strip()[:300]
        if "place" in payload:
            entry["place"] = str(payload.get("place") or "").strip()[:300]
        if "description" in payload:
            entry["description"] = str(payload.get("description") or "").strip()[:4000]
        if "tags" in payload:
            entry["tags"] = clean_tags(payload.get("tags"))
        if "date" in payload:
            value = str(payload.get("date") or "").strip()[:32]
            if value:
                entry["date"] = value
            else:
                entry.pop("date", None)

        photos[name] = {k: v for k, v in entry.items() if v not in ("", [], None)}
        if not photos[name]:
            photos.pop(name, None)
        write_json_atomic(folder / "album.json", meta)
        await _rebuild_or_500()

    return {"item": _photo_item(folder, name, _album_meta(folder), _tech_cache())}


@app.post("/api/library/{album}/{name}/hidden")
async def api_library_hidden(album: str, name: str, request: Request):
    require_auth(request)
    if not SLUG_RE.match(album):
        raise HTTPException(400, "Invalid album.")
    _check_photo_name(name)
    folder = resolve_album_dir(album)
    if not (folder / name).is_file():
        raise HTTPException(404, "Image not found.")

    try:
        payload = await request.json()
    except (ValueError, json.JSONDecodeError):
        raise HTTPException(400, "Invalid JSON.")
    wanted = bool(payload.get("hidden")) if isinstance(payload, dict) else True

    async with request.app.state.publish_lock:
        meta = _album_meta(folder)
        photos = meta.get("photos")
        if not isinstance(photos, dict):
            photos = {}
            meta["photos"] = photos
        entry = dict(photos.get(name) or {})
        if wanted:
            entry["hidden"] = True
        else:
            entry.pop("hidden", None)
        if entry:
            photos[name] = {k: v for k, v in entry.items() if v not in ("", [], None)}
        write_json_atomic(folder / "album.json", meta)
        await _rebuild_or_500()

    return {"item": _photo_item(folder, name, _album_meta(folder), _tech_cache())}


@app.delete("/api/library/{album}/{name}")
async def api_library_delete(album: str, name: str, request: Request):
    require_auth(request)
    if not SLUG_RE.match(album):
        raise HTTPException(400, "Invalid album.")
    _check_photo_name(name)
    folder = resolve_album_dir(album)
    source = folder / name
    if not source.is_file():
        raise HTTPException(404, "Image not found.")

    async with request.app.state.publish_lock:
        tech = _tech_cache()
        key = f"{album}/{name}"
        stem = (tech.get(key) or {}).get("stem") or Path(name).stem

        trash_dir = PHOTOS / ".trash" / folder.name
        trash_dir.mkdir(parents=True, exist_ok=True)
        destination = unique_destination(trash_dir, name)
        os.replace(source, destination)

        meta = _album_meta(folder)
        photos = meta.get("photos")
        if isinstance(photos, dict):
            photos.pop(name, None)
            write_json_atomic(folder / "album.json", meta)

        # Remove the webp copies and the cache entry, otherwise the next build
        # would detect missing files and regenerate the whole archive.
        for derivative in (MEDIA / album).glob(f"{stem}-*.webp"):
            derivative.unlink(missing_ok=True)
        if key in tech:
            tech.pop(key, None)
            _save_tech_cache(tech)

        await _rebuild_or_500()

    return {
        "ok": True,
        "trashed": destination.relative_to(ROOT).as_posix(),
    }


# --- Health ---------------------------------------------------------------


@app.get("/api/health")
async def api_health():
    library = read_json(LIBRARY, {}) or {}
    pending = len(list_pending_meta())
    return {
        "ok": True,
        "pending": pending,
        "total": int(library.get("total", 0) or 0) if isinstance(library, dict) else 0,
    }


# --- Static serving ----------------------------------------------------


@app.api_route("/{full_path:path}", methods=["GET", "HEAD"])
async def static_site(full_path: str, request: Request):
    rel = full_path.strip("/")
    if not rel:
        rel = "index.html"
    elif rel == "admin":
        rel = "admin.html"
    parts = [part for part in rel.split("/") if part not in ("", ".")]
    if parts and parts[0] == "api":
        raise HTTPException(404, "Unknown endpoint.")

    path = safe_static_path(rel)
    st = path.stat()
    if not stat.S_ISREG(st.st_mode):
        raise HTTPException(404, "Not found.")

    mime = content_type_for(path)
    base_mime = mime.split(";")[0].strip()
    wants_gzip = base_mime in GZIP_TYPES and "gzip" in request.headers.get("accept-encoding", "").lower()
    etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}' + ('-gz"' if wants_gzip else '"')

    headers = {
        "ETag": etag,
        "Cache-Control": cache_control_for(rel),
        "X-Content-Type-Options": "nosniff",
    }
    if base_mime in GZIP_TYPES:
        headers["Vary"] = "Accept-Encoding"

    if_none_match = request.headers.get("if-none-match")
    if if_none_match and etag_matches(if_none_match, etag):
        return Response(status_code=304, headers=headers)

    is_head = request.method == "HEAD"
    if wants_gzip:
        body = gzip_bytes(path, st)
        headers["Content-Encoding"] = "gzip"
        content_length = len(body)
    else:
        body = b"" if is_head else path.read_bytes()
        content_length = st.st_size

    response = Response(content=body, media_type=mime, headers=headers)
    if is_head:
        response.body = b""
        response.headers["Content-Length"] = str(content_length)
    return response
