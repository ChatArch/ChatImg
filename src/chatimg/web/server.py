"""Public ChatImg host with optional ChatLogin history."""
from __future__ import annotations

import base64
import contextlib
from collections import OrderedDict, deque
from datetime import datetime, timezone
import hashlib
import io
import json
from importlib import resources
import logging
import os
from pathlib import Path
import re
import secrets
import stat
import threading
import time
from typing import Any, Callable
from urllib.parse import urlsplit

import requests
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from requests.auth import HTTPDigestAuth
from starlette.concurrency import run_in_threadpool

from chatimg import __version__
from chatimg.image import studio
from fastapi.exceptions import RequestValidationError
from .auth import COOKIE, ImageAuth, login_asset
from .channels import ChannelStore, ResolvedOpenAIChannel
from .settings import ImageSettings, is_loopback_host
from .history import ImageHistory
from .state import StateError, WebState

MAX_PROMPT_CHARS = 1800
RATE_WINDOW_SECONDS = 300
RATE_LIMIT = 12
GENERATION_RATE_MAX_CLIENTS = 1024
MAX_SHARE_BYTES = 20 * 1024 * 1024
SHARE_RATE_WINDOW_SECONDS = 300
SHARE_RATE_LIMIT = 10
SHARE_RATE_MAX_CLIENTS = 1024
SHARE_TIMEOUT = (5, 20)
FILENAME_RE = re.compile(r"^\d{8}T\d{6}Z-(?:[0-9a-f]{10}|[0-9a-f]{32})\.png$")
MAX_BODY = 2_000_000
LOGGER = logging.getLogger(__name__)


class GenerateRequest(BaseModel):
    model_config = {"extra": "forbid"}
    reference: str | None = Field(None, min_length=1, max_length=2_796_204)
    prompt: str = Field(..., min_length=1, max_length=MAX_PROMPT_CHARS)
    model: str = Field("gpt-image-2-low", pattern=r"^[a-zA-Z0-9_.:-]{1,100}$")
    size: str = Field("1024x1024", pattern=r"^[0-9]{1,5}[x:][0-9]{1,5}$")
    quality: str | None = Field(None, pattern=r"^(low|medium|high|auto)$")
    channel_id: str | None = Field(None, pattern=r"^[a-z0-9][a-z0-9._-]{0,47}$")


class ShareRequest(BaseModel):
    filename: str = Field(..., pattern=r"^\d{8}T\d{6}Z-(?:[0-9a-f]{10}|[0-9a-f]{32})\.png$")


def _error(code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message}}


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _same_origin(request: Request, config: ImageSettings) -> None:
    origins = request.headers.getlist("origin")
    origin = origins[0] if len(origins) == 1 else None
    if len(origins) > 1 or (origin and origin.rstrip("/") not in config.allowed_origins):
        raise StateError("bad_origin", "拒绝跨站写入请求", 403)
    if request.headers.get("sec-fetch-site", "").strip().lower() == "cross-site":
        raise StateError("bad_origin", "拒绝跨站写入请求", 403)


def _split_image_preset(model: str, quality: str | None) -> tuple[str, str]:
    suffix = model.rsplit("-", 1)[-1]
    return model, quality or suffix


def _validate_filename(filename: str) -> None:
    if not FILENAME_RE.fullmatch(filename):
        raise HTTPException(status_code=404, detail="图片不存在。")


def _image_metadata(path: Path) -> dict[str, Any]:
    from PIL import Image

    data = path.read_bytes()
    with Image.open(path) as image:
        width, height = image.size
        fmt = image.format
        image.verify()
    if fmt != "PNG":
        raise RuntimeError("Generated file is not a PNG image")
    with Image.open(path) as image:
        image.load()
    digest = hashlib.sha256(data).hexdigest()
    return {"bytes": len(data), "width": width, "height": height, "sha256_12": digest[:12], "sha256": digest}


