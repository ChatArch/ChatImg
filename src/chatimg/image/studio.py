"""One-image studio requests shared by the console and web application."""

from __future__ import annotations

import io
import os
from pathlib import Path

from PIL import Image, ImageOps

from . import kling

OPENAI = "gpt-image-2-"
SIZES = ["1024x1024", "1536x1024", "1024x1536"]
REFERENCE_LIMIT = 2 * 1024 * 1024
OUTPUT_LIMIT = 20 * 1024 * 1024


def png(data: bytes, *, source: bool = False) -> bytes:
    """Decode with limits, normalize EXIF rotation and remove embedded metadata."""
    limit = REFERENCE_LIMIT if source else OUTPUT_LIMIT
    if not data or len(data) > limit:
        raise ValueError("参考图限 2 MiB，输出图限 20 MiB")
    try:
        with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as image:
            if image.width * image.height > (10_000_000 if source else 26_000_000) or getattr(image, "n_frames", 1) > 1:
                raise ValueError("图片像素超限或包含多帧")
            clean = ImageOps.exif_transpose(image).convert("RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB")
            clean.info.clear()
            output = io.BytesIO()
            clean.save(output, format="PNG")
    except (OSError, Image.DecompressionBombError, SyntaxError) as exc:
        raise ValueError("请使用有效的 PNG、JPEG 或 WebP 静态图片") from exc
    if output.tell() > OUTPUT_LIMIT:
        raise ValueError("转为 PNG 后超过 20 MiB")
    return output.getvalue()


def read_reference(path: Path) -> bytes:
    with path.open("rb") as stream:
        return png(stream.read(REFERENCE_LIMIT + 1), source=True)


def catalog(mode: str) -> list[dict]:
    from .channels import channels

    responses = mode == "responses"
    choices = [
        {"id": OPENAI + name, "label": "GPT Image 2 · " + title, "edit": True,
         "sizes": SIZES[:2] if responses else SIZES[:], "configured": True}
        for name, title in (("low", "快速"), ("medium", "标准"), ("high", "精细"))
        if not responses or name != "high"
    ]
    return [*choices, kling.channel(), *channels()]


def check(spec: dict, size: str, reference: bytes | None) -> None:
    if not spec["configured"]:
        raise ValueError("当前通道尚未配置")
    if size not in spec["sizes"]:
        raise ValueError("当前模型不支持所选尺寸")
    if not reference and spec.get("edit_only"):
        raise ValueError("请先提供参考图")
    if reference:
        if not spec["edit"]:
            raise ValueError("当前模型不支持参考图")
        if spec["id"] == kling.MODEL:
            with Image.open(io.BytesIO(reference)) as img:
                if min(img.size) < 300 or not 0.4 <= img.width / img.height <= 2.5:
                    raise ValueError("可灵参考图短边至少 300 像素，宽高比须在 2:5 至 5:2 之间")


def generate(
    model: str,
    prompt: str,
    size: str,
    reference: bytes | None,
    *,
    api_key: str | None = None,
) -> bytes:
    from .channels import generate as run_channel

    if model == kling.MODEL:
        return kling.generate(prompt, size, reference) if api_key is None else kling.generate(prompt, size, reference, api_key=api_key)
    return run_channel(model, prompt, size, reference) if api_key is None else run_channel(model, prompt, size, reference, api_key=api_key)


def openai_mode() -> str:
    from .openai_compatible import _load_chatimg_env

    return os.environ.get("CHATIMG_OPENAI_API_MODE") or _load_chatimg_env().get("CHATIMG_OPENAI_API_MODE") or "images"


def load_profile() -> None:
    """Load only declared extension keys at CLI/service startup, respecting process overrides."""
    from .openai_compatible import _load_chatimg_env

    values = _load_chatimg_env()
    for name in ("KLING_API_KEY", "ARK_API_KEY", "DASHSCOPE_API_KEY", "QWEN_DIR", "QWEN_EDIT_DIR"):
        key = "CHATIMG_" + name
        if values.get(key):
            os.environ.setdefault(key, values[key])
