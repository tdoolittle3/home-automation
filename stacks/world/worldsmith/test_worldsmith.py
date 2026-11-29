"""worldsmith MCP tools against a fake world API and a fake vision model.

Deps: pytest, httpx, mcp>=2 (skips without it; CI installs it). The fake world
mimics only what worldsmith relies on: the routes, status codes and response
shapes of stacks/world/server.mjs (docs/world.md "Write API"). The real
server is exercised end to end by hand (PR notes), and by its own tests.
"""
import base64
import json
import os
import sys

import pytest

pytest.importorskip("mcp.server.mcpserver")  # mcp>=2
import httpx  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import worldsmith as ws  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\nfake"
TOKEN = "t0k"


class FakeWorld:
    def __init__(self):
        self.assets = {"lamp_post": {"name": "lamp_post", "placement": {"near": "plaza"},
                                     "parts": [{"id": "pole", "shape": "cylinder", "radius": 0.1, "height": 3}]}}
        self.calls = []
        self.vlm = []  # bodies sent to the vision model
        self.vlm_reply = "mostly\n- the roof floats 0.5 m above the walls"
        self.vlm_status = 200

    @staticmethod
    def errors(spec):
        errs = []
        if not spec.get("parts"):
            errs.append(f"{spec.get('name', 'asset')}: parts must be a non-empty list")
        if "created_by" in spec and spec["created_by"] != spec["created_by"].lower():
            errs.append("created_by must be a short id")
        return errs

    def summary(self, spec):
        return {"parts": len(spec["parts"]), "body": "static", "at": [0, 0, 0], "size": [1, 1, 1]}

    def handler(self, req: httpx.Request):
        if req.url.host == "vlm":
            body = json.loads(req.content)
            self.vlm.append((req.headers.get("authorization"), body))
            if self.vlm_status != 200:
                return httpx.Response(self.vlm_status, json={"error": "boom"})
            return httpx.Response(200, json={"choices": [{"message": {"content": self.vlm_reply}}]})
        path, method = req.url.path, req.method
        body = json.loads(req.content) if req.content else None
        authed = req.headers.get("authorization") == f"Bearer {TOKEN}"
        self.calls.append((method, path, body))
        if path == "/api/describe":
            return httpx.Response(200, json={
                "landmarks": [{"name": "plaza", "kind": "plaza", "at": [0, 0], "radius": 3.5}],
                "assets": [{"name": n, "role": a.get("role"), "at": [0, 0, 0], "size": [1, 1, 1],
                            **({"created_by": a["created_by"]} if a.get("created_by") else {})}
                           for n, a in self.assets.items() if not a.get("destroyed")],
                "destroyed": [{"name": n} for n, a in self.assets.items() if a.get("destroyed")],
                "extents": {"min": [-5, -5], "max": [5, 5]}})
        if path == "/api/validate":
            e = self.errors(body)
            return httpx.Response(200, json={"ok": not e, "errors": e, "exists": body.get("name") in self.assets,
                                             "summary": None if e else self.summary(body)})
        if path == "/api/preview" and method == "POST":
            if not authed:
                return httpx.Response(401, json={"error": "missing or wrong bearer token"})
            return httpx.Response(200, content=PNG, headers={
                "content-type": "image/png", "x-preview-info": json.dumps({"size": [1, 2, 1], "grid": 0.5, "parts": 2})})
        if path.startswith("/api/preview/"):
            name = path.rsplit("/", 1)[1]
            if name not in self.assets:
                return httpx.Response(404, json={"error": f'no asset "{name}"'})
            return httpx.Response(200, content=PNG, headers={"x-preview-info": "{}"})
        if path == "/api/assets" and method == "POST":
            if not authed:
                return httpx.Response(401, json={"error": "token"})
            if body["name"] in self.assets:
                return httpx.Response(409, json={"error": f'asset "{body["name"]}" already exists'})
            e = self.errors(body)
            if e:
                return httpx.Response(400, json={"error": "spec is invalid", "errors": e})
            self.assets[body["name"]] = body
            return httpx.Response(201, json={"ok": True, "name": body["name"], "summary": self.summary(body)})
        if path.endswith("/restore"):
            name = path.split("/")[3]
            a = self.assets[name]
            was = bool(a.pop("destroyed", None))
            return httpx.Response(200, json={"ok": True, "restored": was, "from": "world"})
        if path.startswith("/api/assets/"):
            name = path.rsplit("/", 1)[1]
            if method == "GET":
                if name not in self.assets:
                    return httpx.Response(404, json={"error": f'no asset "{name}"'})
                return httpx.Response(200, json={"ok": True, "spec": self.assets[name]})
            if not authed:
                return httpx.Response(401, json={"error": "token"})
            if name not in self.assets:
                return httpx.Response(404, json={"error": f'no asset "{name}"'})
            if method == "DELETE":
                del self.assets[name]
                return httpx.Response(200, json={"ok": True, "name": name})
            if method == "PUT":
                self.assets[name] = body
                return httpx.Response(200, json={"ok": True, "name": name, "summary": self.summary(body)})
        return httpx.Response(404, json={"error": "no route"})


