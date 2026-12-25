"""Private, atomic multi-channel registry and resolution for the ChatImg workbench.

Stores channel definitions under ``<data_dir>/channels.json`` (mode ``0600``, atomic
writes, no symlinks). Supports two OpenAI/Codex credential sources:

- ``profile``: references a ChatEnv OpenAI profile under ``$CHATARCH_HOME/envs/OpenAI/``
  without copying secrets into ``channels.json``.
- ``inline``: stores an explicit API key inside ``channels.json`` (mode ``0600``),
  never returned to any frontend client.

Also manages enablement and optional inline keys for extension image providers
(Kling, Ark/Seedream, DashScope, and offline local Qwen Image).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from chatenv import EnvStore, get_paths
from chatenv.configs import OpenAIConfig

from chatimg import http
from chatimg.http import require_base_url
from chatimg.image import channels as ext_channels
from chatimg.image import kling, studio
from chatimg.image.openai_compatible import DEFAULT_HOST_MODEL

from .settings import ImageSettings
from .state import StateError

SCHEMA_VERSION = 1
MAX_OPENAI_CHANNELS = 32
CHANNEL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,47}$")
PROFILE_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
MODEL_RE = re.compile(r"^[a-zA-Z0-9_.:-]{0,100}$")
KINDS = frozenset({"codex", "openai_api"})
SOURCES = frozenset({"profile", "inline"})
API_MODES = frozenset({"responses", "images"})

EXTENSION_META: dict[str, dict[str, Any]] = {
    "kling": {
        "label": "可灵 Image 4.0",
        "env_var": "CHATIMG_KLING_API_KEY",
        "supports_key": True,
        "models": [kling.MODEL],
        "description": "可灵国内开发者图片 API（单张 2K）",
    },
    "ark": {
        "label": "火山方舟 Seedream",
        "env_var": "CHATIMG_ARK_API_KEY",
        "supports_key": True,
        "models": [f"ark:{m}" for m in ext_channels.ARK],
        "description": "豆包 Seedream 图像生成与编辑",
    },
    "dashscope": {
        "label": "阿里百炼 DashScope",
        "env_var": "CHATIMG_DASHSCOPE_API_KEY",
        "supports_key": True,
        "models": [f"dashscope:{m}" for m in ext_channels.DASH],
        "description": "千问图像与通义万相 2.7",
    },
    "local_qwen": {
        "label": "本地 Qwen Image",
        "env_var": "CHATIMG_QWEN_DIR",
        "supports_key": False,
        "models": ["local:qwen-image"],
        "description": "离线 CUDA Diffusers 权重（由启动环境指定目录）",
    },
}


def _reject_symlinks(path: Path) -> None:
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("Channel registry must not use a symlink path")


def _clean_text(value: Any, *, field_name: str, max_len: int, required: bool = False) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise StateError("bad_channel", f"{field_name} 必须是文本")
    if required and not text:
        raise StateError("bad_channel", f"请填写{field_name}")
    if len(text) > max_len or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise StateError("bad_channel", f"{field_name} 长度超限或包含非法控制字符")
    return text


def _validate_https_base_url(raw: str, *, required: bool) -> str:
    text = raw.strip()
    if not text:
        if required:
            raise StateError("bad_channel", "请填写有效的 HTTPS 接口地址（API Base URL）")
        return ""
    try:
        cleaned = require_base_url(text, "api_base")
    except ValueError as exc:
        raise StateError("bad_channel", "接口地址格式不正确，请填写不含查询参数和凭据的 HTTPS 地址") from exc
    if urlsplit(cleaned).scheme != "https":
        raise StateError("bad_channel", "在线配置的接口地址必须使用 https://")
    return cleaned


def _validate_api_key(raw: Any, *, required: bool) -> str:
    if raw is None:
        text = ""
    elif isinstance(raw, str):
        text = raw.strip()
    else:
        raise StateError("bad_channel", "API Key 必须是文本")
    if required and not text:
        raise StateError("bad_channel", "请填写 API Key")
    if len(text) > 512 or any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in text):
        raise StateError("bad_channel", "API Key 长度超限或包含空白/控制字符")
    return text


def _slugify(label: str, kind: str, existing: set[str]) -> str:
    base = re.sub(r"[^a-z0-9._-]+", "-", label.lower()).strip("-._")
    if not base or not base[0].isalnum():
        base = "codex" if kind == "codex" else "openai-api"
    base = base[:36]
    candidate = base
    while candidate in existing or not CHANNEL_ID_RE.fullmatch(candidate):
        candidate = f"{base[:30]}-{secrets.token_hex(3)}"
    return candidate


def _extension_id_for_model(model: str) -> str | None:
    if model == kling.MODEL:
        return "kling"
    if model.startswith("ark:"):
        return "ark"
    if model.startswith("dashscope:"):
        return "dashscope"
    if model == "local:qwen-image":
        return "local_qwen"
    return None


@dataclass(frozen=True)
class ResolvedOpenAIChannel:
    id: str
    label: str
    kind: str
    source: str
    profile: str
    api_base: str
    api_key: str = field(repr=False)
    api_mode: str = "responses"
    host_model: str = ""
    image_model: str = "gpt-image-2"
    enabled: bool = True
    allow_guest: bool = False
    configured: bool = False
    notes: str = ""
    updated_at: float = 0.0
    managed: bool = True
    issue: str = ""

    @property
    def qualities(self) -> tuple[str, ...]:
        return ("low", "medium") if self.api_mode == "responses" else ("low", "medium", "high")

    @property
    def sizes(self) -> list[str]:
        return studio.SIZES[:2] if self.api_mode == "responses" else studio.SIZES[:]

    @property
    def models(self) -> list[str]:
        return [studio.OPENAI + q for q in self.qualities]

    def to_admin_dict(self, *, default_id: str, guest_id: str) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "kind": self.kind,
            "source": self.source,
            "profile": self.profile,
            "api_base": self.api_base,
            "has_key": bool(self.api_key),
            "api_mode": self.api_mode,
            "host_model": self.host_model,
            "image_model": self.image_model,
            "enabled": self.enabled,
            "allow_guest": self.allow_guest,
            "configured": self.configured,
            "is_default": self.id == default_id,
            "is_guest_default": self.id == guest_id,
            "models": self.models,
            "sizes": self.sizes,
            "notes": self.notes,
            "updated_at": self.updated_at,
            "managed": self.managed,
            "issue": self.issue,
        }


class ChannelStore:
    """Thread-safe, hot-reloading, 0600-protected channel manager."""

    def __init__(self, config: ImageSettings) -> None:
        self.config = config
        self.home_dir = config.home_dir if config.home_dir is not None else Path(get_paths().home_dir)
        self.path = (config.data_dir / "channels.json").absolute()
        _reject_symlinks(self.path)
        self._lock = threading.RLock()

    def is_managed(self) -> bool:
        return self.path.is_file() and not self.path.is_symlink()

    def _envs_dir(self) -> Path:
        return Path(get_paths(self.home_dir).envs_dir)

    def _load_profile_values(self, profile: str | None) -> tuple[dict[str, str], str]:
        store = EnvStore(self._envs_dir())
        try:
            if not profile or profile == "default":
                raw = store.load_active(OpenAIConfig)
            else:
                if not PROFILE_RE.fullmatch(profile):
                    return {}, "Profile 名称不合法"
                raw = store.load_profile(OpenAIConfig, profile)
        except FileNotFoundError:
            return {}, f"未找到 OpenAI Profile: {profile}"
        except OSError:
            return {}, "读取 OpenAI Profile 失败"
        return {str(k): str(v) for k, v in raw.items() if v is not None}, ""

    def list_openai_profiles(self) -> list[dict[str, Any]]:
        """Discover local ChatEnv OpenAI profiles with strictly redacted summaries."""
        openai_dir = self._envs_dir() / "OpenAI"
        if not openai_dir.is_dir() or openai_dir.is_symlink():
            return []
        store = EnvStore(self._envs_dir())
        profiles: list[dict[str, Any]] = []
        for entry in sorted(openai_dir.iterdir(), key=lambda p: p.name):
            if entry.is_symlink() or not entry.is_file():
                continue
            if entry.name == ".env":
                name = "default"
            elif entry.suffix == ".env" and PROFILE_RE.fullmatch(entry.stem):
                name = entry.stem
            else:
                continue
            try:
                vals = store.load_path(entry, interpolate=False)
            except Exception:
                continue
            api_base = str(vals.get("OPENAI_API_BASE") or "").strip()
            api_key = str(vals.get("OPENAI_API_KEY") or "").strip()
            host_model = str(vals.get("OPENAI_API_MODEL") or "").strip()
            image_model = str(vals.get("OPENAI_IMAGE_MODEL") or "").strip()
            profiles.append({
                "profile": name,
                "api_base": api_base,
                "host_model": host_model,
                "image_model": image_model,
                "has_key": bool(api_key),
            })
        return profiles

    def _read_raw(self) -> dict[str, Any] | None:
        if not self.path.exists():
            return None
        _reject_symlinks(self.path)
        if not self.path.is_file():
            raise StateError("bad_storage", "渠道配置文件类型无效", 500)
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StateError("bad_storage", "渠道配置文件读取失败", 500) from exc
        if not isinstance(data, dict):
            raise StateError("bad_storage", "渠道配置格式无效", 500)
        return data

    def _write_raw(self, payload: dict[str, Any]) -> None:
        _reject_symlinks(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self.path.parent.chmod(0o700)
        except PermissionError:
            pass
        text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
        tmp = self.path.with_name(f".{self.path.name}.tmp.{os.getpid()}.{secrets.token_hex(4)}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(text)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def _empty_doc(self) -> dict[str, Any]:
        return {
            "version": SCHEMA_VERSION,
            "default_channel_id": "",
            "guest_channel_id": "",
            "openai_channels": [],
            "extension_channels": {},
        }

    def _resolve_entry(self, entry: dict[str, Any], *, managed: bool) -> ResolvedOpenAIChannel:
        cid = str(entry.get("id") or "")
        label = str(entry.get("label") or cid or "OpenAI")
        kind = str(entry.get("kind") or "codex")
        if kind not in KINDS:
            kind = "codex"
        source = str(entry.get("source") or "profile")
        if source not in SOURCES:
            source = "profile"
        profile = str(entry.get("profile") or "").strip() if source == "profile" else ""
        api_mode = str(entry.get("api_mode") or "responses").strip().lower()
        if api_mode not in API_MODES:
            api_mode = "responses"
        enabled = bool(entry.get("enabled", True))
        allow_guest = bool(entry.get("allow_guest", False))
        notes = str(entry.get("notes") or "")
        updated_at = float(entry.get("updated_at") or 0.0)
        stored_base = str(entry.get("api_base") or "").strip()
        stored_key = str(entry.get("api_key") or "").strip()
        stored_host_model = str(entry.get("host_model") or "").strip()
        stored_image_model = str(entry.get("image_model") or "").strip()

        issue = ""
        api_base = ""
        api_key = ""
        host_model = stored_host_model
        image_model = stored_image_model or "gpt-image-2"

        if source == "profile":
            vals, err = self._load_profile_values(profile or "default")
            if err:
                issue = err
            else:
                if not managed and not profile:
                    # Standalone fallback respects process environment when profile is unset
                    api_key = (os.environ.get("OPENAI_API_KEY") or vals.get("OPENAI_API_KEY") or "").strip()
                    raw_base = (stored_base or os.environ.get("OPENAI_API_BASE") or vals.get("OPENAI_API_BASE") or "").strip()
                    host_model = stored_host_model or os.environ.get("OPENAI_API_MODEL") or vals.get("OPENAI_API_MODEL") or DEFAULT_HOST_MODEL
                    image_model = stored_image_model or os.environ.get("OPENAI_IMAGE_MODEL") or vals.get("OPENAI_IMAGE_MODEL") or "gpt-image-2"
                else:
                    api_key = (vals.get("OPENAI_API_KEY") or "").strip()
                    raw_base = (stored_base or vals.get("OPENAI_API_BASE") or "").strip()
                    host_model = stored_host_model or (vals.get("OPENAI_API_MODEL") or "").strip() or DEFAULT_HOST_MODEL
                    image_model = stored_image_model or (vals.get("OPENAI_IMAGE_MODEL") or "").strip() or "gpt-image-2"
                if raw_base:
                    try:
                        api_base = require_base_url(raw_base, "OPENAI_API_BASE")
                    except ValueError:
                        issue = "接口地址格式无效"
                else:
                    issue = "缺少 OPENAI_API_BASE"
                if not api_key and not issue:
                    issue = "缺少 OPENAI_API_KEY"
        else:
            api_key = stored_key
            host_model = stored_host_model or DEFAULT_HOST_MODEL
            if stored_base:
                try:
                    api_base = require_base_url(stored_base, "api_base")
                except ValueError:
                    issue = "接口地址格式无效"
            else:
                issue = "缺少接口地址"
            if not api_key and not issue:
                issue = "缺少 API Key"

        configured = bool(api_key and api_base and not issue)
        return ResolvedOpenAIChannel(
            id=cid,
            label=label,
            kind=kind,
            source=source,
            profile=profile,
            api_base=api_base,
            api_key=api_key,
            api_mode=api_mode,
            host_model=host_model,
            image_model=image_model,
            enabled=enabled,
            allow_guest=allow_guest,
            configured=configured,
            notes=notes,
            updated_at=updated_at,
            managed=managed,
            issue=issue,
        )

    def _legacy_channel(self) -> ResolvedOpenAIChannel:
        profile = self.config.profile if self.config.allow_guest else (os.getenv("CHATIMG_OPENAI_PROFILE") or "")
        mode = self.config.openai_api_mode or os.getenv("CHATIMG_OPENAI_API_MODE") or "images"
        if mode not in API_MODES:
            mode = "images"
        entry = {
            "id": "default",
            "label": f"默认渠道 ({profile})" if profile else "默认 OpenAI 渠道",
            "kind": "codex" if mode == "responses" else "openai_api",
            "source": "profile",
            "profile": profile,
            "api_mode": mode,
            "enabled": True,
            "allow_guest": self.config.allow_guest,
            "notes": "来自启动配置（尚未保存为独立多渠道配置）",
        }
        return self._resolve_entry(entry, managed=False)

    def snapshot(self) -> tuple[list[ResolvedOpenAIChannel], str, str, bool, dict[str, dict[str, Any]]]:
        with self._lock:
            raw = self._read_raw()
            if raw is None:
                legacy = self._legacy_channel()
                default_id = legacy.id if legacy.configured else ""
                guest_id = legacy.id if (legacy.configured and legacy.allow_guest) else ""
                return [legacy], default_id, guest_id, False, {}
            items = raw.get("openai_channels")
            if not isinstance(items, list):
                items = []
            resolved = [self._resolve_entry(row, managed=True) for row in items if isinstance(row, dict)]
            default_id = str(raw.get("default_channel_id") or "")
            guest_id = str(raw.get("guest_channel_id") or "")
            exts = raw.get("extension_channels")
            if not isinstance(exts, dict):
                exts = {}
            return resolved, default_id, guest_id, True, exts

    def get_channel(self, channel_id: str) -> ResolvedOpenAIChannel | None:
        channels, _, _, _, _ = self.snapshot()
        return next((ch for ch in channels if ch.id == channel_id), None)

    def default_openai_channel(self) -> ResolvedOpenAIChannel | None:
        channels, default_id, _, _, _ = self.snapshot()
        if default_id:
            chosen = next((ch for ch in channels if ch.id == default_id and ch.enabled and ch.configured), None)
            if chosen is not None:
                return chosen
        return next((ch for ch in channels if ch.enabled and ch.configured), None)

    def guest_openai_channel(self) -> ResolvedOpenAIChannel | None:
        channels, _, guest_id, managed, _ = self.snapshot()
        if not self.config.allow_guest:
            return None
        if not managed:
            ch = channels[0] if channels else None
            return ch if (ch and ch.enabled and ch.allow_guest and ch.configured) else None
        if not guest_id:
            return None
        chosen = next(
            (ch for ch in channels if ch.id == guest_id and ch.enabled and ch.allow_guest and ch.configured),
            None,
        )
        return chosen

    def _materialize_doc_locked(self) -> dict[str, Any]:
        raw = self._read_raw()
        if raw is not None:
            raw.setdefault("version", SCHEMA_VERSION)
            raw.setdefault("default_channel_id", "")
            raw.setdefault("guest_channel_id", "")
            if not isinstance(raw.get("openai_channels"), list):
                raw["openai_channels"] = []
            if not isinstance(raw.get("extension_channels"), dict):
                raw["extension_channels"] = {}
            return raw
        doc = self._empty_doc()
        legacy = self._legacy_channel()
        if legacy.configured and legacy.profile:
            doc["openai_channels"].append({
                "id": "default",
                "label": legacy.label,
                "kind": legacy.kind,
                "source": "profile",
                "profile": legacy.profile,
                "api_base": "",
                "api_key": "",
                "api_mode": legacy.api_mode,
                "host_model": legacy.host_model,
                "image_model": legacy.image_model,
                "enabled": True,
                "allow_guest": legacy.allow_guest,
                "notes": "从原启动配置自动导入",
                "updated_at": time.time(),
            })
            doc["default_channel_id"] = "default"
            if legacy.allow_guest:
                doc["guest_channel_id"] = "default"
        return doc

    def _validate_openai_payload(
        self,
        payload: dict[str, Any],
        *,
        existing_entry: dict[str, Any] | None,
        existing_ids: set[str],
    ) -> dict[str, Any]:
        kind = str(payload.get("kind") or (existing_entry or {}).get("kind") or "codex").strip()
        if kind not in KINDS:
            raise StateError("bad_channel", "渠道类型仅支持 codex 或 openai_api")
        source = str(payload.get("source") or (existing_entry or {}).get("source") or "profile").strip()
        if source not in SOURCES:
            raise StateError("bad_channel", "凭据来源仅支持 profile 或 inline")
        api_mode = str(
            payload.get("api_mode")
            or (existing_entry or {}).get("api_mode")
            or ("responses" if kind == "codex" else "images")
        ).strip().lower()
        if api_mode not in API_MODES:
            raise StateError("bad_channel", "协议模式仅支持 responses 或 images")

        label = _clean_text(
            payload.get("label") if "label" in payload else (existing_entry or {}).get("label"),
            field_name="渠道名称",
            max_len=80,
            required=True,
        )

        if existing_entry is None:
            raw_id = str(payload.get("id") or "").strip().lower()
            if raw_id:
                if not CHANNEL_ID_RE.fullmatch(raw_id):
                    raise StateError("bad_channel", "渠道标识仅支持小写字母、数字和 ._-，长度 1-48")
                if raw_id in existing_ids:
                    raise StateError("duplicate_channel", f"渠道标识 {raw_id} 已存在", 409)
                cid = raw_id
            else:
                cid = _slugify(label, kind, existing_ids)
        else:
            cid = str(existing_entry["id"])

        profile = ""
        api_base = ""
        api_key = ""
        if source == "profile":
            raw_profile = payload.get("profile") if "profile" in payload else (existing_entry or {}).get("profile", "")
            profile = _clean_text(raw_profile, field_name="ChatEnv OpenAI Profile", max_len=64, required=True)
            if not PROFILE_RE.fullmatch(profile):
                raise StateError("bad_channel", "Profile 名称仅支持字母、数字和 ._-")
            raw_base = payload.get("api_base") if "api_base" in payload else (existing_entry or {}).get("api_base", "")
            api_base = _validate_https_base_url(str(raw_base or ""), required=False)
            api_key = ""
        else:
            raw_base = payload.get("api_base") if "api_base" in payload else (existing_entry or {}).get("api_base", "")
            api_base = _validate_https_base_url(str(raw_base or ""), required=True)
            prev_key = str((existing_entry or {}).get("api_key") or "") if (existing_entry or {}).get("source") == "inline" else ""
            if "api_key" in payload and str(payload.get("api_key") or "").strip():
                api_key = _validate_api_key(payload.get("api_key"), required=True)
            elif prev_key:
                api_key = prev_key
            else:
                raise StateError("bad_channel", "内联密钥模式必须填写 API Key")

        raw_host = payload.get("host_model") if "host_model" in payload else (existing_entry or {}).get("host_model", "")
        host_model = _clean_text(raw_host, field_name="载体模型", max_len=100, required=False)
        if host_model and not MODEL_RE.fullmatch(host_model):
            raise StateError("bad_channel", "载体模型名称包含非法字符")

        raw_image = payload.get("image_model") if "image_model" in payload else (existing_entry or {}).get("image_model", "gpt-image-2")
        image_model = _clean_text(raw_image, field_name="图像模型", max_len=100, required=False) or "gpt-image-2"
        if not MODEL_RE.fullmatch(image_model):
            raise StateError("bad_channel", "图像模型名称包含非法字符")

        enabled = bool(payload["enabled"]) if "enabled" in payload else bool((existing_entry or {}).get("enabled", True))
        default_allow_guest = (kind == "codex")
        allow_guest = bool(payload["allow_guest"]) if "allow_guest" in payload else bool((existing_entry or {}).get("allow_guest", default_allow_guest))
        raw_notes = payload.get("notes") if "notes" in payload else (existing_entry or {}).get("notes", "")
        notes = _clean_text(raw_notes, field_name="备注", max_len=240, required=False)

        return {
            "id": cid,
            "label": label,
            "kind": kind,
            "source": source,
            "profile": profile,
            "api_base": api_base,
            "api_key": api_key,
            "api_mode": api_mode,
            "host_model": host_model,
            "image_model": image_model,
            "enabled": enabled,
            "allow_guest": allow_guest,
            "notes": notes,
            "updated_at": time.time(),
        }

    def _reconcile_pointers(self, doc: dict[str, Any]) -> None:
        items = [row for row in doc.get("openai_channels", []) if isinstance(row, dict)]
        resolved = [self._resolve_entry(row, managed=True) for row in items]
        by_id = {ch.id: ch for ch in resolved}

        default_id = str(doc.get("default_channel_id") or "")
        if default_id not in by_id or not (by_id[default_id].enabled and by_id[default_id].configured):
            fallback = next((ch.id for ch in resolved if ch.enabled and ch.configured), "")
            doc["default_channel_id"] = fallback

        guest_id = str(doc.get("guest_channel_id") or "")
        if guest_id:
            g = by_id.get(guest_id)
            if g is None or not (g.enabled and g.allow_guest and g.configured):
                doc["guest_channel_id"] = ""

    def create_openai_channel(self, payload: dict[str, Any]) -> str:
        with self._lock:
            doc = self._materialize_doc_locked()
            items = doc["openai_channels"]
            if len(items) >= MAX_OPENAI_CHANNELS:
                raise StateError("too_many_channels", f"最多支持配置 {MAX_OPENAI_CHANNELS} 个 OpenAI 渠道")
            existing_ids = {str(row.get("id") or "") for row in items if isinstance(row, dict)}
            entry = self._validate_openai_payload(payload, existing_entry=None, existing_ids=existing_ids)
            items.append(entry)
            resolved = self._resolve_entry(entry, managed=True)
            if payload.get("set_default") or (not doc.get("default_channel_id") and resolved.enabled and resolved.configured):
                if resolved.enabled and resolved.configured:
                    doc["default_channel_id"] = entry["id"]
            if payload.get("set_guest_default"):
                if not (resolved.enabled and resolved.allow_guest and resolved.configured):
                    raise StateError("bad_channel", "仅已启用、配置完整且允许访客的渠道可设为访客默认渠道")
                doc["guest_channel_id"] = entry["id"]
            self._reconcile_pointers(doc)
            self._write_raw(doc)
            return entry["id"]

    def update_openai_channel(self, channel_id: str, payload: dict[str, Any]) -> None:
        with self._lock:
            doc = self._materialize_doc_locked()
            items = doc["openai_channels"]
            idx = next((i for i, row in enumerate(items) if isinstance(row, dict) and row.get("id") == channel_id), None)
            if idx is None:
                raise StateError("not_found", "未找到指定渠道", 404)
            existing_ids = {str(row.get("id") or "") for row in items if isinstance(row, dict)}
            updated = self._validate_openai_payload(payload, existing_entry=items[idx], existing_ids=existing_ids)
            items[idx] = updated
            resolved = self._resolve_entry(updated, managed=True)
            if payload.get("set_default"):
                if not (resolved.enabled and resolved.configured):
                    raise StateError("bad_channel", "仅已启用且配置完整的渠道可设为默认渠道")
                doc["default_channel_id"] = channel_id
            if payload.get("set_guest_default"):
                if not (resolved.enabled and resolved.allow_guest and resolved.configured):
                    raise StateError("bad_channel", "仅已启用、配置完整且允许访客的渠道可设为访客默认渠道")
                doc["guest_channel_id"] = channel_id
            self._reconcile_pointers(doc)
            self._write_raw(doc)

    def delete_openai_channel(self, channel_id: str) -> None:
        with self._lock:
            doc = self._materialize_doc_locked()
            items = doc["openai_channels"]
            new_items = [row for row in items if not (isinstance(row, dict) and row.get("id") == channel_id)]
            if len(new_items) == len(items):
                raise StateError("not_found", "未找到指定渠道", 404)
            doc["openai_channels"] = new_items
            self._reconcile_pointers(doc)
            self._write_raw(doc)

    def select_role(self, channel_id: str, role: str) -> None:
        if role not in {"default", "guest"}:
            raise StateError("bad_role", "角色仅支持 default 或 guest")
        with self._lock:
            doc = self._materialize_doc_locked()
            if role == "guest" and channel_id == "":
                doc["guest_channel_id"] = ""
                self._write_raw(doc)
                return
            entry = next((row for row in doc["openai_channels"] if isinstance(row, dict) and row.get("id") == channel_id), None)
            if entry is None:
                raise StateError("not_found", "未找到指定渠道", 404)
            resolved = self._resolve_entry(entry, managed=True)
            if not resolved.enabled:
                raise StateError("channel_disabled", "该渠道已停用，请先启用")
            if not resolved.configured:
                raise StateError("channel_unconfigured", f"该渠道配置不完整：{resolved.issue or '缺少密钥或接口地址'}")
            if role == "guest":
                if not resolved.allow_guest:
                    raise StateError("guest_forbidden", "该渠道未开启访客许可，不能设为访客默认渠道")
                doc["guest_channel_id"] = channel_id
            else:
                doc["default_channel_id"] = channel_id
            self._write_raw(doc)

    def extension_states(self) -> tuple[list[dict[str, Any]], dict[str, str | None], dict[str, bool]]:
        _, _, _, _, raw_exts = self.snapshot()
        admin_list: list[dict[str, Any]] = []
        override_keys: dict[str, str | None] = {}
        enabled_map: dict[str, bool] = {}

        for ext_id, meta in EXTENSION_META.items():
            stored = raw_exts.get(ext_id) if isinstance(raw_exts.get(ext_id), dict) else {}
            enabled = bool(stored.get("enabled", True))
            notes = str(stored.get("notes") or "")
            enabled_map[ext_id] = enabled
            if ext_id == "local_qwen":
                can_create = bool(ext_channels._weights(False))
                can_edit = bool(ext_channels._weights(True))
                has_creds = can_create or can_edit
                key_source = "local" if has_creds else "none"
                override_keys[ext_id] = None
            else:
                inline_key = str(stored.get("api_key") or "").strip()
                env_key = os.environ.get(meta["env_var"], "").strip()
                if inline_key:
                    key_source = "inline"
                    has_creds = True
                    override_keys[ext_id] = inline_key
                elif env_key:
                    key_source = "env"
                    has_creds = True
                    override_keys[ext_id] = None
                else:
                    key_source = "none"
                    has_creds = False
                    override_keys[ext_id] = None
            admin_list.append({
                "id": ext_id,
                "label": meta["label"],
                "description": meta["description"],
                "models": list(meta["models"]),
                "supports_key": bool(meta["supports_key"]),
                "enabled": enabled,
                "configured": bool(enabled and has_creds),
                "has_key": has_creds,
                "key_source": key_source,
                "notes": notes,
            })
        return admin_list, override_keys, enabled_map

    def extension_override_key_for_model(self, model: str) -> tuple[bool, str | None]:
        ext_id = _extension_id_for_model(model)
        if ext_id is None:
            return True, None
        _, override_keys, enabled_map = self.extension_states()
        return enabled_map.get(ext_id, True), override_keys.get(ext_id)

    def update_extension(self, ext_id: str, payload: dict[str, Any]) -> None:
        if ext_id not in EXTENSION_META:
            raise StateError("not_found", "未知扩展图像通道", 404)
        meta = EXTENSION_META[ext_id]
        with self._lock:
            doc = self._materialize_doc_locked()
            exts = doc["extension_channels"]
            current = dict(exts.get(ext_id) or {}) if isinstance(exts.get(ext_id), dict) else {}
            if "enabled" in payload:
                current["enabled"] = bool(payload["enabled"])
            else:
                current.setdefault("enabled", True)
            if "notes" in payload:
                current["notes"] = _clean_text(payload.get("notes"), field_name="备注", max_len=240, required=False)
            if meta["supports_key"]:
                if payload.get("clear_api_key"):
                    current["api_key"] = ""
                elif "api_key" in payload and str(payload.get("api_key") or "").strip():
                    current["api_key"] = _validate_api_key(payload.get("api_key"), required=True)
            exts[ext_id] = current
            self._write_raw(doc)

    def admin_payload(self) -> dict[str, Any]:
        channels, default_id, guest_id, managed, _ = self.snapshot()
        ext_list, _, _ = self.extension_states()
        return {
            "ok": True,
            "managed": managed,
            "storage_file": self.path.name,
            "allow_guest": self.config.allow_guest,
            "default_channel_id": default_id,
            "guest_channel_id": guest_id,
            "openai_channels": [ch.to_admin_dict(default_id=default_id, guest_id=guest_id) for ch in channels],
            "extension_channels": ext_list,
            "available_profiles": self.list_openai_profiles(),
        }

    def probe_openai_channel(self, channel_id: str) -> dict[str, Any]:
        """Zero-billing read-only connectivity check via GET <api_base>/models."""
        ch = self.get_channel(channel_id)
        if ch is None:
            raise StateError("not_found", "未找到指定渠道", 404)
        if not ch.configured:
            return {
                "ok": True,
                "channel_id": channel_id,
                "reachable": False,
                "http_status": None,
                "model_count": 0,
                "has_image_model": False,
                "elapsed_ms": 0,
                "message": ch.issue or "渠道未配置完整",
            }
        started = time.monotonic()
        response = None
        try:
            response = http.get(
                f"{ch.api_base}/models",
                headers={"Authorization": f"Bearer {ch.api_key}"},
                timeout=(8, 15),
            )
            elapsed_ms = int((time.monotonic() - started) * 1000)
            status = int(response.status_code)
            if status == 200:
                model_count = 0
                has_image = False
                try:
                    body = response.json()
                    data = body.get("data") if isinstance(body, dict) else None
                    if isinstance(data, list):
                        model_count = len(data)
                        has_image = any(
                            isinstance(item, dict) and "image" in str(item.get("id") or "").lower()
                            for item in data
                        )
                except ValueError:
                    pass
                msg = f"连通正常（HTTP 200，可见 {model_count} 个模型）" if model_count else "连通正常（HTTP 200）"
                return {
                    "ok": True,
                    "channel_id": channel_id,
                    "reachable": True,
                    "http_status": status,
                    "model_count": model_count,
                    "has_image_model": has_image,
                    "elapsed_ms": elapsed_ms,
                    "message": msg,
                }
            if status in (401, 403):
                msg = f"鉴权失败（HTTP {status}），请检查 API Key 或上游账号状态"
            elif status == 404:
                msg = "接口路径返回 404，请确认 API Base URL（通常以 /v1 结尾）"
            elif status == 429:
                msg = "上游返回限流（HTTP 429）"
            else:
                msg = f"上游返回异常状态（HTTP {status}）"
            return {
                "ok": True,
                "channel_id": channel_id,
                "reachable": False,
                "http_status": status,
                "model_count": 0,
                "has_image_model": False,
                "elapsed_ms": elapsed_ms,
                "message": msg,
            }
        except Exception:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            return {
                "ok": True,
                "channel_id": channel_id,
                "reachable": False,
                "http_status": None,
                "model_count": 0,
                "has_image_model": False,
                "elapsed_ms": elapsed_ms,
                "message": "无法连接上游接口（超时或网络错误）",
            }
        finally:
            if response is not None:
                response.close()


__all__ = ["ChannelStore", "ResolvedOpenAIChannel", "EXTENSION_META"]
