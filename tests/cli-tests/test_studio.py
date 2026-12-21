import base64
from unittest.mock import MagicMock

from click.testing import CliRunner
from PIL import Image
import pytest

from chatimg.image import kling, studio
from chatimg.image.cli import main


def test_channels_and_offline_reference_invocation(monkeypatch, tmp_path):
    monkeypatch.setenv("CHATIMG_KLING_API_KEY", "fixture-only")
    monkeypatch.setattr("chatimg.http.request", lambda *a, **kw: pytest.fail("unexpected network request"))
    cli = CliRunner()
    listing = cli.invoke(main, ["channels"])
    assert "kling-image-4.0  configured" in listing.output
    assert "fixture-only" not in listing.output
    source, result = tmp_path / "input.jpg", tmp_path / "output.png"
    Image.new("RGB", (320, 320), "#336699").save(source)
    dispatches = []
    monkeypatch.setattr(studio, "generate", lambda *args: dispatches.append(args) or args[-1])
    args = ["gen", "snow", "--model", kling.MODEL, "--reference", str(source), "-o", str(result), "-I"]
    job = cli.invoke(main, args)
    assert job.exit_code == 0, job.output
    assert dispatches[0][:3] == (kling.MODEL, "snow", "1:1")
    assert result.read_bytes() == dispatches[0][-1]
    assert cli.invoke(main, args).exit_code != 0
    assert len(dispatches) == 1


def test_kling_poll_and_download(monkeypatch):
    monkeypatch.setenv("CHATIMG_KLING_API_KEY", "fixture-only")
    monkeypatch.setattr(kling.time, "sleep", lambda _: None)
    created, task, download = MagicMock(status_code=200), MagicMock(status_code=200), MagicMock()
    created.json.return_value = {"code": 0, "data": {"id": "123"}}
    url = "https://cdn.klingai.com/preview.png"
    task.json.return_value = {"code": 0, "data": [
        {"id": "123", "status": "succeeded", "outputs": [{"type": "image", "url": url}]}
    ]}
    download.__enter__.return_value.status_code = 200
    download.__enter__.return_value.iter_content.return_value = [b"png"]
    post, get = MagicMock(return_value=created), MagicMock(side_effect=[task, download])
    monkeypatch.setattr(kling.http, "post", post)
    monkeypatch.setattr(kling.http, "get", get)
    assert kling.generate("snow", "4:3", b"reference") == b"png"
    body = post.call_args.kwargs["json"]
    assert body["settings"] == {"resolution": "2k", "aspect_ratio": "4:3", "n": 1, "result_type": "single"}
    assert base64.b64decode(body["contents"][1]["url"]) == b"reference"
    assert get.call_args_list[0].kwargs["params"] == {"task_ids": "123"}
    assert "headers" not in get.call_args_list[1].kwargs
    with pytest.raises(RuntimeError):
        kling._download("http://127.0.0.1/result.png")


def test_check_reference_and_configuration(monkeypatch):
    monkeypatch.delenv("CHATIMG_KLING_API_KEY", raising=False)
    with pytest.raises(ValueError, match="配置"):
        studio.check(kling.channel(), "1:1", None)
    with pytest.raises(ValueError):
        studio.png(b"not an image", source=True)
    with pytest.raises(ValueError):
        studio.png(b"x" * (studio.REFERENCE_LIMIT + 1), source=True)
    with pytest.raises(ValueError, match="参考图"):
        studio.check(dict(configured=True, edit_only=True, sizes=["512x512"]), "512x512", None)
