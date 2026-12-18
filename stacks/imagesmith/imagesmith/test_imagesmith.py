"""imagesmith's generate_image against a fake renderer (no GPU, no network)."""
import datetime as dt
import json
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import imagesmith as IS  # noqa: E402

DAY = dt.datetime(2026, 12, 18, 21, 0, tzinfo=IS.TZ)
PNG = b"\x89PNG\r\n\x1a\nfake"


@pytest.fixture
def images(tmp_path, monkeypatch):
    monkeypatch.setattr(IS, "IMAGE_DIR", str(tmp_path))
    return tmp_path


def fake(calls):
    def render(prompt, model, size, seed, previous_path=None):
        calls.append((prompt, model, size, seed, previous_path))
        return PNG
    return render


def test_new_picture_defaults_to_zimage_and_returns_media_line(images):
    calls = []
    out = IS.generate("a fox in snow", seed=7, now=DAY, render_fn=fake(calls))
    assert calls == [("a fox in snow", "zimage", "1024x1024", 7, None)]
    assert out["image"] == f"MEDIA:/opt/data/reports/images/{out['name']}"
    assert out["link"].endswith("/images/" + out["name"])
    assert (images / out["name"]).read_bytes() == PNG
    meta = json.loads((images / (out["name"][:-4] + ".json")).read_text())
    assert meta["seed"] == 7 and meta["model"] == "zimage"


def test_edit_uses_klein_and_the_previous_file(images):
    first = IS.generate("a fox", now=DAY, render_fn=fake([]))
    calls = []
    out = IS.generate("give it a blue scarf", previous_image=first["image"], now=DAY, render_fn=fake(calls))
    assert "error" not in out
    assert calls[0][1] == "klein" and calls[0][4] == str(images / first["name"])
    assert IS.generate("x", model="zimage", previous_image=first["name"], now=DAY,
                       render_fn=fake([]))["error"].startswith("only klein")


@pytest.mark.parametrize("bad", ["../etc/passwd", "/opt/data/reports/world/x.png", "img-1.png",
                                 "img-20261218-210000-zzzz.png"])
def test_previous_image_must_be_one_of_ours(images, bad):
    assert "error" in IS.generate("change", previous_image=bad, now=DAY, render_fn=fake([]))


def test_validation(images):
    r = fake([])
    assert "error" in IS.generate("", now=DAY, render_fn=r)
    assert "error" in IS.generate("x", size="4096x4096", now=DAY, render_fn=r)
    assert "error" in IS.generate("x", model="sdxl", now=DAY, render_fn=r)
    assert "error" in IS.generate("x", seed="abc", now=DAY, render_fn=r)
    assert "error" in IS.generate("x" * 2000, now=DAY, render_fn=r)


def test_quiet_window_around_the_nightly_eval(images):
    calls = []
    for h, m, quiet in [(2, 59, False), (3, 0, True), (3, 15, True), (4, 29, True), (4, 30, False)]:
        out = IS.generate("x", now=DAY.replace(hour=h, minute=m), render_fn=fake(calls))
        assert ("error" in out) == quiet, (h, m)
    assert len(calls) == 2


def test_one_job_at_a_time(images, monkeypatch):
    monkeypatch.setattr(IS, "QUEUE_WAIT", 0.2)
    started, release = threading.Event(), threading.Event()

    def slow(*a):
        started.set()
        release.wait(5)
        return PNG
    t = threading.Thread(target=IS.generate, args=("a",), kwargs={"now": DAY, "render_fn": slow})
    t.start()
    started.wait(5)
    busy = IS.generate("b", now=DAY, render_fn=fake([]))
    release.set()
    t.join()
    assert "still rendering" in busy["error"]


def test_render_failure_is_reported_not_raised(images):
    def boom(*a):
        raise IS.httpx.ConnectError("refused")
    assert "image server failed" in IS.generate("x", now=DAY, render_fn=boom)["error"]


def test_render_sends_seed_and_model_to_llama_swap(tmp_path):
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = request.content
        import base64
        return IS.httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]})
    client = IS.httpx.Client(transport=IS.httpx.MockTransport(handler))
    assert IS.render("fox", "zimage", "512x512", 5, client=client) == PNG
    body = json.loads(seen["body"])
    assert seen["url"].endswith("/v1/images/generations") and body["model"] == "image-zimage"
    assert body["prompt"].endswith('<sd_cpp_extra_args>{"seed": 5}</sd_cpp_extra_args>')
    prev = tmp_path / "p.png"
    prev.write_bytes(PNG)
    IS.render("scarf", "klein", "1024x1024", 1, previous_path=str(prev), client=client)
    assert seen["url"].endswith("/v1/images/edits") and b'name="model"' in seen["body"]
    assert b"image-klein" in seen["body"]


def test_config_ids_match_llama_swap():
    import yaml
    root = os.path.join(os.path.dirname(__file__), "..", "..", "..")
    cfg = yaml.safe_load(open(os.path.join(root, "snibbly/etc/llama-swap/config.yaml"), encoding="utf-8"))
    for m in IS.MODELS.values():
        assert m in cfg["models"]
        assert m in cfg["routing"]["router"]["settings"]["groups"]["image"]["members"]
