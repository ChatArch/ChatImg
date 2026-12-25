"""Tests for ChatImg web multi-channel management, permissions, and storage."""
from __future__ import annotations

import base64
from dataclasses import replace
import io
import json
import os
import stat
from types import SimpleNamespace

from PIL import Image
import pytest

pytest.importorskip("chatlogin")
pytest.importorskip("fastapi")
from chatlogin import Principal
from fastapi.testclient import TestClient

from chatimg import http
from chatimg.web.channels import ChannelStore
from chatimg.web.server import create_app
from chatimg.web.settings import ImageSettings


def sample_png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (320, 320), (40, 120, 200)).save(buf, format="PNG")
    return buf.getvalue()


def make_settings(tmp_path, *, allow_guest: bool = True) -> ImageSettings:
    return ImageSettings.from_values(
        {
            "CHATSITE_IMAGE_PUBLIC_URL": "http://testserver",
            "CHATSITE_IMAGE_ADMIN_EMAIL": "admin@example.test",
            "CHATSITE_IMAGE_ADMIN_PASSWORD": "admin-password",
            "CHATSITE_IMAGE_PROFILE": "codex-a",
            "CHATSITE_IMAGE_OPENAI_API_MODE": "responses",
        },
        home=tmp_path,
    )


def write_openai_profile(tmp_path, name: str, *, key: str, base: str, model: str = "gpt-5.6-sol") -> None:
    oai = tmp_path / "envs" / "OpenAI"
    oai.mkdir(parents=True, exist_ok=True)
    path = oai / (".env" if name == "default" else f"{name}.env")
    path.write_text(
        f'OPENAI_API_BASE="{base}"\n'
        f'OPENAI_API_KEY="{key}"\n'
        f'OPENAI_API_MODEL="{model}"\n'
        f'OPENAI_IMAGE_MODEL="gpt-image-2-medium"\n',
        encoding="utf-8",
    )