@pytest.fixture
def world(monkeypatch, tmp_path):
    fw = FakeWorld()
    monkeypatch.setattr(ws, "TRANSPORT", httpx.MockTransport(fw.handler))
    monkeypatch.setattr(ws, "WORLD_URL", "http://world:8770")
    monkeypatch.setattr(ws, "WORLD_TOKEN", TOKEN)
    monkeypatch.setattr(ws, "VLM_URL", "http://vlm/v1")
    monkeypatch.setattr(ws, "VLM_API_KEY", "vlm-key")
    monkeypatch.setattr(ws, "PREVIEW_DIR", str(tmp_path / "previews"))
    monkeypatch.setattr(ws, "MEDIA_PREFIX", "/opt/data/reports/world")
    monkeypatch.setattr(ws, "PREVIEW_PUBLIC_URL", "https://reports/world")
    ws._creates.clear()
    ws._eval_seen.clear()
    return fw


def mailbox(name="red_mailbox", **kw):
    return {"name": name, "role": "prop", "placement": {"near": "plaza", "offset": [3, 0, 2]},
            "parts": [{"id": "post", "shape": "cylinder", "radius": 0.05, "height": 1},
                      {"id": "box", "shape": "box", "size": [0.3, 0.3, 0.5], "attach": {"to": "post", "anchor": "top"}}],
            **kw}


def test_parse_spec_is_lenient_about_strings_and_wrapping():
    assert ws._parse_spec(json.dumps(mailbox()))[0]["name"] == "red_mailbox"
    assert ws._parse_spec({"spec": mailbox()})[0]["name"] == "red_mailbox"
    assert ws._parse_spec({"spec": json.dumps(mailbox())})[0]["name"] == "red_mailbox"
    assert "not valid JSON" in ws._parse_spec("{name: oops")[1]
    assert "JSON object" in ws._parse_spec([1, 2])[1]


def test_describe_is_compact_and_marks_own_assets(world):
    world.assets["mine"] = mailbox("mine", created_by="hermes")
    d = ws.describe_world()
    assert d["landmarks"] == [{"name": "plaza", "kind": "plaza", "at": [0, 0], "radius": 3.5}]
    by = {a["name"]: a for a in d["assets"]}
    assert by["mine"]["yours"] is True and "yours" not in by["lamp_post"]
    assert ws.list_assets()["yours"] == ["mine"]
    g = ws.get_asset("mine")
    assert g["ok"] and g["yours"] and g["spec"]["parts"]
    assert ws.get_asset("lamp_post")["yours"] is False
    assert ws.get_asset("nope")["ok"] is False


def test_validate_bad_then_good(world):
    bad = ws.validate_spec({**mailbox(), "parts": []})
    assert bad["ok"] is False and "parts must be a non-empty list" in bad["errors"][0]
    assert "fix every error" in bad["next"]
    good = ws.validate_spec(json.dumps(mailbox()))  # stringified spec accepted
    assert good["ok"] is True and good["summary"]["parts"] == 2 and "render_preview" in good["next"]
    # validated as it will be stored, with the provenance stamp
    assert world.calls[-1][2]["created_by"] == "hermes"
    assert ws.validate_spec(mailbox("lamp_post"))["name_taken"]


