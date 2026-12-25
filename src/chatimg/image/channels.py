"""Image-only adapters shared by the CLI and studio. Each job uses one explicit channel."""

from __future__ import annotations

import base64
import io
import os
import threading
from pathlib import Path
from urllib.parse import urlsplit

from chatimg import http

ARK = {
    "doubao-seedream-5-0-pro-260628": "Seedream 5.0 Pro",
    "doubao-seedream-5-0-260128": "Seedream 5.0",
    "doubao-seedream-4-0-250828": "Seedream 4.0",
}
DASH = {
    "qwen-image-3.0": "千问图像 3.0",
    "wan2.7-image-pro": "万相图像 2.7 Pro",
    "wan2.7-image": "万相图像 2.7",
}
ARK_SIZES = ["2048x2048", "2560x1440", "1440x2560", "2304x1728", "1728x2304", "2496x1664", "1664x2496"]
DASH_SIZES = ["1328x1328", "1664x928", "928x1664", "1472x1104", "1104x1472"]
LIMIT = 20 * 1024 * 1024
_GPU = threading.Lock()


def _weights(edit: bool) -> Path | None:
    value = os.environ.get("CHATIMG_QWEN_EDIT_DIR" if edit else "CHATIMG_QWEN_DIR")
    if value:
        root = Path(value).expanduser()
        if root.is_absolute() and (root / "model_index.json").is_file():
            return root
    return None


def channels() -> list[dict]:
    result = []
    for provider, models, sizes in (("ark", ARK, ARK_SIZES), ("dashscope", DASH, DASH_SIZES)):
        configured = bool(os.getenv(f"CHATIMG_{provider.upper()}_API_KEY", "").strip())
        for model, label in models.items():
            result.append({"id": f"{provider}:{model}", "label": label, "sizes": sizes[:],
                           "edit": True, "configured": configured})
    can_create, can_edit = bool(_weights(False)), bool(_weights(True))
    result.append({"id": "local:qwen-image", "label": "Qwen Image · 本地", "sizes": DASH_SIZES[:3],
                   "edit": can_edit, "edit_only": can_edit and not can_create, "configured": can_create or can_edit})
    return result


def _post(url: str, key: str, body: dict) -> dict:
    # A time-out can occur after the remote provider has charged the job. Never replay.
    with http.post(url, headers={"Authorization": "Bearer " + key}, json=body, timeout=(10, 300)) as resp:
        if resp.status_code != 200:
            raise RuntimeError(f"上游图片服务请求失败（HTTP {resp.status_code}）")
        data = resp.json()
    if not isinstance(data, dict) or data.get("error") or data.get("code"):
        raise RuntimeError("上游图片服务未完成生成，请核对模型权限和额度")
    return data


def _download(url: str) -> bytes:
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.username is not None or parsed.port not in (None, 443)
            or not host.endswith((".aliyuncs.com", ".aliyuncs.com.cn", ".alicdn.com"))):
        raise ValueError("不支持的百炼结果地址")
    with http.get(url, stream=True, timeout=(10, 90)) as resp:
        if resp.status_code != 200:
            raise RuntimeError("无法下载百炼结果")
        buf = bytearray()
        for chunk in resp.iter_content(65536):
            buf.extend(chunk)
            if len(buf) > LIMIT:
                raise ValueError("图片结果超过 20 MiB")
        return bytes(buf)


def _local(prompt: str, size: str, reference: bytes | None) -> bytes:
    root = _weights(bool(reference))
    if root is None:
        raise ValueError("请先配置对应的 Qwen 图像模型目录")
    # Offline, lazy and serialized. A CPU-only installation never imports torch.
    with _GPU:
        import torch
        from diffusers import QwenImageEditPlusPipeline, QwenImagePipeline
        from PIL import Image

        if not torch.cuda.is_available():
            raise RuntimeError("本地图像模型需要 CUDA")
        cls = QwenImageEditPlusPipeline if reference else QwenImagePipeline
        dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
        pipe = cls.from_pretrained(str(root), local_files_only=True, torch_dtype=dtype).to("cuda")
        width, height = map(int, size.split("x"))
        arguments = dict(prompt=prompt, width=width, height=height, num_inference_steps=40, negative_prompt=" ")
        if reference:
            arguments["image"] = [Image.open(io.BytesIO(reference)).convert("RGB")]
        buffer = io.BytesIO()
        pipe(**arguments).images[0].save(buffer, format="PNG")
        return buffer.getvalue()


def generate(
    model: str,
    prompt: str,
    size: str,
    reference: bytes | None = None,
    *,
    api_key: str | None = None,
) -> bytes:
    spec = next((row for row in channels() if row["id"] == model), None)
    if not spec:
        raise ValueError("图片通道未配置")
    if model == "local:qwen-image":
        if not spec["configured"]:
            raise ValueError("图片通道未配置")
        if not prompt.strip() or size not in spec["sizes"]:
            raise ValueError("请填写提示词并选择支持的尺寸")
        return _local(prompt, size, reference)
    provider, name = model.split(":", 1)
    key = (api_key if api_key is not None else os.environ.get(f"CHATIMG_{provider.upper()}_API_KEY", "")).strip()
    if not key:
        raise ValueError("图片通道未配置")
    if not prompt.strip() or size not in spec["sizes"]:
        raise ValueError("请填写提示词并选择支持的尺寸")
    src = "data:image/png;base64," + base64.b64encode(reference).decode() if reference else None
    if provider == "ark":
        body = {"model": name, "prompt": prompt, "size": size, "response_format": "b64_json", "stream": False}
        if src:
            body["image"] = src
        reply = _post("https://ark.cn-beijing.volces.com/api/v3/images/generations", key, body)
        for item in reply.get("data") or []:
            encoded = item.get("b64_json")
            if encoded and len(encoded) <= (LIMIT + 2) // 3 * 4:
                return base64.b64decode(encoded, validate=True)
    else:
        content = ([{"image": src}] if src else []) + [{"text": prompt}]
        params = {"n": 1, "size": size.replace("x", "*")}
        body = {"model": name, "input": {"messages": [{"role": "user", "content": content}]}, "parameters": params}
        reply = _post("https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation", key, body)
        for choice in (reply.get("output") or {}).get("choices") or []:
            for part in (choice.get("message") or {}).get("content") or []:
                if part.get("image"):
                    return _download(part["image"])
    raise RuntimeError("上游未返回可用图片")
