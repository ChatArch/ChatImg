import json

import pytest

from chatimg.image import channels as ch


def test_model_access_anonymous_catalog(monkeypatch):
    monkeypatch.setenv("CHATIMG_ARK_API_KEY", "fake-for-test")
    monkeypatch.delenv("CHATIMG_DASHSCOPE_API_KEY", raising=False)
    catalog = ch.channels()
    assert "fake-for-test" not in json.dumps(catalog)
    assert all(c["configured"] for c in catalog if c["id"].startswith("ark:"))
    with pytest.raises(ValueError):
        ch.generate("dashscope:wan2.7-image", "x", ch.DASH_SIZES[0])


def test_single_request_with_reference(monkeypatch):
    calls = []
    monkeypatch.setenv("CHATIMG_ARK_API_KEY", "test")
    monkeypatch.setenv("CHATIMG_DASHSCOPE_API_KEY", "test")

    def post(url, key, body):
        calls.append(body)
        if "volces" in url:
            return {"data": [{"b64_json": "YWJj"}]}
        return {"output": {"choices": [{"message": {"content": [{"image": "https://oss.aliyuncs.com/result"}]}}]}}

    monkeypatch.setattr(ch, "_post", post)
    monkeypatch.setattr(ch, "_download", lambda url: b"ok")
    assert ch.generate("ark:doubao-seedream-5-0-pro-260628", "a", "2048x2048", b"img") == b"abc"
    assert calls[0]["image"].startswith("data:image/png;base64,")
    assert ch.generate("dashscope:qwen-image-3.0", "b", "1664x928", b"img") == b"ok"
    assert calls[1]["parameters"] == {"n": 1, "size": "1664*928"}
    assert calls[1]["input"]["messages"][0]["content"][-1] == {"text": "b"}
    assert len(calls) == 2


def test_signed_results_and_local_model(monkeypatch, tmp_path):
    for url in ("http://example.com", "https://notaliyuncs.com/file", "https://localhost/"):
        with pytest.raises(ValueError):
            ch._download(url)
    monkeypatch.setenv("CHATIMG_QWEN_EDIT_DIR", str(tmp_path))
    monkeypatch.delenv("CHATIMG_QWEN_DIR", raising=False)
    (tmp_path / "model_index.json").write_text("{}")
    assert ch.channels()[-1]["edit_only"]
    with pytest.raises(ValueError):
        ch.generate("local:qwen-image", "x", "1328x1328")