def _safe_image_bytes(path: Path, filename: str) -> tuple[bytes, dict[str, Any]]:
    _validate_filename(filename)
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path / filename, flags)
    except (FileNotFoundError, NotADirectoryError, OSError):
        raise HTTPException(status_code=404, detail="图片不存在。") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SHARE_BYTES:
            raise HTTPException(status_code=404 if not stat.S_ISREG(info.st_mode) else 413, detail="图片不存在。")
        chunks: list[bytes] = []
        remaining = MAX_SHARE_BYTES + 1
        while remaining:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
    finally:
        os.close(fd)
    if len(data) > MAX_SHARE_BYTES:
        raise HTTPException(status_code=413, detail="图片超过 20 MiB，无法分享。")
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as image:
            width, height = image.size
            if image.format != "PNG":
                raise ValueError("not png")
            image.verify()
        with Image.open(io.BytesIO(data)) as image:
            image.load()
    except Exception:
        raise HTTPException(status_code=400, detail="图片文件无效，无法分享。") from None
    digest = hashlib.sha256(data).hexdigest()
    return data, {"bytes": len(data), "width": width, "height": height, "sha256": digest, "sha256_12": digest[:12]}


def _redacted_error(_exc: Exception) -> str:
    return "图片生成失败，请稍后手动重试。"


def _make_generator_factory(config: ImageSettings):
    def factory(image_model: str):
        from chatimg.image import create_generator

        return create_generator(
            config.provider,
            profile=config.profile if config.allow_guest else os.getenv("CHATIMG_OPENAI_PROFILE") or None,
            api_mode=config.openai_api_mode or None,
            image_model=image_model,
            timeout_seconds=300,
        )

    return factory


def _share_config() -> tuple[str, str, str]:
    try:
        from chatshare.config import merged_chatshare_environ

        values = merged_chatshare_environ()
        base = values.get("CHATSHARE_DUFS_BASE_URL", "").strip()
        username = values.get("CHATSHARE_DUFS_USERNAME", "")
        password = values.get("CHATSHARE_DUFS_PASSWORD", "")
        parsed = urlsplit(base)
        _ = parsed.port
        valid = (
            parsed.scheme == "https" and bool(parsed.hostname)
            and parsed.username is None and parsed.password is None
            and not parsed.query and not parsed.fragment
            and bool(username) and bool(password)
        )
    except Exception:
        valid = False
    if not valid:
        raise HTTPException(status_code=503, detail="分享服务配置暂不可用。")
    return base.rstrip("/"), username, password


def _read_public_png(session: requests.Session, url: str) -> tuple[int, bytes | None]:
    response = None
    try:
        response = session.request("GET", url, stream=True, timeout=SHARE_TIMEOUT, allow_redirects=False)
        if response.status_code == 404:
            return 404, None
        if response.status_code != 200:
            return response.status_code, None
        if response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "image/png":
            raise HTTPException(status_code=502, detail="分享服务返回的图片类型无效。")
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_content(chunk_size=65536):
            if not chunk:
                continue
            total += len(chunk)
            if total > MAX_SHARE_BYTES:
                raise HTTPException(status_code=502, detail="分享服务返回的图片过大。")
            chunks.append(chunk)
        return 200, b"".join(chunks)
    finally:
        if response is not None:
            response.close()


