"""Run with the web extra. No provider calls or production accounts."""
import base64
from dataclasses import replace
import io

from PIL import Image
import pytest

pytest.importorskip("chatlogin")
pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from chatimg.web.server import create_app
from chatimg.web.settings import ImageSettings


def sample_png():
    buffer = io.BytesIO()
    Image.new("RGB", (320, 320)).save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("CHATIMG_STUDIO_LIMIT", "1")
    monkeypatch.setenv("CHATIMG_KLING_API_KEY", "private-placeholder")
    return ImageSettings.from_values({
        "CHATSITE_IMAGE_PUBLIC_URL": "http://testserver",
        "CHATSITE_IMAGE_ADMIN_EMAIL": "admin@example.test",
        "CHATSITE_IMAGE_ADMIN_PASSWORD": "fixture-only",
    }, home=tmp_path)


class Generator:
    api_mode = "responses"

    def __init__(self):
        self.calls = []

    def generate(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs))
        return sample_png()


def authorize(client, settings):
    login = client.post("/api/login", json={"email": settings.admin_email, "password": settings.admin_password})
    assert login.status_code == 200
    return {"x-csrf-token": client.get("/login/session").json()["csrf_token"]}


def test_web_login_reference_history_and_private_result(settings):
    fake = Generator()
    app = create_app(settings, generator_factory=lambda model: fake)
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        assert client.get("/login").status_code == 200
        assert client.get("/health").json()["ok"]
        assert client.get("/api/history").status_code == 401
        caps = client.get("/api/capabilities")
        assert "private-placeholder" not in caps.text
        assert "gpt-image-2-high" not in caps.json()["models"]
        payload = {"prompt": "draw a tree", "reference": base64.b64encode(sample_png()).decode()}
        assert client.post("/api/generate", json=payload).status_code == 401
        headers = authorize(client, settings)
        assert client.post("/api/generate", json=payload).status_code == 403
        assert client.post("/api/generate", headers=headers | {"origin": "https://other.test"}, json=payload).status_code == 403
        response = client.post("/api/generate", headers=headers, json=payload)
        assert response.status_code == 200, response.text
        assert fake.calls[0][1]["reference"] == sample_png()
        file = response.json()
        assert client.get(file["image_url"]).content == sample_png()
        assert client.get("/api/history").json()["items"][0]["filename"] == file["filename"]
        assert client.post("/api/generate", headers=headers, json=payload).status_code == 429
        assert len(fake.calls) == 1
        assert client.post("/api/logout", headers=headers).status_code == 200
        assert client.get(file["image_url"]).status_code == 401
        assert client.get("/api/images/" + file["filename"]).status_code == 401


def test_compatibility_guest_can_only_use_plain_openai(settings, monkeypatch):
    fake = Generator()
    app = create_app(replace(settings, allow_guest=True), generator_factory=lambda model: fake)
    calls = []
    monkeypatch.setattr("chatimg.image.studio.generate", lambda *args: calls.append(args) or sample_png())
    with TestClient(app) as client:
        plain = client.post("/api/generate", json={"prompt": "hello"})
        assert plain.status_code == 200
        assert client.get(plain.json()["image_url"]).content == sample_png()
        payload = {"prompt": "hi", "model": "kling-image-4.0", "size": "1:1"}
        assert client.post("/api/generate", json=payload).status_code == 401
        headers = authorize(client, settings)
        invalid = client.post("/api/generate", headers=headers, json={**payload, "reference": "bad"})
        assert invalid.status_code == 400
        assert not calls
        assert client.post("/api/generate", headers=headers, json=payload).status_code == 200
        assert calls == [("kling-image-4.0", "hi", "1:1", None)]


def test_standalone_without_openai_profile(settings, monkeypatch):
    monkeypatch.setenv("CHATIMG_WEB_EMAIL", settings.admin_email)
    monkeypatch.setenv("CHATIMG_WEB_PASSWORD", settings.admin_password)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    config = ImageSettings.standalone("127.0.0.1", 18096)
    with TestClient(create_app(config)) as client:
        caps = client.get("/api/capabilities").json()
        assert not caps["allow_guest"]
        assert "gpt-image-2-low" not in caps["models"]
        assert "kling-image-4.0" in caps["models"]


def test_loopback_dev_no_auth_covers_full_workbench_without_credentials(settings, monkeypatch):
    fake = Generator()
    monkeypatch.delenv("CHATIMG_WEB_EMAIL", raising=False)
    monkeypatch.delenv("CHATIMG_WEB_PASSWORD", raising=False)
    monkeypatch.setenv("CHATIMG_WEB_URL", "https://public.example.test")
    config = ImageSettings.standalone("127.0.0.1", 18096, dev_no_auth=True)
    assert not config.auth_required
    assert config.data_dir.name == "web-dev"
    assert config.public_url == "http://127.0.0.1:18096"
    app = create_app(config, generator_factory=lambda model: fake)
    with TestClient(app) as client:
        session = client.get("/login/session").json()
        assert session["authenticated"] is True
        assert session["email"] == "local-dev@localhost"
        assert session["csrf_token"]
        headers = {"x-csrf-token": session["csrf_token"]}
        assert client.get("/api/history").status_code == 200
        assert client.get("/api/admin/channels").status_code == 200
        generated = client.post("/api/generate", headers=headers, json={"prompt": "local debug"})
        assert generated.status_code == 200, generated.text
        assert client.get(generated.json()["image_url"]).status_code == 200
        assert client.get("/api/history").json()["total"] == 1
        assert client.post("/api/logout", headers=headers).status_code == 200
        assert client.get("/api/history").status_code == 200


def test_loopback_dev_no_auth_rejects_non_loopback_hosts(monkeypatch):
    monkeypatch.delenv("CHATIMG_WEB_URL", raising=False)
    for host in ("0.0.0.0", "192.168.1.20", "localhost"):
        with pytest.raises(ValueError, match="回环"):
            ImageSettings.standalone(host, 18096, dev_no_auth=True)


def test_app_rejects_passwordless_config_on_non_loopback(settings):
    config = replace(settings, auth_required=False, host="0.0.0.0")
    with pytest.raises(ValueError, match="回环"):
        create_app(config)
    config = replace(settings, auth_required=False, public_url="https://public.example.test")
    with pytest.raises(ValueError, match="HTTP 回环"):
        create_app(config)


def test_standalone_without_credentials_still_requires_auth(monkeypatch):
    monkeypatch.delenv("CHATIMG_WEB_EMAIL", raising=False)
    monkeypatch.delenv("CHATIMG_WEB_PASSWORD", raising=False)
    with pytest.raises(ValueError, match="CHATIMG_WEB_EMAIL"):
        ImageSettings.standalone("127.0.0.1", 18096)


def test_logged_out_editor_does_not_publish_as_guest(settings):
    fake = Generator()
    app = create_app(replace(settings, allow_guest=True), generator_factory=lambda model: fake)
    with TestClient(app) as client:
        headers = authorize(client, settings)
        assert client.post("/api/logout", headers=headers).status_code == 200
        assert not client.cookies.get("chatimage_session")
        stale = client.post("/api/generate", headers=headers, json={"prompt": "private"})
        assert stale.status_code == 401
        assert not fake.calls