def test_place_stamps_owner_and_handles_name_clash(world):
    r = ws.place_asset(mailbox())
    assert r["ok"] and world.assets["red_mailbox"]["created_by"] == "hermes"
    clash = ws.place_asset(mailbox())
    assert clash["ok"] is False and "already exists" in clash["error"] and "different name" in clash["next"]
    assert len(ws._creates) == 1, "a refused create gives its budget back"
    bad = ws.place_asset({**mailbox("x"), "parts": []})
    assert bad["errors"] and "fix EVERY error" in bad["next"]


def test_create_budget_per_hour(world, monkeypatch):
    monkeypatch.setattr(ws, "MAX_CREATES_PER_HOUR", 2)
    assert ws.place_asset(mailbox("a1"))["ok"] and ws.place_asset(mailbox("a2"))["ok"]
    r = ws.place_asset(mailbox("a3"))
    assert r["ok"] is False and "create limit" in r["error"]
    assert "a3" not in world.assets
    # an hour later the window has moved on
    assert ws._take_create_budget(now=ws._creates[-1] + 3601) is None


def test_update_and_remove_only_own_assets_unless_forced(world):
    ws.place_asset(mailbox())
    r = ws.update_asset("lamp_post", mailbox("lamp_post"))
    assert r["ok"] is False and "not built by you" in r["error"] and "force=true" in r["error"]
    assert ws.remove_asset("lamp_post")["ok"] is False
    # own asset: full replace, provenance kept even if the model drops it
    new = mailbox()
    new["parts"] = new["parts"][:1]
    assert ws.update_asset("red_mailbox", new)["ok"]
    assert world.assets["red_mailbox"]["created_by"] == "hermes"
    assert len(world.assets["red_mailbox"]["parts"]) == 1
    # forced: allowed, and the seed asset keeps having no creator
    assert ws.update_asset("lamp_post", mailbox("lamp_post"), force=True)["ok"]
    assert "created_by" not in world.assets["lamp_post"]
    assert ws.update_asset("lamp_post", mailbox("lamp_post"))["ok"] is False, "still needs force next time"


def test_remove_is_a_soft_delete_and_restorable(world):
    ws.place_asset(mailbox())
    r = ws.remove_asset("red_mailbox")
    assert r["ok"] and r["restorable"]
    method, path, body = world.calls[-1]
    assert (method, path) == ("PUT", "/api/assets/red_mailbox"), "never the permanent DELETE"
    assert body["destroyed"]["by"] == "hermes" and body["destroyed"]["at"].endswith("Z")
    assert ws.remove_asset("red_mailbox")["note"] == "already removed"
    assert ws.list_assets()["removed"] == ["red_mailbox"]
    assert ws.restore_asset("red_mailbox")["restored"] is True
    assert "destroyed" not in world.assets["red_mailbox"]
    # update over a removed asset brings it back too
    ws.remove_asset("red_mailbox")
    assert ws.update_asset("red_mailbox", mailbox())["ok"]
    assert "destroyed" not in world.assets["red_mailbox"]


def test_render_preview_saves_media_and_gets_critique(world, tmp_path):
    r = ws.render_preview(spec=mailbox(), intent="a red mailbox")
    assert r["ok"] and r["size_m"] == [1, 2, 1]
    assert r["image"].startswith("MEDIA:/opt/data/reports/world/red_mailbox-") and r["image"].endswith(".png")
    fname = r["image"].rsplit("/", 1)[1]
    assert (tmp_path / "previews" / fname).read_bytes() == PNG
    assert r["url"] == f"https://reports/world/{fname}"
    assert r["critique"].startswith("mostly")
    auth, body = world.vlm[-1]
    assert auth == "Bearer vlm-key" and body["model"] == "vlm-8b"
    text, img = body["messages"][0]["content"]
    assert "a red mailbox" in text["text"] and "0.5 m" in text["text"]
    assert base64.b64decode(img["image_url"]["url"].split(",", 1)[1]) == PNG
    # a placed asset by name; intent defaults to role + name
    r = ws.render_preview(name="lamp_post")
    assert r["ok"] and "lamp post" in world.vlm[-1][1]["messages"][0]["content"][0]["text"]
    assert ws.render_preview(name="nope")["ok"] is False
    assert ws.render_preview()["ok"] is False