def create_app(
    config: ImageSettings,
    *,
    generator_factory: Callable[[str], Any] | None = None,
    credential_backend: Callable[[str, str], Any] | None = None,
    login_ui=None,
) -> FastAPI:
    if not config.auth_required and not is_loopback_host(config.host):
        raise ValueError("免登录调试模式仅允许绑定 IPv4/IPv6 回环地址")
    if not config.auth_required:
        public_host = urlsplit(config.public_url).hostname
        if urlsplit(config.public_url).scheme != "http" or not public_host or not is_loopback_host(public_host):
            raise ValueError("免登录调试模式的用户入口必须是 HTTP 回环地址")
    studio.load_profile()
    app = FastAPI(title="ChatImg", docs_url=None, redoc_url=None, openapi_url=None)
    config.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    history = ImageHistory(config.data_dir / "history.sqlite3")
    web_state = WebState(config.data_dir / "web.sqlite3", config.session_ttl)
    auth = ImageAuth.create(config, login_ui=login_ui, credential_backend=credential_backend)
    channel_store = ChannelStore(config)
    make_generator = generator_factory or _make_generator_factory(config)
    legacy_mode = config.openai_api_mode or "images"
    legacy_available = False
    if generator_factory is not None:
        try:
            actual_mode = getattr(make_generator("gpt-image-2-low"), "api_mode", None)
            legacy_available = True
            if actual_mode:
                legacy_mode = actual_mode
        except (ValueError, FileNotFoundError):
            legacy_available = False
    submission_limit = max(0, int(os.environ.get("CHATIMG_STUDIO_LIMIT", "12")))
    slots = threading.BoundedSemaphore(2)

    def _use_legacy_factory() -> bool:
        return generator_factory is not None and not channel_store.is_managed()

    def _resolve_public_channel() -> ResolvedOpenAIChannel | None:
        if _use_legacy_factory():
            return None
        channels_list, _, guest_id, managed, _ = channel_store.snapshot()
        if not managed:
            ch = channels_list[0] if channels_list else None
            return ch if (ch and ch.enabled and ch.configured) else None
        if not guest_id:
            return None
        return next(
            (ch for ch in channels_list if ch.id == guest_id and ch.enabled and ch.allow_guest and ch.configured),
            None,
        )

    def _build_catalog(api_mode: str, gpt_configured: bool) -> list[dict[str, Any]]:
        choices = studio.catalog(api_mode)
        ext_list, _, _ = channel_store.extension_states()
        ext_by_model: dict[str, bool] = {}
        for ext in ext_list:
            for model_id in ext["models"]:
                ext_by_model[model_id] = bool(ext["configured"])
        for spec in choices:
            if spec["id"].startswith(studio.OPENAI):
                spec["configured"] = gpt_configured
            elif spec["id"] in ext_by_model:
                spec["configured"] = ext_by_model[spec["id"]]
        return choices

    def _make_channel_generator(channel: ResolvedOpenAIChannel | None, image_model: str):
        if channel is None or (generator_factory is not None and not channel.managed):
            return make_generator(image_model)
        from chatimg.image.openai_compatible import OpenAICompatibleImageGenerator

        return OpenAICompatibleImageGenerator(
            api_key=channel.api_key,
            api_base=channel.api_base,
            image_model=image_model,
            timeout_seconds=300,
            api_mode=channel.api_mode,
            host_model=channel.host_model or None,
        )

    def check_private(request: Request, name: str) -> None:
        _validate_filename(name)
        # Preserve the older link contract. New signed-in results use private names.
        if len(name.split("-")[1].split(".")[0]) == 32:
            owner = auth.require_read(request.cookies.get(COOKIE))
            if not history.owns(owner, name):
                raise HTTPException(status_code=404, detail="图片不存在")

    requests_by_ip: OrderedDict[str, deque[float]] = OrderedDict()
    shares_by_ip: OrderedDict[str, deque[float]] = OrderedDict()
    generation_rate_lock = threading.Lock()
    share_rate_lock = threading.Lock()
    share_inflight = threading.BoundedSemaphore(2)
    publication_lock = threading.Lock()
    app.state.config, app.state.history, app.state.image_auth = config, history, auth
    app.state.channel_store = channel_store
    app.state.generation_rate_buckets = requests_by_ip

    @app.middleware("http")
    async def security(request: Request, next_handler):
        if request.headers.get("authorization"):
            response = JSONResponse(_error("bad_auth", "不支持的鉴权头"), status_code=401)
        elif request.method not in {"GET", "HEAD", "OPTIONS"}:
            try:
                _same_origin(request, config)
            except StateError as exc:
                response = JSONResponse(_error(exc.code, exc.message), status_code=exc.status)
            else:
                if request.url.path.endswith("/api/generate"):
                    # Reject unbounded uploads before the framework decodes JSON.
                    length = request.headers.get("content-length", "")
                    if not length.isdigit() or len(length) > 8 or int(length) > 3_000_000:
                        return JSONResponse(_error("bad_size", "参考图最大 2 MiB。"), status_code=413)
                response = await next_handler(request)
        else:
            response = await next_handler(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "font-src 'self' data:; img-src 'self' data: https:; connect-src 'self'; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        return response

    async def known_error(_request: Request, exc):
        return JSONResponse(_error(exc.code, exc.message), status_code=exc.status)

    app.add_exception_handler(StateError, known_error)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(_request, _exc):
        return JSONResponse(_error("bad_request", "请检查提示词、画幅和图片大小。"), status_code=422)

    @app.exception_handler(HTTPException)
    async def http_error(_request, exc):
        message = exc.detail if isinstance(exc.detail, str) else "请求无法完成"
        return JSONResponse({"ok": False, "error": message}, status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def unexpected_error(_request, exc):
        LOGGER.error("Image request failed: %s", type(exc).__name__)
        return JSONResponse(_error("internal_error", "请求未完成，请稍后手动重试"), status_code=500)

    def check_rate_limit(ip: str) -> None:
        now = time.time()
        with generation_rate_lock:
            for known_ip, known_bucket in list(requests_by_ip.items()):
                while known_bucket and now - known_bucket[0] > RATE_WINDOW_SECONDS:
                    known_bucket.popleft()
                if not known_bucket:
                    del requests_by_ip[known_ip]
            bucket = requests_by_ip.get(ip)
            if bucket is None:
                if len(requests_by_ip) >= GENERATION_RATE_MAX_CLIENTS:
                    raise StateError("rate_limited", "当前生图请求客户端过多，请稍后再试", 429)
                bucket = deque()
                requests_by_ip[ip] = bucket
            else:
                requests_by_ip.move_to_end(ip)
            if len(bucket) >= RATE_LIMIT:
                raise StateError("rate_limited", "生图请求过多，请稍后再试", 429)
            bucket.append(now)

    def check_share_rate_limit(ip: str) -> None:
        now = time.time()
        with share_rate_lock:
            for known_ip, known_bucket in list(shares_by_ip.items()):
                while known_bucket and now - known_bucket[0] > SHARE_RATE_WINDOW_SECONDS:
                    known_bucket.popleft()
                if not known_bucket:
                    del shares_by_ip[known_ip]
            bucket = shares_by_ip.get(ip)
            if bucket is None:
                if len(shares_by_ip) >= SHARE_RATE_MAX_CLIENTS:
                    shares_by_ip.popitem(last=False)
                bucket = deque()
                shares_by_ip[ip] = bucket
            else:
                shares_by_ip.move_to_end(ip)
            if len(bucket) >= SHARE_RATE_LIMIT:
                raise StateError("share_rate_limited", "分享请求过多，请稍后重试。", 429)
            bucket.append(now)

    async def require_user(request: Request) -> str:
        return auth.require_read(request.cookies.get(COOKIE))

    def require_admin_read(request: Request) -> str:
        owner = auth.require_read(request.cookies.get(COOKIE))
        if owner != config.admin_email:
            raise StateError("access", "渠道管理仅限工作台管理员", 403)
        return owner

    def require_admin_write(request: Request) -> str:
        owner = auth.require_write(request.cookies.get(COOKIE), request.headers.get("x-csrf-token"))
        if owner != config.admin_email:
            raise StateError("access", "渠道管理仅限工作台管理员", 403)
        return owner

    async def read_admin_payload(request: Request) -> dict[str, Any]:
        body = await request.body()
        if len(body) > 65536:
            raise StateError("body_too_large", "请求内容过大", 413)
        if not body:
            return {}
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise StateError("bad_json", "请求体必须是有效的 JSON 对象", 400) from None
        if not isinstance(payload, dict):
            raise StateError("bad_json", "请求体必须是有效的 JSON 对象", 400)
        return payload

    async def read_login_payload(request: Request) -> dict[str, Any]:
        body = await request.body()
        if len(body) > MAX_BODY:
            raise StateError("body_too_large", "请求内容过大", 413)
        if not body:
            return {}
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise StateError("bad_json", "登录请求必须是 JSON 对象", 400) from None
        if not isinstance(payload, dict):
            raise StateError("bad_json", "登录请求必须是 JSON 对象", 400)
        return payload

    @app.get("/health")
    def health():
        return {"ok": True, "service": "chatimage", "version": __version__}

    @app.get("/healthz", response_class=PlainTextResponse)
    def healthz() -> str:
        return "ok\n"

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        html = resources.files("chatimg.web").joinpath("static", "index.html").read_text(encoding="utf-8")
        return HTMLResponse(html)

    assets = Path(str(resources.files("chatimg.web").joinpath("static")))
    app.mount("/assets", StaticFiles(directory=assets, check_dir=False), name="image-assets")

    @app.get("/login")
    def login_page(request: Request, next: str | None = None):
        return auth.login_page(request, next)

    @app.get("/login/assets/{name}")
    def shared_login_asset(name: str):
        return login_asset(name)

    @app.get("/login/session")
    def login_session(request: Request):
        current = auth.session_payload(request.cookies.get(COOKIE))
        return current if current is not None else {"authenticated": False}

    @app.post("/api/login")
    async def login(request: Request):
        client_id = request.client.host if request.client else "unknown"
        if not web_state.login_allowed(client_id):
            raise StateError("rate_limited", "登录尝试过多，请五分钟后再试", 429)
        payload = await read_login_payload(request)
        root = request.scope.get("root_path", "").rstrip("/")
        try:
            body, token = auth.login(payload, request.cookies.get(COOKIE), request.headers.get("x-csrf-token"),
                                     default_next=f"{root}/")
        except StateError as exc:
            if exc.code == "bad_login":
                web_state.login_failure(client_id)
            raise
        web_state.clear_login_failures(client_id)
        response = JSONResponse(body)
        response.set_cookie(COOKIE, token, httponly=True, secure=config.secure_cookie,
                            samesite="lax", max_age=config.session_ttl, path="/")
        return response

    @app.post("/api/guest/reset")
    async def guest_reset(request: Request):
        auth.reset_invalid_guest(request.cookies.get(COOKIE))
        root = request.scope.get("root_path", "").rstrip("/")
        response = JSONResponse({"ok": True, "authenticated": False, "next": f"{root}/"})
        response.delete_cookie(COOKIE, path="/", secure=config.secure_cookie, httponly=True, samesite="lax")
        return response

    @app.get("/api/session")
    async def session(request: Request, owner=Depends(require_user)):
        current = auth.session_payload(request.cookies.get(COOKIE))
        return {"authenticated": True, "email": owner, "csrf_token": current["csrf_token"]}

    @app.post("/api/logout")
    async def logout(request: Request):
        auth.logout(request.cookies.get(COOKIE), request.headers.get("x-csrf-token"))
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE, path="/", secure=config.secure_cookie, httponly=True, samesite="lax")
        return response

    @app.get("/api/capabilities")
    def capabilities(request: Request):
        user = auth.session_payload(request.cookies.get(COOKIE))
        admin = bool(user and user["email"] == config.admin_email)
        links = {}
        for key in ("VIDEO", "VOICE"):
            value = os.environ.get(f"CHATIMG_{key}_URL", "")
            if value.startswith("https://") and "@" not in value and "?" not in value:
                links[key.lower()] = value

        if _use_legacy_factory():
            active_mode = legacy_mode
            gpt_available = legacy_available
            admin_channels = None
            default_channel_id = ""
            guest_channel_id = ""
        elif admin:
            channels_list, default_id, guest_id, _, _ = channel_store.snapshot()
            default_ch = channel_store.default_openai_channel()
            active_mode = default_ch.api_mode if default_ch else (config.openai_api_mode or "images")
            gpt_available = bool(default_ch and default_ch.configured)
            admin_channels = [ch.to_admin_dict(default_id=default_id, guest_id=guest_id) for ch in channels_list]
            default_channel_id = default_ch.id if default_ch else ""
            guest_channel_id = guest_id
        else:
            public_ch = _resolve_public_channel()
            active_mode = public_ch.api_mode if public_ch else (config.openai_api_mode or "responses")
            gpt_available = bool(public_ch and public_ch.configured)
            admin_channels = None
            default_channel_id = ""
            guest_channel_id = ""

        choices = _build_catalog(active_mode, gpt_available)
        body: dict[str, Any] = {
            "ok": True, "provider": config.provider, "api_mode": active_mode,
            "models": [s["id"] for s in choices if s["configured"]],
            "sizes": choices[0]["sizes"], "channels": choices, "links": links,
            "allow_guest": config.allow_guest, "admin": admin, "extended_limit": submission_limit,
            "modes": {
                "text_to_image": True,
                "image_text_to_text": False,
                "image_text_to_image": admin and submission_limit > 0,
                "multi_image_text_to_image": False,
                "images_edits_endpoint": active_mode == "images" and admin and submission_limit > 0,
                "images_variations_endpoint": False,
            },
        }
        if admin:
            body["openai_channels"] = admin_channels if admin_channels is not None else []
            body["default_channel_id"] = default_channel_id
            body["guest_channel_id"] = guest_channel_id
        return body

    @app.get("/api/admin/channels")
    def admin_list_channels(request: Request):
        require_admin_read(request)
        return channel_store.admin_payload()

    @app.post("/api/admin/channels", status_code=201)
    async def admin_create_channel(request: Request):
        require_admin_write(request)
        payload = await read_admin_payload(request)
        created_id = channel_store.create_openai_channel(payload)
        data = channel_store.admin_payload()
        data["created_id"] = created_id
        return JSONResponse(data, status_code=201)

    @app.put("/api/admin/channels/{channel_id}")
    async def admin_update_channel(channel_id: str, request: Request):
        require_admin_write(request)
        payload = await read_admin_payload(request)
        channel_store.update_openai_channel(channel_id, payload)
        return channel_store.admin_payload()

    @app.delete("/api/admin/channels/{channel_id}")
    async def admin_delete_channel(channel_id: str, request: Request):
        require_admin_write(request)
        channel_store.delete_openai_channel(channel_id)
        return channel_store.admin_payload()

    @app.post("/api/admin/channels/{channel_id}/select")
    async def admin_select_channel(channel_id: str, request: Request):
        require_admin_write(request)
        payload = await read_admin_payload(request)
        role = str(payload.get("role") or "default").strip()
        channel_store.select_role(channel_id, role)
        return channel_store.admin_payload()

    @app.post("/api/admin/channels/guest-default")
    async def admin_set_guest_default(request: Request):
        require_admin_write(request)
        payload = await read_admin_payload(request)
        target = str(payload.get("channel_id") or "").strip()
        channel_store.select_role(target, "guest")
        return channel_store.admin_payload()

    @app.post("/api/admin/channels/{channel_id}/probe")
    async def admin_probe_channel(channel_id: str, request: Request):
        require_admin_write(request)
        return await run_in_threadpool(channel_store.probe_openai_channel, channel_id)

    @app.put("/api/admin/extensions/{ext_id}")
    async def admin_update_extension(ext_id: str, request: Request):
        require_admin_write(request)
        payload = await read_admin_payload(request)
        channel_store.update_extension(ext_id, payload)
        return channel_store.admin_payload()

    @app.post("/api/generate")
    async def generate_image(payload: GenerateRequest, request: Request):
        prompt = payload.prompt.strip()
        if not prompt:
            raise StateError("bad_prompt", "请填写提示词")
        model = payload.model
        gpt = model.startswith(studio.OPENAI)
        explicit_channel = payload.channel_id is not None
        extended = not gpt or payload.reference is not None
        must_sign_in = extended or explicit_channel or not config.allow_guest
        identify = auth.require_write if must_sign_in else auth.optional_write_owner
        owner = identify(request.cookies.get(COOKIE), request.headers.get("x-csrf-token"))
        is_admin = bool(owner == config.admin_email)
        if explicit_channel and not is_admin:
            raise StateError("access", "手动选择生图渠道仅限工作台管理员", 403)
        if explicit_channel and not gpt:
            raise StateError("bad_channel", "仅 GPT 图像模型支持指定上游渠道", 400)
        if extended and not is_admin:
            raise StateError("access", "扩展通道和参考图需要工作台管理员权限", 403)

        selected_channel: ResolvedOpenAIChannel | None = None
        if gpt:
            if _use_legacy_factory():
                active_mode = legacy_mode
                gpt_configured = legacy_available
            elif explicit_channel:
                selected_channel = channel_store.get_channel(payload.channel_id or "")
                if selected_channel is None:
                    raise StateError("bad_channel", "未找到指定的生图渠道", 400)
                if not selected_channel.enabled:
                    raise StateError("channel_disabled", "所选生图渠道已停用", 400)
                if not selected_channel.configured:
                    raise StateError("channel_unconfigured", "所选生图渠道配置不完整", 400)
                active_mode = selected_channel.api_mode
                gpt_configured = True
            elif is_admin:
                selected_channel = channel_store.default_openai_channel()
                if selected_channel is None:
                    raise StateError("channel_unavailable", "当前没有已启用的 GPT 生图渠道，请先在渠道管理中配置", 503)
                active_mode = selected_channel.api_mode
                gpt_configured = selected_channel.configured
            else:
                selected_channel = _resolve_public_channel()
                if selected_channel is None:
                    raise StateError("channel_unavailable", "当前未启用访客默认生图渠道，请登录后使用", 503)
                active_mode = selected_channel.api_mode
                gpt_configured = selected_channel.configured
        else:
            active_mode = legacy_mode if _use_legacy_factory() else (config.openai_api_mode or "images")
            gpt_configured = True

        choices = _build_catalog(active_mode, gpt_configured)
        spec = next((item for item in choices if item["id"] == model), None)
        if spec is None:
            raise StateError("bad_model", "未知模型或当前渠道不支持此质量档位")
        quality = _split_image_preset(model, payload.quality)[1] if gpt else "default"
        if gpt and active_mode == "responses" and quality not in ("low", "medium"):
            raise StateError("bad_quality", "当前通道不支持此质量")
        ext_override_key: str | None = None
        if not gpt:
            ext_enabled, ext_override_key = channel_store.extension_override_key_for_model(model)
            if not ext_enabled:
                raise StateError("channel_disabled", "该扩展图像通道已停用", 400)
        check_rate_limit(_client_ip(request))
        started = time.monotonic()

        def work():
            reference = None
            if payload.reference:
                try:
                    data = base64.b64decode(payload.reference, validate=True)
                    reference = studio.png(data, source=True)
                except ValueError:
                    raise StateError("bad_image", "请上传 2 MiB 以内的 PNG、JPEG 或 WebP 静态图片") from None
            try:
                studio.check(spec, payload.size, reference)
            except ValueError as exc:
                raise StateError("invalid_option", str(exc)) from None
            if extended:
                web_state.consume(owner, submission_limit)
            if gpt:
                kwargs = {"reference": reference} if reference else {}
                data = _make_channel_generator(selected_channel, model).generate(
                    prompt, size=payload.size, quality=quality, **kwargs
                )
            else:
                if ext_override_key is None:
                    data = studio.generate(model, prompt, payload.size, reference)
                else:
                    data = studio.generate(model, prompt, payload.size, reference, api_key=ext_override_key)
            return studio.png(data)

        if not slots.acquire(blocking=False):
            raise StateError("busy", "生成通道忙，请稍后手动重试。", 429)
        try:
            image_bytes = await run_in_threadpool(work)
        except StateError:
            raise
        except Exception as exc:
            raise StateError("generation_failed", _redacted_error(exc), 502) from None
        finally:
            slots.release()
        filename = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(16 if owner else 5)}.png"
        try:
            config.generated_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            output = config.generated_dir / filename
            with output.open("xb") as stream:
                stream.write(image_bytes)
            meta = await run_in_threadpool(_image_metadata, output)
        except Exception as exc:
            with contextlib.suppress(Exception):
                (config.generated_dir / filename).unlink(missing_ok=True)
            raise StateError("storage_failed", "图片已生成但保存失败；请不要自动重试", 500) from exc
        root = request.scope.get("root_path", "").rstrip("/")
        image_url = f"{root}/generated/{filename}" if root else f"/generated/{filename}"
        result = {
            "ok": True,
            "image_url": image_url,
            "filename": filename,
            "bytes": meta["bytes"],
            "width": meta["width"],
            "height": meta["height"],
            "sha256_12": meta["sha256_12"],
            "model": model,
            "quality": quality,
            "size_requested": payload.size,
            "elapsed_sec": round(time.monotonic() - started, 2),
        }
        if is_admin and selected_channel is not None:
            result["channel_id"] = selected_channel.id
            result["channel_label"] = selected_channel.label
        if owner is not None:
            history.add(
                owner=owner, prompt=prompt, model=model, size=payload.size, quality=quality,
                filename=filename, image_url=result["image_url"], meta=meta,
                channel_id=selected_channel.id if (is_admin and selected_channel is not None) else None,
                channel_label=selected_channel.label if (is_admin and selected_channel is not None) else None,
            )
        return result

    @app.get("/generated/{filename}")
    def generated(filename: str, request: Request):
        check_private(request, filename)
        for directory in [config.generated_dir, config.legacy_generated_dir]:
            if directory is None:
                continue
            path = directory / filename
            try:
                info = path.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode) or path.is_symlink():
                break
            return FileResponse(path, media_type="image/png")
        raise HTTPException(status_code=404, detail="Not found")

    @app.get("/api/images/{filename}")
    def image_details(filename: str, request: Request):
        check_private(request, filename)
        for directory in [config.generated_dir, config.legacy_generated_dir]:
            if directory is None:
                continue
            try:
                _data, meta = _safe_image_bytes(directory, filename)
            except HTTPException as exc:
                if exc.status_code == 404:
                    continue
                raise
            root = request.scope.get("root_path", "").rstrip("/")
            image_url = f"{root}/generated/{filename}" if root else f"/generated/{filename}"
            return {
                "ok": True,
                "image_url": image_url,
                "filename": filename,
                "bytes": meta["bytes"],
                "width": meta["width"],
                "height": meta["height"],
                "sha256_12": meta["sha256_12"],
            }
        raise HTTPException(status_code=404, detail="图片不存在。")

    @app.get("/api/history")
    def list_history(request: Request, limit: int = 40, offset: int = 0, owner=Depends(require_user)):
        return history.list(owner, limit=limit, offset=offset)

    @app.get("/api/history/{record_id}")
    def get_history(record_id: str, owner=Depends(require_user)):
        record = history.get(record_id, owner)
        if record is None:
            raise HTTPException(status_code=404, detail="Not found")
        return {"record": record}

    @app.get("/api/share/capabilities")
    def share_capabilities():
        try:
            _share_config()
            configured = True
        except HTTPException:
            configured = False
        return {"ok": True, "configured": configured}

    @app.post("/api/share")
    def share_image(payload: ShareRequest, request: Request):
        if not config.allow_guest or request.cookies.get(COOKIE):
            auth.require_write(request.cookies.get(COOKIE), request.headers.get("x-csrf-token"))
        check_private(request, payload.filename)
        check_share_rate_limit(_client_ip(request))
        data, meta = _safe_image_bytes(config.generated_dir, payload.filename)
        base, username, password = _share_config()
        content_url = f"{base}/images/chatimg/{meta['sha256']}.png"
        if not share_inflight.acquire(blocking=False):
            raise StateError("share_busy", "当前分享请求较多，请稍后重试。", 429)
        session = requests.Session()
        session.trust_env = False
        try:
            with publication_lock:
                status, remote = _read_public_png(session, content_url)
                if status == 200:
                    if hashlib.sha256(remote or b"").hexdigest() != meta["sha256"]:
                        raise HTTPException(status_code=409, detail="分享地址已有不同内容，未覆盖。")
                    return {"ok": True, "url": content_url, "filename": payload.filename,
                            "sha256": meta["sha256"], "bytes": meta["bytes"], "reused": True}
                if status != 404:
                    raise HTTPException(status_code=502, detail="分享服务暂不可用，请稍后重试。")
                response = session.request(
                    "PUT", content_url, data=data,
                    headers={"Content-Type": "image/png", "If-None-Match": "*"},
                    auth=HTTPDigestAuth(username, password), timeout=SHARE_TIMEOUT, allow_redirects=False,
                )
                try:
                    put_status = response.status_code
                finally:
                    response.close()
                if put_status in (401, 403):
                    raise HTTPException(status_code=502, detail="分享服务鉴权失败，请稍后重试。")
                if not (200 <= put_status < 300 or put_status == 412):
                    raise HTTPException(status_code=502, detail="分享上传失败，请稍后手动重试。")
                return {"ok": True, "url": content_url, "filename": payload.filename,
                        "sha256": meta["sha256"], "bytes": meta["bytes"], "reused": put_status == 412}
        except requests.RequestException:
            raise HTTPException(status_code=502, detail="分享服务暂不可用，请稍后重试。") from None
        finally:
            session.close()
            share_inflight.release()

    return app