def login_as(client: TestClient, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    csrf = client.get("/login/session").json()["csrf_token"]
    return {"x-csrf-token": csrf}


def test_channel_rbac_secret_redaction_and_storage_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("CHATIMG_STUDIO_LIMIT", "5")
    write_openai_profile(tmp_path, "codex-a", key="cr_secret_profile_alpha", base="https://crs.example.test/openai/v1")
    write_openai_profile(tmp_path, "codex-b", key="cr_secret_profile_beta", base="https://crs.example.test/openai/v1")
    settings = replace(make_settings(tmp_path), allow_guest=True)

    def backend(email: str, password: str):
        if email == "admin@example.test" and password == "admin-password":
            return Principal("admin@example.test", "u-admin", "admin")
        if email == "member@example.test" and password == "member-password":
            return Principal("member@example.test", "u-member", "user")
        return None

    app = create_app(settings, credential_backend=backend)
    with TestClient(app) as client:
        # Anonymous is blocked from admin endpoints and sees no channel metadata
        assert client.get("/api/admin/channels").status_code == 401
        assert client.post("/api/admin/channels", json={"label": "x"}).status_code == 401
        guest_caps = client.get("/api/capabilities").json()
        assert "openai_channels" not in guest_caps
        assert "cr_secret_profile_alpha" not in json.dumps(guest_caps)

        # Non-admin user gets 403 on admin endpoints and explicit channel selection
        member_headers = login_as(client, "member@example.test", "member-password")
        assert client.get("/api/admin/channels").status_code == 403
        assert client.post("/api/admin/channels", headers=member_headers, json={"label": "x"}).status_code == 403
        assert client.post(
            "/api/generate",
            headers=member_headers,
            json={"prompt": "cat", "channel_id": "codex-a"},
        ).status_code == 403
        assert client.post("/api/logout", headers=member_headers).status_code == 200

        # Admin sees discovered profiles (redacted) and can create both profile + inline channels
        admin_headers = login_as(client, "admin@example.test", "admin-password")
        listing = client.get("/api/admin/channels")
        assert listing.status_code == 200
        body = listing.json()
        assert "cr_secret_profile_alpha" not in listing.text
        assert {p["profile"] for p in body["available_profiles"]} == {"codex-a", "codex-b"}

        # Missing CSRF / cross-origin rejected
        assert client.post("/api/admin/channels", json={"label": "No CSRF"}).status_code == 403
        assert client.post(
            "/api/admin/channels",
            headers=admin_headers | {"origin": "https://evil.example"},
            json={"label": "Bad Origin"},
        ).status_code == 403

        # Reject insecure http:// api_base and traversal profile
        assert client.post(
            "/api/admin/channels",
            headers=admin_headers,
            json={
                "label": "Insecure",
                "kind": "openai_api",
                "source": "inline",
                "api_mode": "images",
                "api_base": "http://insecure.example/v1",
                "api_key": "sk-inline-secret-value",
            },
        ).status_code == 400
        assert client.post(
            "/api/admin/channels",
            headers=admin_headers,
            json={
                "label": "Traversal",
                "kind": "codex",
                "source": "profile",
                "profile": "../secret",
            },
        ).status_code == 400

        # Create inline Pro API key channel
        r_api = client.post(
            "/api/admin/channels",
            headers=admin_headers,
            json={
                "id": "openai-pro",
                "label": "OpenAI Pro API",
                "kind": "openai_api",
                "source": "inline",
                "api_mode": "images",
                "api_base": "https://api.openai.com/v1",
                "api_key": "sk-proj-super-secret-value",
                "allow_guest": False,
                "notes": "Pro account API credits",
            },
        )
        assert r_api.status_code == 201, r_api.text
        assert "sk-proj-super-secret-value" not in r_api.text

        # Storage file exists with strict 0600 permissions
        storage = settings.data_dir / "channels.json"
        assert storage.is_file()
        assert stat.S_IMODE(storage.stat().st_mode) == 0o600

        # Editing inline channel without api_key preserves stored secret
        r_upd = client.put(
            "/api/admin/channels/openai-pro",
            headers=admin_headers,
            json={"notes": "Updated note"},
        )
        assert r_upd.status_code == 200
        raw_doc = json.loads(storage.read_text(encoding="utf-8"))
        stored_pro = next(c for c in raw_doc["openai_channels"] if c["id"] == "openai-pro")
        assert stored_pro["api_key"] == "sk-proj-super-secret-value"
        assert stored_pro["notes"] == "Updated note"

        # Switching source from inline to profile scrubs stored inline api_key
        r_switch = client.put(
            "/api/admin/channels/openai-pro",
            headers=admin_headers,
            json={"source": "profile", "profile": "codex-b", "api_base": ""},
        )
        assert r_switch.status_code == 200
        raw_doc2 = json.loads(storage.read_text(encoding="utf-8"))
        stored_pro2 = next(c for c in raw_doc2["openai_channels"] if c["id"] == "openai-pro")
        assert stored_pro2["api_key"] == ""


def test_multichannel_routing_guest_isolation_and_images_unlock(tmp_path, monkeypatch):
    write_openai_profile(tmp_path, "codex-a", key="cr_key_alpha", base="https://crs.example.test/openai/v1")
    settings = replace(make_settings(tmp_path), allow_guest=True)

    # Mock direct HTTP transport for both Responses and Images endpoints
    dispatched: list[tuple[str, str, dict]] = []
    png_bytes = sample_png()
    png_b64 = base64.b64encode(png_bytes).decode("ascii")

    class FakeResp:
        def __init__(self, status_code: int, json_body=None, sse_lines=None):
            self.status_code = status_code
            self._json = json_body
            self._sse = sse_lines or []

        def json(self):
            return self._json

        def iter_lines(self):
            yield from self._sse

        def close(self):
            pass

    def fake_post(url, *, json=None, data=None, files=None, headers=None, timeout=None, stream=False):
        auth_hdr = (headers or {}).get("Authorization", "")
        dispatched.append((url, auth_hdr, json or data or {}))
        if url.endswith("/images/generations"):
            return FakeResp(200, json_body={"data": [{"b64_json": png_b64}]})
        if url.endswith("/responses"):
            event_done = {
                "type": "response.completed",
                "response": {
                    "status": "completed",
                    "output": [
                        {"type": "image_generation_call", "id": "img1", "status": "completed", "result": png_b64}
                    ],
                },
            }
            lines = [
                f"data: {json_mod.dumps(event_done)}".encode("utf-8"),
                b"",
            ]
            return FakeResp(200, sse_lines=lines)
        raise AssertionError(f"Unexpected POST url: {url}")

    json_mod = json
    monkeypatch.setattr(http, "post", fake_post)

    app = create_app(settings)
    with TestClient(app) as client:
        admin_headers = login_as(client, "admin@example.test", "admin-password")
        # Create Codex channel (default + guest default) and OpenAI Pro API Key channel (admin only, Images mode)
        assert client.post(
            "/api/admin/channels",
            headers=admin_headers,
            json={
                "id": "codex-main",
                "label": "Codex Main",
                "kind": "codex",
                "source": "profile",
                "profile": "codex-a",
                "api_mode": "responses",
                "allow_guest": True,
                "set_default": True,
                "set_guest_default": True,
            },
        ).status_code == 201
        assert client.post(
            "/api/admin/channels",
            headers=admin_headers,
            json={
                "id": "pro-api",
                "label": "OpenAI Pro API",
                "kind": "openai_api",
                "source": "inline",
                "api_mode": "images",
                "api_base": "https://relay.example.test/v1",
                "api_key": "sk-pro-secret-key",
                "allow_guest": False,
            },
        ).status_code == 201

        # Cannot set allow_guest=False channel as guest default
        assert client.post(
            "/api/admin/channels/pro-api/select",
            headers=admin_headers,
            json={"role": "guest"},
        ).status_code == 400

        # Admin selects pro-api explicitly -> unlocks gpt-image-2-high + 1024x1536 portrait!
        r_high = client.post(
            "/api/generate",
            headers=admin_headers,
            json={
                "prompt": "tall waterfall",
                "model": "gpt-image-2-high",
                "size": "1024x1536",
                "channel_id": "pro-api",
            },
        )
        assert r_high.status_code == 200, r_high.text
        assert r_high.json()["channel_id"] == "pro-api"
        assert r_high.json()["channel_label"] == "OpenAI Pro API"
        assert dispatched[-1][0] == "https://relay.example.test/v1/images/generations"
        assert dispatched[-1][1] == "Bearer sk-pro-secret-key"

        # History retains channel_id and channel_label
        hist = client.get("/api/history").json()
        assert hist["items"][0]["channel_id"] == "pro-api"
        assert hist["items"][0]["channel_label"] == "OpenAI Pro API"

        # Admin using codex-main cannot use high quality (Responses restriction)
        r_bad_q = client.post(
            "/api/generate",
            headers=admin_headers,
            json={
                "prompt": "bad quality",
                "model": "gpt-image-2-high",
                "size": "1024x1024",
                "channel_id": "codex-main",
            },
        )
        assert r_bad_q.status_code == 400

        # Logout and test guest: routes strictly to codex-main, omits channel metadata
        assert client.post("/api/logout", headers=admin_headers).status_code == 200
        r_guest = client.post("/api/generate", json={"prompt": "sunny meadow"})
        assert r_guest.status_code == 200, r_guest.text
        assert "channel_id" not in r_guest.json()
        assert dispatched[-1][0] == "https://crs.example.test/openai/v1/responses"
        assert dispatched[-1][1] == "Bearer cr_key_alpha"

        # Guest cannot explicitly select pro-api
        assert client.post(
            "/api/generate",
            json={"prompt": "steal api key", "channel_id": "pro-api"},
        ).status_code == 401

        # Disable codex-main -> guest default is automatically cleared, guest MUST NOT fall back to pro-api
        admin_headers = login_as(client, "admin@example.test", "admin-password")
        r_dis = client.put("/api/admin/channels/codex-main", headers=admin_headers, json={"enabled": False})
        assert r_dis.status_code == 200
        assert r_dis.json()["guest_channel_id"] == ""
        assert client.post("/api/logout", headers=admin_headers).status_code == 200

        r_guest_blocked = client.post("/api/generate", json={"prompt": "should not hit paid key"})
        assert r_guest_blocked.status_code == 503
        assert len(dispatched) == 2


def test_probe_and_extension_management(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)

    class FakeGetResp:
        def __init__(self, status_code: int, payload=None):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

        def close(self):
            pass

    def fake_get(url, headers=None, timeout=None):
        if headers.get("Authorization") == "Bearer sk-good-key":
            return FakeGetResp(200, {"data": [{"id": "gpt-image-2"}, {"id": "gpt-5.5"}]})
        return FakeGetResp(401, {"error": {"message": "leaked-upstream-secret-body"}})

    monkeypatch.setattr(http, "get", fake_get)
    app = create_app(settings)
    with TestClient(app) as client:
        headers = login_as(client, "admin@example.test", "admin-password")
        assert client.post(
            "/api/admin/channels",
            headers=headers,
            json={
                "id": "good-api",
                "label": "Good API",
                "kind": "openai_api",
                "source": "inline",
                "api_mode": "images",
                "api_base": "https://api.example.test/v1",
                "api_key": "sk-good-key",
            },
        ).status_code == 201
        assert client.post(
            "/api/admin/channels",
            headers=headers,
            json={
                "id": "bad-api",
                "label": "Bad API",
                "kind": "openai_api",
                "source": "inline",
                "api_mode": "images",
                "api_base": "https://api.example.test/v1",
                "api_key": "sk-bad-key",
            },
        ).status_code == 201

        p_ok = client.post("/api/admin/channels/good-api/probe", headers=headers)
        assert p_ok.status_code == 200
        assert p_ok.json()["reachable"] is True
        assert p_ok.json()["model_count"] == 2
        assert p_ok.json()["has_image_model"] is True

        p_bad = client.post("/api/admin/channels/bad-api/probe", headers=headers)
        assert p_bad.status_code == 200
        assert p_bad.json()["reachable"] is False
        assert p_bad.json()["http_status"] == 401
        assert "leaked-upstream-secret-body" not in p_bad.text
        assert "sk-bad-key" not in p_bad.text

        # Extension channel inline key override + disable/enable without touching os.environ
        monkeypatch.delenv("CHATIMG_KLING_API_KEY", raising=False)
        r_ext = client.put(
            "/api/admin/extensions/kling",
            headers=headers,
            json={"api_key": "kling-inline-secret", "enabled": True},
        )
        assert r_ext.status_code == 200
        assert "kling-inline-secret" not in r_ext.text
        assert os.environ.get("CHATIMG_KLING_API_KEY") is None
        assert "kling-image-4.0" in client.get("/api/capabilities").json()["models"]

        r_ext_off = client.put("/api/admin/extensions/kling", headers=headers, json={"enabled": False})
        assert r_ext_off.status_code == 200
        assert "kling-image-4.0" not in client.get("/api/capabilities").json()["models"]


def test_symlink_channels_file_is_rejected(tmp_path):
    settings = make_settings(tmp_path)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    target = tmp_path / "outside.json"
    target.write_text("{}", encoding="utf-8")
    (settings.data_dir / "channels.json").symlink_to(target)
    with pytest.raises(ValueError):
        ChannelStore(settings)