def test_critique_is_fail_soft(world, monkeypatch):
    world.vlm_status = 503
    r = ws.render_preview(spec=mailbox())
    assert r["ok"] and r["image"] and r["critique"] is None and "unavailable" in r["critique_note"]
    monkeypatch.setattr(ws, "VLM_API_KEY", "")
    n = len(world.vlm)
    r = ws.render_preview(spec=mailbox())
    assert r["critique"] is None and "VLM_API_KEY" in r["critique_note"] and len(world.vlm) == n
    r = ws.render_preview(spec=mailbox(), critique=False)
    assert "critique_note" not in r


def test_preview_dir_unwritable_still_answers(world, monkeypatch, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setattr(ws, "PREVIEW_DIR", str(blocker / "sub"))
    r = ws.render_preview(name="lamp_post", critique=False)
    assert r["ok"] and "image" not in r and r["url"].endswith("/api/preview/lamp_post")


def test_preview_pruning_keeps_newest(world, monkeypatch, tmp_path):
    monkeypatch.setattr(ws, "PREVIEW_KEEP", 2)
    for i in range(4):
        media, _ = ws._save_preview(f"p{i}", PNG + bytes([i]))
        os.utime(tmp_path / "previews" / media.rsplit("/", 1)[1], (1000 + i, 1000 + i))
    assert sorted(f[:2] for f in os.listdir(tmp_path / "previews")) == ["p2", "p3"]


def test_writes_disabled_without_token(world, monkeypatch):
    monkeypatch.setattr(ws, "WORLD_TOKEN", "")
    for r in (ws.place_asset(mailbox()), ws.remove_asset("x"), ws.render_preview(spec=mailbox())):
        assert r["ok"] is False and "WORLD_TOKEN" in r["error"]
    assert ws.validate_spec(mailbox())["ok"], "reads still work"


def test_world_down_is_a_clear_error(world, monkeypatch):
    def boom(req):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(ws, "TRANSPORT", httpx.MockTransport(boom))
    r = ws.describe_world()
    assert r["ok"] is False and "unreachable" in r["error"]


def test_eval_sweep_deletes_old_eval_assets_only(world, monkeypatch):
    monkeypatch.setattr(ws, "EVAL_TTL_S", 100)
    ws.place_asset(mailbox("eval_mailbox"))
    ws.place_asset(mailbox("keep_me"))
    world.assets["eval_handmade"] = mailbox("eval_handmade")  # not ours: never swept
    t0 = ws._eval_seen["eval_mailbox"]
    assert ws.sweep_eval_assets(now=t0 + 50) == []
    assert ws.sweep_eval_assets(now=t0 + 101) == ["eval_mailbox"]
    assert set(world.assets) == {"lamp_post", "keep_me", "eval_handmade"}
    # removed (soft-deleted) eval assets are swept too
    ws.place_asset(mailbox("eval_2"))
    ws.remove_asset("eval_2")
    t1 = ws._eval_seen["eval_2"]
    assert ws.sweep_eval_assets(now=t1 + 101) == ["eval_2"]


def test_transport_security_lists_lan_host(monkeypatch):
    monkeypatch.setenv("WORLDSMITH_ALLOWED_HOSTS", "192.168.0.13:8772, ladybird:8772")
    s = ws.transport_security()
    assert s.enable_dns_rebinding_protection
    assert {"192.168.0.13:8772", "ladybird:8772", "127.0.0.1:*"} <= set(s.allowed_hosts)
