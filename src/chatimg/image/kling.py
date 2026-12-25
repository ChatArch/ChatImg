"""Kling Image 4.0, mainland developer API. Never forward the key to the result CDN."""

from __future__ import annotations

import base64
import os
import time
from urllib.parse import urlsplit

from chatimg import http

MODEL = "kling-image-4.0"
BASE = "https://api-beijing.klingai.com"
RATIOS = ["1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3", "21:9"]


def channel() -> dict:
    return {"id": MODEL, "label": "可灵 Image 4.0 · 2K", "sizes": RATIOS,
            "edit": True, "configured": bool(os.environ.get("CHATIMG_KLING_API_KEY", "").strip())}


def _json(response):
    try:
        if response.status_code != 200:
            raise RuntimeError(f"Kling HTTP {response.status_code}")
        obj = response.json()
        if obj.get("code") != 0:
            raise RuntimeError("Kling 拒绝了本次请求，请核对图片资源包和调用权限")
        return obj["data"]
    finally:
        response.close()


def _download(url: str) -> bytes:
    parts = urlsplit(url)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None or
            parts.port not in (443, None) or not parts.hostname.endswith((".klingai.com", ".kwai.net", ".kwimgs.com", ".klingai.net"))):
        raise RuntimeError("可灵返回的图片域名不在允许范围")
    with http.get(url, stream=True, timeout=25) as response:
        if response.status_code != 200:
            raise RuntimeError("图片下载失败")
        result = bytearray()
        for block in response.iter_content(65536):
            result.extend(block)
            if len(result) > 20 * 1024 * 1024:
                raise RuntimeError("图片超过 20 MiB")
        return bytes(result)


def generate(prompt: str, ratio: str, reference: bytes | None, *, api_key: str | None = None) -> bytes:
    key = (api_key if api_key is not None else os.environ.get("CHATIMG_KLING_API_KEY", "")).strip()
    if not key or ratio not in RATIOS:
        raise ValueError("缺少可灵开发者密钥或画幅不支持")
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    contents = [{"type": "prompt", "text": ("参考 @source 。" if reference else "") + prompt}]
    if reference:
        contents.append({"type": "refer_image", "id": "source",
                         "url": base64.b64encode(reference).decode("ascii")})
    body = {"contents": contents, "settings": {"resolution": "2k", "aspect_ratio": ratio,
                                               "n": 1, "result_type": "single"}}
    created = _json(http.post(BASE + "/image-generation/kling-4.0", headers=headers, json=body, timeout=25))
    task_id = created.get("id")
    if not task_id:
        raise RuntimeError("未收到可灵任务编号")
    deadline = time.monotonic() + 240
    while time.monotonic() < deadline:
        time.sleep(3)
        tasks = _json(http.get(BASE + "/tasks", params={"task_ids": task_id}, headers=headers, timeout=15))
        job = next((item for item in tasks if item.get("id") == task_id), {})
        if job.get("status") == "failed":
            raise RuntimeError("可灵图片任务失败")
        if job.get("status") == "succeeded":
            for item in job.get("outputs", []):
                if item.get("type") == "image" and item.get("url"):
                    return _download(item["url"])
            raise RuntimeError("可灵任务未返回图片")
    raise RuntimeError("查询可灵图片任务超时，请先核对账单，切勿自动重试")
