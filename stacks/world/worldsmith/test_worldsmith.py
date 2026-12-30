"""worldsmith MCP tools against a fake world API and a fake vision model.

Deps: pytest, httpx, mcp>=2 (skips without it; CI installs it). The fake world
mimics only what worldsmith relies on: the routes, status codes and response
shapes of stacks/world/server.mjs (docs/world.md "Write API"). The real
server is exercised end to end by hand (PR notes), and by its own tests.
"""
import hashlib
import base64
import json
import math
import os
import subprocess
import sys

import pytest

pytest.importorskip("mcp.server.mcpserver")  # mcp>=2
import httpx  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import worldsmith as ws  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\nfake"  # the world server's single-view preview
SHEET = b"\x89PNG\r\n\x1a\nsheet"  # the renderer's multi-view contact sheet
TOKEN = "t0k"


class FakeWorld:
    def __init__(self):
        self.assets = {"lamp_post": {"name": "lamp_post", "placement": {"near": "plaza"},
                                     "parts": [{"id": "pole", "shape": "cylinder", "radius": 0.1, "height": 3}]}}
        self.calls = []
        self.vlm = []  # bodies sent to the vision model
        self.vlm_reply = json.dumps({"score": 5, "matches_intent": True,
                                     "problems": ["the roof floats 0.5 m above the walls (front view)"],
                                     "fixes": ["attach the roof to the top of the walls"]})
        self.vlm_status = 200
        self.vlm_no_json_mode = False  # answer 400 to response_format, like an older backend
        self.render = []  # bodies sent to the multi-view renderer
        self.render_status = 200  # 0 = unreachable
        self.runs = []  # bodies sent to the code runner
        self.runner_reply = None
        self.runner_down = False
        self.embeds = []  # text lists sent to the meaning (CLIP text) service
        self.embed_down = False
        self.reads = []  # /reads_as bodies (image dropped)
        self.reads_top = None  # label that "wins" the reads-as check; None = the subject
        self.sizes = {}  # asset name -> [w, h, d]; 1 m cubes otherwise
        self.worlds = {}  # other worlds: id -> {"doc": top-level fields, "assets": {}}
        self.sheet_size = [1, 2, 1]  # the previewed object's [w, h, d]
        self.landmarks = {"plaza": {"at": [0, 0], "radius": 3.5, "kind": "plaza"},
                          "pond": {"at": [12, -8], "radius": 5, "kind": "pond"}}

    @staticmethod
    def errors(spec):
        errs = []
        if not spec.get("parts"):
            errs.append(f"{spec.get('name', 'asset')}: parts must be a non-empty list")
        if "created_by" in spec and spec["created_by"] != spec["created_by"].lower():
            errs.append("created_by must be a short id")
        return errs

    def summary(self, spec):
        """Position and footprint as server.mjs resolves a placement (spec.js
        resolveSpec): landmark + offset (its edge + 2 m without one), or at."""
        pl = spec.get("placement") or {}
        if "near" in pl:
            lm = self.landmarks.get(pl["near"]) or self.landmarks["plaza"]
            off = pl.get("offset") or [lm["radius"] + 2, 0, 0]
            at = [lm["at"][0] + off[0], off[1], lm["at"][1] + off[2]]
        else:
            off = pl.get("offset") or [0, 0, 0]
            at = [pl.get("at", [0, 0])[0] + off[0], off[1], pl.get("at", [0, 0])[1] + off[2]]
        w, h, d = self.sizes.get(spec.get("name"), [1, 1, 1])
        return {"parts": len(spec["parts"]), "body": "static", "at": at, "size": [w, h, d],
                "bbox": {"min": [at[0] - w / 2, at[1], at[2] - d / 2], "max": [at[0] + w / 2, at[1] + h, at[2] + d / 2]}}

    def runner(self, body):
        """The worldgen-runner: by default the script 'writes' a valid spec
        for the requested name; runner_reply overrides (dict or callable)."""
        self.runs.append(body)
        if self.runner_down:
            raise httpx.ConnectError("runner down")
        r = self.runner_reply
        if callable(r):
            r = r(body)
        if r is None:
            r = {"ok": True, "spec_json": json.dumps(mailbox(body["name"])), "stdout": "wrote it\n",
                 "exit_code": 0, "took_s": 0.4}
        return httpx.Response(200, json=r)

    @staticmethod
    def fake_vector(text, dim=12):
        """A deterministic stand-in for a CLIP text vector."""
        import random as _r
        rng = _r.Random(hashlib.sha256(text.encode()).hexdigest())
        return [rng.gauss(0.0, 1.0) for _ in range(dim)]

    def handler(self, req: httpx.Request):
        if req.url.host == "runner":
            return self.runner(json.loads(req.content))
        if req.url.host == "embed" and req.url.path == "/reads_as":
            if self.embed_down:
                raise httpx.ConnectError("snibbly down")
            body = json.loads(req.content)
            self.reads.append({k: v for k, v in body.items() if k != "image"})
            labels = body["labels"]
            top = self.reads_top or labels[0]
            rest = [x for x in labels if x != top]
            return httpx.Response(200, json={"model": "fake", "ranked": [[top, 0.7]] + [[x, 0.3 / len(rest)] for x in rest]})
        if req.url.host == "embed":
            if self.embed_down:
                raise httpx.ConnectError("snibbly down")
            texts = json.loads(req.content)["texts"]
            self.embeds.append(texts)
            return httpx.Response(200, json={"model": "fake", "vectors": [self.fake_vector(t) for t in texts]})
        if req.url.host == "vlm":
            body = json.loads(req.content)
            self.vlm.append((req.headers.get("authorization"), body))
            if self.vlm_no_json_mode and "response_format" in body:
                return httpx.Response(400, json={"error": "response_format not supported"})
            if self.vlm_status != 200:
                return httpx.Response(self.vlm_status, json={"error": "boom"})
            return httpx.Response(200, json={"choices": [{"message": {"content": self.vlm_reply}}]})
        if req.url.host == "render":
            if self.render_status == 0:
                raise httpx.ConnectError("renderer down")
            body = json.loads(req.content)
            self.render.append(body)
            if self.render_status != 200:
                return httpx.Response(self.render_status, json={"error": 'unknown view "diagonal"'})
            return httpx.Response(200, content=SHEET, headers={"x-preview-info": json.dumps(
                {"size": self.sheet_size, "grid": 0.5, "parts": len(body["spec"]["parts"]),
                 "views": body["views"], "tile": body["size"]})})
        path, method = req.url.path, req.method
        body = json.loads(req.content) if req.content else None
        authed = req.headers.get("authorization") == f"Bearer {TOKEN}"
        self.calls.append((method, path, body))
        if path == "/api/worlds":
            rows = [("main", "meadow", self.assets, True)] + [(k, w["doc"]["name"], w["assets"], False) for k, w in self.worlds.items()]
            return httpx.Response(200, json={"default": "main", "worlds": [
                {"id": i, "name": n, "default": d, "assets": len(a), "removed": 0, "landmarks": []} for i, n, a, d in rows]})
        if path.startswith("/api/worlds/"):  # the same routes on another world's assets
            wid, rest = path[len("/api/worlds/"):].split("/", 1)
            if wid not in self.worlds:
                return httpx.Response(404, json={"error": f'no world "{wid}"'})
            other = self.worlds[wid]
            if rest == "world":
                return httpx.Response(200, json={"version": 1, "world": {**other["doc"], "assets": list(other["assets"].values())}})
            mine, self.assets = self.assets, other["assets"]
            marks, self.landmarks = self.landmarks, other.get("landmarks", self.landmarks)
            try:
                return self.handler(httpx.Request(method, f"http://world:8770/api/{rest}", headers=req.headers, content=req.content))
            finally:
                self.assets, self.landmarks = mine, marks
        if path == "/api/world":  # the stored document: blob refs as stored, created_by stamps
            return httpx.Response(200, json={"version": 1, "world": {"assets": list(self.assets.values())}})
        if path == "/api/describe":
            return httpx.Response(200, json={
                "landmarks": [{"name": k, **lm} for k, lm in self.landmarks.items()],
                "assets": [{"name": n, "role": a.get("role"), **self.summary(a),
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
                spec = self.assets[name]
                return httpx.Response(200, json={"ok": True, "spec": spec, "summary": {
                    **self.summary(spec), "triangles": 6184}})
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
    monkeypatch.setattr(ws, "RENDER_URL", "http://render:8771")
    monkeypatch.setattr(ws, "RUNNER_URL", "http://runner:8773")
    monkeypatch.setattr(ws, "MEANING_URL", "http://embed/embed")
    monkeypatch.setattr(ws, "READS_AS_URL", "http://embed/reads_as")
    ws._meaning_refs.clear()
    ws._meaning_cache.clear()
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
    assert d["landmarks"][0] == {"name": "plaza", "kind": "plaza", "at": [0, 0], "radius": 3.5}
    assert [lm["name"] for lm in d["landmarks"]] == ["plaza", "pond"]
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


def test_render_preview_multi_view_sheet_and_scored_critique(world, tmp_path):
    r = ws.render_preview(spec=mailbox(), intent="a red mailbox")
    assert r["ok"] and r["size_m"] == [1, 2, 1] and r["views"] == ["front", "three_quarter", "top"]
    # validated by the world server first, then drawn by the renderer as a sheet
    assert ("POST", "/api/validate") in [(m, p) for m, p, _ in world.calls]
    sent = world.render[-1]
    assert sent["views"] == ["front", "three_quarter", "top"] and sent["size"] == 384
    assert sent["spec"]["created_by"] == "hermes"
    assert r["image"].startswith("MEDIA:/opt/data/reports/world/red_mailbox-") and r["image"].endswith(".png")
    fname = r["image"].rsplit("/", 1)[1]
    assert (tmp_path / "previews" / fname).read_bytes() == SHEET
    assert r["url"] == f"https://reports/world/{fname}"
    # structured critique, handed back as compact text plus the bare score
    assert r["score"] == 5
    assert r["critique"].splitlines() == [
        "score 5/10; looks like the intent: yes",
        "problems: the roof floats 0.5 m above the walls (front view)",
        "fixes: attach the roof to the top of the walls"]
    assert "below 7" in r["next"] and "preview 1" in r["next"] and r["preview_round"] == 1
    assert set(r["took_s"]) == {"render", "total"}
    auth, body = world.vlm[-1]
    assert auth == "Bearer vlm-key" and body["model"] == "vlm-8b"
    assert body["temperature"] <= 0.2 and body["response_format"] == {"type": "json_object"}
    text, img = body["messages"][0]["content"]
    t = text["text"]
    assert "Intent: a red mailbox" in t and "0.5 m" in t and "front, three_quarter, top" in t
    assert '"score"' in t and '"matches_intent"' in t and '"fixes"' in t
    assert base64.b64decode(img["image_url"]["url"].split(",", 1)[1]) == SHEET
    # a placed asset by name: its stored spec goes to the renderer; intent
    # defaults to role + name
    r = ws.render_preview(name="lamp_post", views="front, side")
    assert r["ok"] and world.render[-1]["views"] == ["front", "side"]
    assert world.render[-1]["spec"]["name"] == "lamp_post"
    assert "lamp post" in world.vlm[-1][1]["messages"][0]["content"][0]["text"]
    assert ws.render_preview(name="nope")["ok"] is False
    assert ws.render_preview()["ok"] is False


def test_render_preview_refuses_an_invalid_spec_before_rendering(world):
    r = ws.render_preview(spec={**mailbox(), "parts": []})
    assert r["ok"] is False and "parts must be a non-empty list" in r["errors"][0]
    assert world.render == [] and world.vlm == []


def test_render_preview_bad_view_is_a_clear_error(world):
    world.render_status = 422
    r = ws.render_preview(spec=mailbox(), views=["diagonal"])
    assert r["ok"] is False and "unknown view" in r["error"]


def test_renderer_down_falls_back_to_single_view(world):
    world.render_status = 0
    r = ws.render_preview(spec=mailbox(), intent="a red mailbox")
    assert r["ok"] and "single 3/4 view" in r["note"] and r["views"] == ["three_quarter"]
    assert ("POST", "/api/preview") in [(m, p) for m, p, _ in world.calls]
    # the critique is told what it is looking at
    assert "front-right and slightly above" in world.vlm[-1][1]["messages"][0]["content"][0]["text"]
    r = ws.render_preview(name="lamp_post", critique=False)
    assert r["ok"] and world.calls[-1][1] == "/api/preview/lamp_post"


@pytest.mark.parametrize("reply,score,mi,problems", [
    ('{"score": 8, "matches_intent": true, "problems": [], "fixes": []}', 8, True, []),
    ('```json\n{"score": "6/10", "matches_intent": "no", "problems": "roof floats; door too small"}\n```',
     6, False, ["roof floats", "door too small"]),
    ('Sure! Here it is: {"score": 11.4, "problems": ["1. tiny chimney"]} hope that helps', 10, None,
     ["tiny chimney"]),
    ('<think>{"score": 1}</think>{"score": 3, "matches_intent": false}', 3, False, []),
    ('{"score": true, "matches_intent": 1}', None, None, []),
])
def test_parse_critique_is_forgiving(reply, score, mi, problems):
    c = ws.parse_critique(reply)
    assert (c["score"], c["matches_intent"], c["problems"]) == (score, mi, problems)
    assert "raw" not in c


def test_unparseable_critique_comes_back_as_text(world):
    world.vlm_reply = "mostly\n- the roof floats"
    r = ws.render_preview(spec=mailbox())
    assert r["ok"] and r["critique"].startswith("mostly") and r["score"] is None
    assert "fix the spec" in r["next"]


def test_backend_without_json_mode_is_retried_plain(world):
    world.vlm_no_json_mode = True
    r = ws.render_preview(spec=mailbox())
    assert r["score"] == 5
    assert "response_format" in world.vlm[-2][1] and "response_format" not in world.vlm[-1][1]


def test_critique_is_fail_soft(world, monkeypatch):
    world.vlm_status = 503
    r = ws.render_preview(spec=mailbox())
    assert r["ok"] and r["image"] and r["critique"] is None and "unavailable" in r["critique_note"]
    assert "score" not in r
    monkeypatch.setattr(ws, "VLM_API_KEY", "")
    n = len(world.vlm)
    r = ws.render_preview(spec=mailbox())
    assert r["critique"] is None and "VLM_API_KEY" in r["critique_note"] and len(world.vlm) == n
    r = ws.render_preview(spec=mailbox(), critique=False)
    assert "critique_note" not in r


def test_rounds_count_and_stop_after_two_fix_rounds(world):
    for i in (1, 2):
        r = ws.render_preview(spec=mailbox(), intent="a red mailbox")
        assert r["preview_round"] == i and "below 7" in r["next"]
    r = ws.render_preview(spec=mailbox(), intent="a red mailbox")
    assert r["preview_round"] == 3 and "last fix round" in r["next"]
    world.vlm_reply = json.dumps({"score": 8, "matches_intent": True, "problems": [], "fixes": []})
    r = ws.render_preview(spec=mailbox(), intent="a red mailbox")
    assert "scores well" in r["next"]
    # placing resets the count: the next preview is an edit's first round
    ws.place_asset(mailbox())
    assert ws.render_preview(spec=mailbox())["preview_round"] == 1


def test_brief_is_saved_reused_and_shown_on_get_asset(world, tmp_path):
    brief = "Concept: a cheerful village mailbox.\nPalette: red box, dark wood post."
    r = ws.render_preview(spec=mailbox(), intent="a red mailbox", brief=brief)
    assert r["brief_saved"]
    saved = json.loads((tmp_path / "previews" / "red_mailbox.brief.json").read_text(encoding="utf-8"))
    assert saved["brief"] == brief and saved["intent"] == "a red mailbox"
    assert "Designer's brief:\nConcept: a cheerful village mailbox." in world.vlm[-1][1]["messages"][0]["content"][0]["text"]
    ws.place_asset(mailbox())
    g = ws.get_asset("red_mailbox")
    assert g["brief"] == brief and g["intent"] == "a red mailbox"
    # a later edit's preview without brief/intent still judges against them
    r = ws.render_preview(spec=mailbox())
    t = world.vlm[-1][1]["messages"][0]["content"][0]["text"]
    assert "Intent: a red mailbox" in t and "village mailbox" in t and "brief_saved" not in r
    assert "brief" not in ws.get_asset("lamp_post")
    ws.save_brief("../escape", "x")  # never a path outside the dir
    assert not (tmp_path / "escape.brief.json").exists()


def test_gallery_page_lists_builds_and_escapes(world, tmp_path):
    ws.render_preview(spec=mailbox(), intent="a <b>red</b> mailbox", brief="Concept: <script>x</script>")
    page = (tmp_path / "previews" / "index.html").read_text(encoding="utf-8")
    assert "red_mailbox" in page and "5/10" in page and "&lt;script&gt;" in page and "<script>" not in page
    assert "the roof floats" in page
    g = json.loads((tmp_path / "previews" / "gallery.json").read_text(encoding="utf-8"))
    assert g[0]["name"] == "red_mailbox" and g[0]["status"] == "preview" and g[0]["image"].endswith(".png")
    ws.place_asset(mailbox())
    page = (tmp_path / "previews" / "index.html").read_text(encoding="utf-8")
    assert "placed" in page and "preview.html?name=red_mailbox" in page
    ws.remove_asset("red_mailbox")
    assert json.loads((tmp_path / "previews" / "gallery.json").read_text())[0]["status"] == "removed"
    ws.restore_asset("red_mailbox")
    assert json.loads((tmp_path / "previews" / "gallery.json").read_text())[0]["status"] == "placed"
    # seed assets previewed, or edited with force, never get a card
    ws.render_preview(name="lamp_post")
    ws.update_asset("lamp_post", mailbox("lamp_post"), force=True)
    assert [e["name"] for e in json.loads((tmp_path / "previews" / "gallery.json").read_text())] == ["red_mailbox"]


def test_gallery_score_is_the_latest_previews(world, tmp_path):
    ws.render_preview(spec=mailbox())
    world.vlm_status = 503  # next preview has no critique: the old 5/10 must not linger
    ws.render_preview(spec=mailbox())
    g = json.loads((tmp_path / "previews" / "gallery.json").read_text())[0]
    assert g["score"] is None and g["problems"] is None and g["rounds"] == 2 and g["previewed_at"]


def test_gallery_keeps_newest_and_its_images_survive_pruning(world, monkeypatch, tmp_path):
    monkeypatch.setattr(ws, "GALLERY_KEEP", 2)
    monkeypatch.setattr(ws, "PREVIEW_KEEP", 1)
    for n in ("a1", "a2", "a3"):
        ws.render_preview(spec=mailbox(n), critique=False)
    g = json.loads((tmp_path / "previews" / "gallery.json").read_text())
    assert [e["name"] for e in g] == ["a3", "a2"]
    for e in g:
        assert (tmp_path / "previews" / e["image"]).exists()


def test_compare_previews_picks_the_best(world, tmp_path):
    world.vlm_reply = json.dumps({"best": "B", "scores": {"A": 4, "B": 8}, "reasons": "B has a proper roof",
                                  "problems_of_best": ["door slightly small"]})
    a, b = mailbox("well_a"), mailbox("well_b")
    r = ws.compare_previews([a, json.dumps(b)], intent="a stone well", brief="Concept: rustic well")
    assert r["ok"] and r["best"] == "B" and r["reasons"] == "B has a proper roof"
    assert [c["score"] for c in r["candidates"]] == [4, 8]
    assert all(c["image"].startswith("MEDIA:") for c in r["candidates"])
    assert len(world.render) == 2
    content = world.vlm[-1][1]["messages"][0]["content"]
    assert [p["type"] for p in content].count("image_url") == 2
    assert "Candidate B:" in [p.get("text") for p in content]
    g = json.loads((tmp_path / "previews" / "gallery.json").read_text())
    assert g[0]["name"] == "well_b" and g[0]["score"] == 8
    assert ws.load_brief("well_b")["brief"] == "Concept: rustic well"


def test_compare_previews_bounds_and_fail_soft(world):
    assert ws.compare_previews([mailbox()], intent="x")["ok"] is False
    assert ws.compare_previews([mailbox()] * 4, intent="x")["ok"] is False
    bad = ws.compare_previews([mailbox("a"), {**mailbox("b"), "parts": []}], intent="x")
    assert bad["ok"] is False and "candidate B" in bad["error"]
    world.vlm_status = 503
    r = ws.compare_previews([mailbox("a"), mailbox("b")], intent="x")
    assert r["ok"] and r["best"] is None and "unavailable" in r["critique_note"] and len(r["candidates"]) == 2
    world.vlm_status = 200
    world.vlm_reply = json.dumps({"scores": {"A": 3, "B": 6}})  # no letter: top score wins
    assert ws.compare_previews([mailbox("a"), mailbox("b")], intent="x")["best"] == "B"


def test_preview_dir_unwritable_still_answers(world, monkeypatch, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setattr(ws, "PREVIEW_DIR", str(blocker / "sub"))
    r = ws.render_preview(name="lamp_post", critique=False)
    assert r["ok"] and "image" not in r and r["url"].endswith("/api/preview/lamp_post")
    assert ws.place_asset(mailbox())["ok"], "no gallery is not an error"


def test_preview_pruning_keeps_newest(world, monkeypatch, tmp_path):
    monkeypatch.setattr(ws, "PREVIEW_KEEP", 2)
    for i in range(4):
        media, _, _ = ws._save_preview(f"p{i}", PNG + bytes([i]))
        os.utime(tmp_path / "previews" / media.rsplit("/", 1)[1], (1000 + i, 1000 + i))
    assert sorted(f[:2] for f in os.listdir(tmp_path / "previews")) == ["p2", "p3"]


def test_writes_disabled_without_token(world, monkeypatch):
    monkeypatch.setattr(ws, "WORLD_TOKEN", "")
    for r in (ws.place_asset(mailbox()), ws.remove_asset("x")):
        assert r["ok"] is False and "WORLD_TOKEN" in r["error"]
    assert ws.validate_spec(mailbox())["ok"], "reads still work"
    # previews are not writes: the renderer needs no token...
    assert ws.render_preview(spec=mailbox(), critique=False)["ok"]
    # ...but the world server's fallback preview of an unsaved spec does
    world.render_status = 0
    r = ws.render_preview(spec=mailbox(), critique=False)
    assert r["ok"] is False and "WORLD_TOKEN" in r["error"]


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
    # its brief goes, its gallery card is marked, and the next night's build
    # under the same name counts its previews from 1 again
    ws.render_preview(spec=mailbox("eval_3"), brief="Concept: test")
    ws.place_asset(mailbox("eval_3"))
    ws.sweep_eval_assets(now=ws._eval_seen["eval_3"] + 101)
    assert ws.load_brief("eval_3") == {}
    assert ws._gallery_get("eval_3")["status"] == "swept"
    assert ws.render_preview(spec=mailbox("eval_3"))["preview_round"] == 1


# ---------------------------------------------------------------- code mode

def gen_write(name, spec=None, text=None, source="print('generator')\n"):
    """What a generator script in the sandbox leaves in /reports/world/gen."""
    d = os.path.join(ws.PREVIEW_DIR, "gen")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, f"{name}.spec.json"), "w", encoding="utf-8", newline="\n") as f:
        f.write(text if text is not None else json.dumps(spec if spec is not None else mailbox(name)))
    if source is not None:
        with open(os.path.join(d, f"{name}.py"), "w", encoding="utf-8", newline="\n") as f:
            f.write(source)
    return d


def test_validate_file_reads_gen_spec_by_name(world):
    gen_write("gen_box")
    r = ws.validate_file("gen_box")
    assert r["ok"] and "preview_from_file" in r["next"]
    assert world.calls[-1][2]["name"] == "gen_box" and world.calls[-1][2]["created_by"] == "hermes"
    # what a model might pass instead of the bare name
    assert ws.validate_file("gen_box.spec.json")["ok"]
    assert ws.validate_file("/reports/world/gen/gen_box.spec.json")["ok"]
    # a spec without a name takes the file's
    gen_write("nameless", {k: v for k, v in mailbox().items() if k != "name"})
    assert ws.validate_file("nameless")["ok"]


def test_file_tools_refuse_paths_and_traversal(world, tmp_path):
    secret = tmp_path / "secret.spec.json"
    secret.write_text(json.dumps(mailbox("secret")))
    gen_write("ok_one")
    for bad in ["../secret", "..", "../../etc/passwd", "a/b", "gen/ok_one", "/etc/passwd", "OK_ONE", "",
                "ok one", "x" * 41, "..\\secret", "/reports/world/gen/../secret"]:
        for tool in (ws.validate_file, ws.preview_from_file, ws.place_from_file, ws.update_from_file):
            r = tool(bad)
            assert r["ok"] is False and "name must be the asset name" in r["error"], (tool.__name__, bad, r)
    assert "secret" not in json.dumps(world.calls), "nothing outside gen/ was ever read or sent"


def test_file_tools_refuse_symlinks(world, tmp_path):
    d = gen_write("real_one")
    target = tmp_path / "environ"
    target.write_text("WORLD_TOKEN=t0k\n")
    try:
        os.symlink(target, os.path.join(d, "linked.spec.json"))
    except (OSError, NotImplementedError):
        pytest.skip("no symlink permission on this platform")
    r = ws.validate_file("linked")
    assert r["ok"] is False and "not a regular file" in r["error"] and "t0k" not in json.dumps(r)


def test_file_tools_fix_it_errors(world, monkeypatch):
    r = ws.validate_file("nothing_yet")
    assert r["ok"] is False and r["error"] == "no /reports/world/gen/nothing_yet.spec.json"
    assert "python3 /reports/world/gen/nothing_yet.py" in r["next"]
    gen_write("other_thing")
    assert "other_thing.spec.json" in ws.validate_file("nothing_yet")["next"], "lists what IS there"
    gen_write("half", text='{"name": "half", "parts": [')
    r = ws.validate_file("half")
    assert "not valid JSON" in r["error"] and "spec.write" in r["next"]
    gen_write("wrong_name", mailbox("someone_else"))
    assert 'named "someone_else"' in ws.validate_file("wrong_name")["error"]
    monkeypatch.setattr(ws, "MAX_FILE_BYTES", 50)
    r = ws.validate_file("other_thing")
    assert r["ok"] is False and "limit" in r["error"]
    monkeypatch.setattr(ws, "MAX_FILE_BYTES", 4 * 1024 * 1024)
    gen_write("broken", {**mailbox("broken"), "parts": []})
    r = ws.validate_file("broken")
    assert r["ok"] is False and r["errors"] and "fix your script /reports/world/gen/broken.py" in r["next"]


def test_preview_from_file_renders_critiques_and_links_generator(world):
    gen_write("gen_tower", source="# my generator\nprint('tower')\n")
    r = ws.preview_from_file("gen_tower", intent="a tower", brief="Concept: tall")
    assert r["ok"] and r["image"].startswith("MEDIA:/opt/data/reports/world/gen_tower-")
    assert r["score"] == 5 and world.render[-1]["spec"]["name"] == "gen_tower"
    # below 7: the next step is about the SCRIPT, not JSON
    assert "edit your script /reports/world/gen/gen_tower.py" in r["next"] and "preview_from_file" in r["next"]
    src = os.path.join(ws.PREVIEW_DIR, "gen_tower.gen.py.txt")
    assert open(src, encoding="utf-8").read().startswith("# my generator")
    assert r["generator"] == "https://reports/world/gen_tower.gen.py.txt"
    g = ws._gallery_get("gen_tower")
    assert g["source"] == "gen_tower.gen.py.txt" and g["spec_hash"]
    page = open(os.path.join(ws.PREVIEW_DIR, "index.html"), encoding="utf-8").read()
    assert 'href="gen_tower.gen.py.txt">generator</a>' in page


def test_place_from_file_previews_unseen_versions_first(world):
    gen_write("gen_maze")
    r = ws.place_from_file("gen_maze", intent="a maze")
    assert r["ok"] and world.assets["gen_maze"]["created_by"] == "hermes"
    assert len(world.render) == 1 and r["score"] == 5 and r["image"].startswith("MEDIA:")
    assert "it's placed, but the critique scored 5/10" in r["next"] and "update_from_file" in r["next"]
    assert ws._gallery_get("gen_maze")["status"] == "placed"
    # already previewed in exactly this form: no second render
    gen_write("gen_two")
    ws.preview_from_file("gen_two", intent="two")
    n = len(world.render)
    r = ws.place_from_file("gen_two")
    assert r["ok"] and len(world.render) == n and "image" not in r
    # taken name -> update_from_file
    r = ws.place_from_file("gen_two")
    assert r["ok"] is False and 'update_from_file(name="gen_two")' in r["next"]


def test_update_from_file_replaces_own_asset_only(world):
    gen_write("gen_upd")
    ws.place_from_file("gen_upd", critique=False)
    gen_write("gen_upd", {**mailbox("gen_upd"), "role": "bigger"})
    r = ws.update_from_file("gen_upd")
    assert r["ok"] and world.assets["gen_upd"]["role"] == "bigger"
    assert world.assets["gen_upd"]["created_by"] == "hermes"
    gen_write("lamp_post", mailbox("lamp_post"))
    r = ws.update_from_file("lamp_post")
    assert r["ok"] is False and "not built by you" in r["error"]


def test_eval_sweep_removes_generated_files(world, monkeypatch):
    monkeypatch.setattr(ws, "EVAL_TTL_S", 100)
    d = gen_write("eval_maze")
    ws.place_from_file("eval_maze", critique=False)
    ws.sweep_eval_assets(now=ws._eval_seen["eval_maze"] + 101)
    assert not os.path.exists(os.path.join(d, "eval_maze.spec.json"))
    assert not os.path.exists(os.path.join(d, "eval_maze.py"))


def test_gen_dir_is_pruned_to_newest(world, monkeypatch):
    monkeypatch.setattr(ws, "GEN_KEEP", 2)
    for i, n in enumerate(["old_a", "old_b", "new_c"]):
        d = gen_write(n)
        t = 1_000_000 + i * 100
        os.utime(os.path.join(d, f"{n}.spec.json"), (t, t))
    ws._prune_gen()
    assert sorted(f for f in os.listdir(d) if f.endswith(".spec.json")) == ["new_c.spec.json", "old_b.spec.json"]
    assert not os.path.exists(os.path.join(d, "old_a.py"))


# ---------------------------------------------------------------- build_from_code

CODE = ("from worldgen import spec as S, blob as B\n"
        "# PLAN: two stacked pieces\n"
        "S.write(S.asset('{n}', [S.box('b', [1, 1, 1], '#888888')], near='plaza'))\n")


def test_build_from_code_runs_validates_previews_in_one_call(world):
    text = ws.build_from_code("orb_stack", CODE.format(n="orb_stack"), intent="a stack of orbs",
                              brief="PLAN: SDF spheres, 3 sizes")
    lines = text.splitlines()
    assert lines[0].startswith("BUILT orb_stack: 2 parts") and "not placed yet" in lines[0]
    media = [l for l in lines if l.startswith("MEDIA:")]
    assert len(media) == 1 and media[0].startswith("MEDIA:/opt/data/reports/world/orb_stack-"), "own line, as is"
    assert "critique (round 1): score 5/10" in text and "fixes: attach the roof" in text
    assert "edit the code per the fixes" in text and "round 1 of 3" in text
    # the runner got the code, the name and the timeout; nothing secret
    body = world.runs[-1]
    assert body == {"name": "orb_stack", "code": CODE.format(n="orb_stack"), "timeout_s": ws.RUN_TIMEOUT_S}
    # the code is kept: gen/<name>.py (eval own_code), the gallery's generator link
    gen = os.path.join(ws.PREVIEW_DIR, "gen")
    assert open(os.path.join(gen, "orb_stack.py"), encoding="utf-8").read() == CODE.format(n="orb_stack")
    assert os.path.exists(os.path.join(gen, "orb_stack.spec.json"))
    assert ws._gallery_get("orb_stack")["source"] == "orb_stack.gen.py.txt"
    assert ws._gallery_get("orb_stack")["brief"] == "PLAN: SDF spheres, 3 sizes"
    assert "orb_stack" not in world.assets
    # a good score: the next step is placing exactly this build, no re-run
    world.vlm_reply = json.dumps({"score": 8, "matches_intent": True, "problems": [], "fixes": []})
    d = ws._build("orb_stack", CODE.format(n="orb_stack"), intent="a stack of orbs")
    assert d["ok"] and d["score"] == 8 and 'place_from_file(name="orb_stack")' in d["next"]
    n = len(world.render)
    assert ws.place_from_file("orb_stack")["ok"] and len(world.render) == n, "previewed already: no re-render"


def test_build_from_code_places_from_the_threshold_up(world, monkeypatch):
    monkeypatch.setattr(ws, "PLACE_MIN_SCORE", 5)
    d = ws._build("eval_orbs", CODE.format(n="eval_orbs"), intent="orbs", place=True)
    assert d["ok"] and d["placed"] and world.assets["eval_orbs"]["created_by"] == "hermes"
    assert "eval_orbs" in ws._eval_seen and ws._gallery_get("eval_orbs")["status"] == "placed"
    assert "PLACED" in ws.build_text(d)
    # below the threshold: built, previewed, NOT placed -- unless forced
    world.vlm_reply = json.dumps({"score": 3, "matches_intent": False, "problems": ["flat"], "fixes": ["add depth"]})
    d = ws._build("low_one", CODE.format(n="low_one"), intent="x", place=True)
    assert d["ok"] and not d["placed"] and "NOT placed" in d["next"] and "low_one" not in world.assets
    d = ws._build("low_one", CODE.format(n="low_one"), intent="x", place=True, force=True)
    assert d["placed"] and "low_one" in world.assets
    # rebuilding an own asset replaces it
    world.vlm_reply = json.dumps({"score": 8})
    world.runner_reply = lambda b: {"ok": True, "spec_json": json.dumps({**mailbox(b["name"]), "role": "v2"})}
    d = ws._build("low_one", CODE.format(n="low_one"), intent="x", place=True)
    assert d["placed"] and world.assets["low_one"]["role"] == "v2"
    # someone else's name: refused, not overwritten
    d = ws._build("lamp_post", CODE.format(n="lamp_post"), intent="x", place=True)
    assert d["ok"] is False and "not yours" in d["error"] and "parts" in world.assets["lamp_post"]


def test_build_from_code_crash_returns_the_traceback(world):
    world.runner_reply = {"ok": False, "exit_code": 1, "line": 3,
                          "error": "the script failed at line 3: NameError: name 'undefined_thing' is not defined",
                          "traceback": ('Traceback (most recent call last):\n  File "crashy.py", line 3, in <module>\n'
                                        "    y = undefined_thing\nNameError: name 'undefined_thing' is not defined"),
                          "stdout": "starting\n"}
    text = ws.build_from_code("crashy", "y = undefined_thing\n", intent="x")
    assert text.startswith("FAILED at run: the script failed at line 3: NameError")
    assert 'File "crashy.py", line 3' in text and "script output (end):\nstarting" in text
    assert "fix the code (line 3) and call build_from_code again with the WHOLE corrected script" in text
    assert "MEDIA:" not in text and not world.render, "nothing rendered"
    assert open(os.path.join(ws.PREVIEW_DIR, "gen", "crashy.py"), encoding="utf-8").read() == "y = undefined_thing\n"


def test_build_from_code_timeout_and_oversize_come_back_as_fix_its(world):
    world.runner_reply = {"ok": False, "timed_out": True,
                          "error": "the script ran longer than 60 s and was stopped: lower the resolution"}
    text = ws.build_from_code("slow_one", "while True: pass\n", intent="x")
    assert "FAILED at run: the script ran longer than 60 s" in text and "fix the code" in text
    world.runner_reply = {"ok": False, "error": "the spec is 9000 KB, over the world's 4096 KB limit"}
    assert "over the world's 4096 KB limit" in ws.build_from_code("big_one", "x = 1\n", intent="x")


@pytest.mark.parametrize("code", [
    "from worldgen import spec as S, maze\n",
    "from worldgen import (spec as S,\n    creatures)\n",
    "import recipes\n",
    "from recipes.maze import backtracker\n",
    "from worldgen.architecture import tower\n",
    "import worldgen.fractals as F\n",
    "import importlib\nm = importlib.import_module('worldgen.surfaces')\n",
])
def test_build_from_code_refuses_non_toolkit_imports_without_running(world, code):
    d = ws._build("copycat", code, intent="x")
    assert d["ok"] is False and d["stage"] == "check" and "was not run" in d["error"], d
    assert not world.runs, "the runner never saw it"


def test_toolkit_imports_and_syntax_errors(world):
    assert ws.code_problems("from worldgen import spec as S, geometry as G, blob, lsystem, noise, grid, color\n"
                            "import worldgen.accel\nfrom worldgen.spec import box\nimport numpy as np\n") == []
    d = ws._build("typo", "def f(:\n  pass\n", intent="x")
    assert d["ok"] is False and "syntax error" in d["error"] and "line 1" in d["error"] and not world.runs


def test_build_from_code_runner_down_and_bad_names(world):
    world.runner_down = True
    d = ws._build("fine_name", CODE.format(n="fine_name"), intent="x")
    assert d["ok"] is False and "runner is unreachable" in d["error"] and "next" not in d
    for bad in ("../x", "Bad", "", "a/b"):
        assert ws._build(bad, "x=1", intent="x")["ok"] is False
    assert "empty" in ws._build("ok_name", "   ", intent="x")["error"]


def test_build_from_code_validation_and_anti_copy(world):
    world.runner_reply = lambda b: {"ok": True, "spec_json": json.dumps({**mailbox(b["name"]), "parts": []})}
    d = ws._build("empty_parts", "x = 1\n", intent="x")
    assert d["stage"] == "validate" and d["errors"] and "fix the code" in d["next"]
    showcase(world)
    world.runner_reply = lambda b: {"ok": True, "spec_json": json.dumps(
        {**mailbox(b["name"]), "parts": [{"id": "s", "shape": "mesh", "blob": BLOB}]})}
    d = ws._build("stolen", "x = 1\n", intent="x", place=True)
    assert d["ok"] is False and d["copied"] and "never copy" in d["next"] and "stolen" not in world.assets
    # a script that wrote another name
    world.runner_reply = lambda b: {"ok": True, "spec_json": json.dumps(mailbox("someone_else"))}
    d = ws._build("my_name", "x = 1\n", intent="x")
    assert d["ok"] is False and 'named "someone_else"' in d["error"]


def test_deny_peers_refuses_the_runner(monkeypatch):
    import asyncio
    calls = []

    async def app(scope, receive, send):
        calls.append(scope["client"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    monkeypatch.setattr(ws.socket, "getaddrinfo",
                        lambda h, p: [(2, 1, 6, "", ("172.20.0.5", 0))] if h == "worldgen-runner" else [])
    mw = ws.DenyPeers(app, ["worldgen-runner"])

    def hit(ip):
        sent = []

        async def send(m):
            sent.append(m)
        asyncio.run(mw({"type": "http", "client": (ip, 5555)}, None, send))
        return sent[0]["status"]
    assert hit("172.20.0.5") == 403 and hit("192.168.0.13") == 200
    assert calls == [("192.168.0.13", 5555)]


def test_tool_names_everywhere_are_the_runtime_ones():
    src = open(ws.__file__, encoding="utf-8").read()
    assert "mcp_worldsmith_" not in src
    assert "mcp__worldsmith__draw_curves" in ws.server.instructions
    assert "tool_call" in ws.server.instructions and "tool_search" in ws.server.instructions


def test_transport_security_lists_lan_host(monkeypatch):
    monkeypatch.setenv("WORLDSMITH_ALLOWED_HOSTS", "192.168.0.13:8772, ladybird:8772")
    s = ws.transport_security()
    assert s.enable_dns_rebinding_protection
    assert {"192.168.0.13:8772", "ladybird:8772", "127.0.0.1:*"} <= set(s.allowed_hosts)


# ---------------------------------------------------------------- anti-copy

BLOB = "ab" * 32
KLEIN_V = [[round(i * 0.01, 3), round((i * 7 % 13) * 0.1, 3), 0.5] for i in range(300)]  # > 1 KB of bulk data
KLEIN_F = [[i, i + 1, i + 2] for i in range(298)]


def showcase(world):
    """A non-Hermes showcase asset: one part stored as a blob ref, one with
    big inline data (seeded by hand), one small inline part."""
    world.assets["klein_bottle"] = {
        "name": "klein_bottle", "role": "sculpture", "placement": {"near": "plaza"},
        "parts": [{"id": "surface", "shape": "mesh", "blob": BLOB, "at": [0, 4.2, 0]},
                  {"id": "inline", "shape": "mesh", "vertices": KLEIN_V, "faces": KLEIN_F},
                  {"id": "base", "shape": "cylinder", "radius": 1.2, "height": 1.8}]}


def test_get_asset_shows_only_a_summary_of_other_assets(world):
    showcase(world)
    g = ws.get_asset("klein_bottle")
    assert g["ok"] and g["yours"] is False and "spec" not in g
    assert g["summary"]["parts"] == 3 and g["summary"]["triangles"] == 6184 and "bbox" in g["summary"]
    assert "never copy" in g["note"] and "update_asset" not in g["note"]
    dumped = json.dumps(g)
    for leak in (BLOB, "vertices", "faces", "blob", "surface"):
        assert leak not in dumped, leak
    # the user asked to change THAT asset: the spec, with a warning
    f = ws.get_asset("klein_bottle", force=True)
    assert f["spec"]["parts"][0]["blob"] == BLOB and "same asset" in f["note"]
    # own builds: full spec as before, no note
    ws.place_asset(mailbox("mine"))
    m = ws.get_asset("mine")
    assert m["yours"] and m["spec"]["parts"] and "note" not in m


def test_describe_and_list_never_leak_geometry(world):
    showcase(world)
    for out in (ws.describe_world(), ws.list_assets()):
        dumped = json.dumps(out)
        assert "klein_bottle" in dumped
        for leak in (BLOB, "vertices", "blob", "faces"):
            assert leak not in dumped, leak


def test_specs_reusing_foreign_geometry_are_refused_everywhere(world):
    showcase(world)
    by_ref = {**mailbox("my_copy"), "parts": [{"id": "s", "shape": "mesh", "blob": BLOB}]}
    # the same data pasted inline, floats written as Python floats (2.0): same hash as the server's
    pasted = {**mailbox("my_paste"), "parts": [
        {"id": "s", "shape": "mesh", "vertices": [[float(c) for c in v] for v in KLEIN_V], "faces": KLEIN_F,
         "color": "#ff0000"}]}
    for spec in (by_ref, pasted):
        for r in (ws.validate_spec(spec), ws.render_preview(spec=spec), ws.place_asset(spec),
                  ws.compare_previews([spec, mailbox("other")], intent="x")):
            assert r["ok"] is False and "build it yourself" in r["error"], r
            assert "klein_bottle" in " ".join(r["errors"]) and "never copy" in r["next"]
    assert "my_copy" not in world.assets and "my_paste" not in world.assets
    assert len(ws._creates) == 0, "a refused copy takes no create budget"
    # code mode goes through the same checks
    gen_write("my_file", {**by_ref, "name": "my_file"})
    for tool in (ws.validate_file, ws.preview_from_file, ws.place_from_file):
        r = tool("my_file")
        assert r["ok"] is False and r.get("copied"), (tool.__name__, r)
    # updating an own asset with stolen geometry: refused too
    ws.place_asset(mailbox("mine"))
    r = ws.update_asset("mine", {**by_ref, "name": "mine"})
    assert r["ok"] is False and r["copied"]


def test_own_geometry_and_forced_edits_of_that_asset_are_fine(world):
    showcase(world)
    # a forced edit of the showcase itself may keep its own blob
    f = ws.get_asset("klein_bottle", force=True)["spec"]
    f["parts"][2]["height"] = 2.0
    assert ws.update_asset("klein_bottle", f, force=True)["ok"]
    # the agent's own builds may share data with each other
    mine = {**mailbox("mine_a"), "parts": [{"id": "s", "shape": "mesh", "vertices": [[0, 0, 0]] * 200,
                                            "faces": [[0, 1, 2]] * 100}]}
    assert ws.place_asset(mine)["ok"]
    assert ws.place_asset({**mine, "name": "mine_b"})["ok"]
    # small inline data never counts as a copy (a coincidence, not geometry)
    assert ws.place_asset({**mailbox("tiny"), "parts": [{"id": "c", "shape": "cylinder", "radius": 1.2,
                                                          "height": 1.8}]})["ok"]


def test_copy_check_fails_open_when_the_world_doc_is_unreadable(world, monkeypatch):
    showcase(world)
    real = world.handler

    def no_world(req):
        if req.url.path == "/api/world":
            return httpx.Response(500, json={"error": "boom"})
        return real(req)
    monkeypatch.setattr(ws, "TRANSPORT", httpx.MockTransport(no_world))
    assert ws.validate_spec({**mailbox("x"), "parts": [{"id": "s", "shape": "mesh", "blob": BLOB}]})["ok"]


def test_bulk_hash_matches_the_world_servers_blob_hash():
    import hashlib
    import shutil
    import subprocess
    part = {"id": "m", "shape": "mesh", "at": [1, 2, 3], "faces": [[0, 1, 2]], "vertices": [[0.5, 2.0, -1.25],
            [1e-3, 3.0, 0], [0, 1, 0.1]], "colors": ["#ff0000", "#00ff00", "#0000ff"]}
    h, n = ws.bulk_hash(part)
    # BULK_KEYS order, whole floats as ints, no spaces: what server.mjs blobText hashes
    text = '{"vertices":[[0.5,2,-1.25],[0.001,3,0],[0,1,0.1]],"faces":[[0,1,2]],"colors":["#ff0000","#00ff00","#0000ff"]}'
    assert h == hashlib.sha256(text.encode()).hexdigest() and n == len(text)
    assert ws.bulk_hash({"id": "b", "shape": "box"}) == (None, 0)
    if shutil.which("node"):
        js = ("const c=require('crypto');const BULK=%s;const p=JSON.parse(process.argv[1]);const o={};"
              "for(const k of BULK) if(p[k]!==undefined) o[k]=p[k];"
              "console.log(c.createHash('sha256').update(JSON.stringify(o)).digest('hex'))") % json.dumps(ws.BULK_KEYS)
        out = subprocess.run(["node", "-e", js, json.dumps(part)], capture_output=True, text=True, timeout=30)
        assert out.stdout.strip() == h


# ---------------------------------------------------------------- build_sdf

SDF_FORMULA = ('def sdf(p):\n'
               '    # PLAN: a blended pair\n'
               '    return smin(sdSphere(p - vec3(0.0, 0.8, 0.0), 0.8), sdBox(p - vec3(0.9, 0.5, 0.0), vec3(0.5)), 0.3)\n')
SDF_BOUNDS = [[-1.2, -0.1, -1.0], [1.6, 1.8, 1.0]]
TOOLKIT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "hermes", "skills", "homelab",
                           "world-builder", "scripts")


def test_sdf_script_is_a_fixed_wrapper_and_really_builds(tmp_path):
    script, err = ws.sdf_script("pair_demo", SDF_FORMULA, SDF_BOUNDS, near="plaza", offset=[4, 0, 2])
    assert err is None and "FORMULA = " in script and "def sdf" in script
    # the formula is data (a string literal), not code: only these top-level statements exist
    import ast as _ast
    kinds = [type(n).__name__ for n in _ast.parse(script).body]
    assert kinds == ["ImportFrom", "Import", "Expr", "Assign", "Try", "Expr"], kinds
    # and it really runs against the toolkit (numpy or pure path), writing a valid-looking spec
    env = dict(os.environ, PYTHONPATH=os.path.abspath(TOOLKIT_DIR), WORLDGEN_OUT=str(tmp_path))
    p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=300, env=env,
                       cwd=str(tmp_path))
    assert p.returncode == 0, p.stderr + p.stdout
    spec = json.load(open(tmp_path / "pair_demo.spec.json", encoding="utf-8"))
    shapes = [q["shape"] for q in spec["parts"]]
    assert shapes == ["mesh", "sdf"] and spec["placement"] == {"near": "plaza", "offset": [4.0, 0.0, 2.0]}
    assert spec["parts"][1]["mesh"] == spec["parts"][0]["id"]


def test_sdf_script_formula_error_is_one_line(tmp_path):
    script, _ = ws.sdf_script("bad_one", "def sdf(p):\n    return sdBoxx(p, vec3(1.0))\n", SDF_BOUNDS)
    env = dict(os.environ, PYTHONPATH=os.path.abspath(TOOLKIT_DIR), WORLDGEN_OUT=str(tmp_path))
    p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env)
    assert p.returncode == 3 and p.stdout.startswith(ws.SDF_ERROR_TAG) and "did you mean sdBox" in p.stdout


@pytest.mark.parametrize("kw, needle", [
    ({"formula": "return 1"}, "def sdf"),
    ({"bounds": [1, 2]}, "bounds must be"),
    ({"bounds": "[[0, 0, 0], [1, 1]]"}, "bounds must be"),
    ({"near": "plaza'); import os; ('"}, "landmark name"),
    ({"offset": ["1", 0, 0]}, "offset must be"),
    ({"render": "raytrace"}, "render must be"),
    ({"color": "red"}, "#rrggbb"),
])
def test_build_sdf_rejects_bad_inputs_without_running(world, kw, needle):
    args = dict(name="x_one", formula=SDF_FORMULA, bounds=SDF_BOUNDS, intent="x")
    args.update(kw)
    d = ws._build_sdf(**args)
    assert d["ok"] is False and d["stage"] == "check" and needle in d["error"], d
    assert "build_sdf" in d["next"] and not world.runs


def test_build_sdf_runs_previews_and_names_itself_in_hints(world):
    text = ws.build_sdf("pair_demo", SDF_FORMULA, json.dumps(SDF_BOUNDS), intent="two blended blobs",
                        brief="PLAN: sphere + box, smin 0.3", offset="[4, 0, 2]")
    assert text.startswith("BUILT pair_demo") and "MEDIA:" in text
    # no `# MEANING:` line yet: a warning, and the next step names build_sdf
    assert "# MEANING:" in text and "call build_sdf again with the WHOLE formula" in text, text
    assert world.vlm == []  # mechanical warnings, not the vision critic
    body = world.runs[-1]
    assert body["name"] == "pair_demo" and "FORMULA = " in body["code"] and "[[-1.2, -0.1, -1.0], [1.6, 1.8, 1.0]]" in body["code"]
    assert ws._gallery_get("pair_demo")["brief"] == "PLAN: sphere + box, smin 0.3"
    # warnings printed by the toolkit come back as their own line
    world.runner_reply = lambda b: {"ok": True, "spec_json": json.dumps(mailbox(b["name"])),
                                    "stdout": "sdf warning: the shape is cut off by the bounds on +y: make those bounds bigger\n"}
    text = ws.build_sdf("pair_demo", SDF_FORMULA, SDF_BOUNDS, intent="x", place=True)
    assert "warnings (fix them):\n- the shape is cut off by the bounds on +y" in text, text
    assert "NOT placed yet" in text and "PLACED" not in text, text


def test_build_sdf_formula_error_comes_back_clean(world):
    world.runner_reply = {"ok": False, "exit_code": 3, "error": "the script exited with code 3", "line": 6,
                          "traceback": "Traceback ... SystemExit: 3",
                          "stdout": ws.SDF_ERROR_TAG + "line 2 (sdf): unknown function sdBoxx — did you mean sdBox?\n"}
    d = ws._build_sdf("typo_one", SDF_FORMULA, SDF_BOUNDS, intent="x")
    assert d["ok"] is False and d["error"] == "line 2 (sdf): unknown function sdBoxx — did you mean sdBox?"
    assert "traceback" not in d and "WHOLE formula" in d["next"] and "build_sdf" in d["next"]
    assert "Traceback" not in ws.build_text(d)


def test_sdf_is_a_toolkit_module_for_build_from_code(world):
    code = "from worldgen import sdf as F, spec as S\n" + CODE.format(n="sdf_import")
    d = ws._build("sdf_import", code, intent="x")
    assert d["ok"], d


# ---------------------------------------------------------------- draw_curves (vibe mode)

MEANING_ONLY = "# MEANING: calm, slow, drifting -> few strands, low frequencies, slow t\n"
MEANING = MEANING_ONLY + "# IDEAS: Hopf fibration + domain warping\n"  # the full comment header
VIBE_CODE = (
    "def curve(i, s):\n"
    "    return vec3(sin(6.0 * s + 0.7 * t + i), 2.0 * sin(3.0 * s + i * 0.5), cos(5.0 * s + 0.4 * t + i))\n"
    "def radius(i, s):\n"
    "    return 0.08 + 0.02 * mood_energy + 0.05 * sin(11.0 * s - 1.1 * t + i) + 0.03 * noise(vec3(s * 9.0, i, 0.3 * t))\n"
    "def color(i, s):\n"
    "    return mix(vec3(0.1, 0.3, 0.8), vec3(0.9, 0.5, 0.2), s)\n")


def test_tool_surface_is_formula_only():
    import asyncio
    tools = {t.name: t for t in asyncio.run(ws.server.list_tools())}
    assert sorted(tools) == ["build_sdf", "describe_world", "draw_curves", "draw_object", "get_asset", "grow_fractal",
                             "inspire", "list_assets", "list_worlds", "move_asset", "remove_asset", "restore_asset", "spread_assets",
                             "town_journal", "town_plan"]
    # Hermes reads it with every turn's tool list; object mode (2026-12-22) 1450 -> 1600, several worlds + the town 1600 -> 1850
    assert len(ws.server.instructions) < 1850
    for must in ("skill_view", "`if` blocks", "ONE `return`", "MEANING", "execute_code", "move_asset",
                 "never remove + rebuild", "draw_object", "side/front/top"):
        assert must in ws.server.instructions, must


@pytest.mark.parametrize("tool", ["draw_curves", "build_sdf", "grow_fractal"])
def test_the_rules_lead_the_description(tool):
    """Hermes's tool_search shows only the first 500 characters of a
    description (and it skipped the skill in every traced run): the rules
    that decide whether the code compiles must sit inside that window."""
    import asyncio
    desc = {t.name: t for t in asyncio.run(ws.server.list_tools())}[tool].description
    head = desc[:ws.SEARCH_PREVIEW_CHARS]
    for must in ('skill_view("world-builder")', "`if` blocks", "a if c else b", "ONE return", "t = time"):
        assert must in head, (tool, must)


def test_vibe_script_is_a_fixed_wrapper_and_really_builds(tmp_path):
    script, err = ws.vibe_script("vibe_demo", VIBE_CODE, 3, density=0.4, near="plaza", offset=[4, 0, 2])
    assert err is None and "CODE = " in script
    import ast as _ast
    kinds = [type(n).__name__ for n in _ast.parse(script).body]
    assert kinds == ["ImportFrom", "Import", "Expr", "Assign", "Assign", "If", "For", "Expr", "Try", "Expr"], kinds
    env = dict(os.environ, PYTHONPATH=os.path.abspath(TOOLKIT_DIR), WORLDGEN_OUT=str(tmp_path))
    p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=300, env=env,
                       cwd=str(tmp_path))
    assert p.returncode == 0, p.stderr + p.stdout
    spec = json.load(open(tmp_path / "vibe_demo.spec.json", encoding="utf-8"))
    shapes = [q["shape"] for q in spec["parts"]]
    assert shapes == ["mesh", "mesh", "mesh", "flow"] and spec["placement"] == {"near": "plaza", "offset": [4.0, 0.0, 2.0]}
    flow = spec["parts"][-1]
    assert flow["meshes"] == [q["id"] for q in spec["parts"][:3]] and all(q["visible"] is False for q in spec["parts"][:3])
    assert "curveMain" in flow["glsl"] and "colorMain" in flow["glsl"]


def test_vibe_script_error_is_one_line(tmp_path):
    script, _ = ws.vibe_script("bad_one", "def curve(i, s):\n    return vec3(s)\ndef radius(i, s):\n    return sinn(s)\n", 2)
    env = dict(os.environ, PYTHONPATH=os.path.abspath(TOOLKIT_DIR), WORLDGEN_OUT=str(tmp_path))
    p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env)
    assert p.returncode == 3 and p.stdout.startswith(ws.VIBE_ERROR_TAG) and "sinn" in p.stdout, p.stdout + p.stderr


@pytest.mark.parametrize("kw, needle", [
    ({"code": "def curve(i, s):\n    return vec3(s)\n"}, "def radius"),
    ({"strands": 0}, "strands must be"),
    ({"strands": 17}, "strands must be"),
    ({"strands": True}, "strands must be"),
    ({"density": 2}, "density must be"),
    ({"density": "thick"}, "density must be"),
    ({"near": "plaza'); import os; ('"}, "landmark name"),
    ({"offset": ["1", 0, 0]}, "offset must be"),
])
def test_draw_curves_rejects_bad_inputs_without_running(world, kw, needle):
    args = dict(name="v_one", code=VIBE_CODE, strands=3, intent="calm")
    args.update(kw)
    d = ws._draw_curves(**args)
    assert d["ok"] is False and d["stage"] == "check" and needle in d["error"], d
    assert "draw_curves" in d["next"] and not world.runs


def test_draw_curves_runs_previews_without_critique(world):
    text = ws.draw_curves("vibe_demo", MEANING + VIBE_CODE, "3", intent="calm ribbons", density=0.3, offset="[4, 0, 2]")
    assert text.startswith("BUILT vibe_demo") and "MEDIA:" in text and "place=true" in text, text
    body = world.runs[-1]
    assert body["name"] == "vibe_demo" and "CODE = " in body["code"] and "density=0.3" in body["code"]
    assert world.vlm == []  # mechanical checks are the feedback, not the vision critic
    world.runner_reply = lambda b: {"ok": True, "spec_json": json.dumps(mailbox(b["name"])),
                                    "stdout": ws.VIBE_WARNING_TAG + "the paths do not move with time: put t in\n"
                                    + ws.VIBE_METER_TAG + "shape meter: waves x 4 / y 2 / z 5\n"}
    text = ws.draw_curves("vibe_demo", VIBE_CODE, 3, intent="x")
    assert "warnings (fix them):\n- the paths do not move with time" in text and "round 2 of 4" in text, text
    assert "\nshape meter: waves x 4 / y 2 / z 5" in text, text
    # place=true is held while warnings remain and rounds are left ...
    for rnd in (1, 2, 3):
        text = ws.draw_curves("held_demo", VIBE_CODE, 3, intent="x", place=True)
        assert "NOT placed yet" in text and f"round {rnd} of 4" in text and "PLACED" not in text, text
        assert "fix ALL the warnings" in text, text
        assert world.assets.get("held_demo") is None
    # ... the last round places it as it is, and says what is still open
    text = ws.draw_curves("held_demo", VIBE_CODE, 3, intent="x", place=True)
    assert "PLACED in the world" in text and "what the warnings still ask for" in text, text


def test_draw_curves_places_at_once_when_clean(world):
    text = ws.draw_curves("clean_one", MEANING + VIBE_CODE, 3, intent="x", place=True)
    assert "PLACED in the world" in text and "warnings" not in text, text


def test_draw_curves_force_skips_the_hold(world):
    world.runner_reply = lambda b: {"ok": True, "spec_json": json.dumps(mailbox(b["name"])),
                                    "stdout": ws.VIBE_WARNING_TAG + "the paths barely wave\n"}
    text = ws.draw_curves("forced_one", MEANING + VIBE_CODE, 3, intent="x", place=True, force=True)
    assert "PLACED in the world" in text, text


def test_draw_curves_asks_for_the_meaning_line(world):
    text = ws.draw_curves("plain_one", VIBE_CODE, 3, intent="x")
    assert "- start the code with a `# MEANING:` comment line" in text, text
    text = ws.draw_curves("plain_two", MEANING + VIBE_CODE, 3, intent="x")
    assert "MEANING" not in text, text


def test_draw_curves_error_comes_back_clean(world):
    world.runner_reply = {"ok": False, "exit_code": 3, "error": "the script exited with code 3", "line": 5,
                          "traceback": "Traceback ... SystemExit: 3",
                          "stdout": ws.VIBE_ERROR_TAG + "line 4 (radius): unknown function sinn — did you mean sin?\n"}
    d = ws._draw_curves("typo_one", VIBE_CODE, 3, intent="x")
    assert d["ok"] is False and d["error"] == "line 4 (radius): unknown function sinn — did you mean sin?"
    assert "traceback" not in d and "WHOLE code" in d["next"] and "draw_curves" in d["next"]
    # every failure repeats the language rules (the model may never have read the card)
    text = ws.formula_text(d)
    assert "NOT allowed: `if` blocks" in text and 'skill_view("world-builder")' in text, text


# ---------------------------------------------------------------- meaning numbers

import meaning as MN  # noqa: E402


def test_meaning_anchors_map_to_the_ends_of_their_axis():
    refs = [FakeWorld.fake_vector(t) for t in MN.reference_texts()]
    for j, (name, _, _) in enumerate(MN.MOOD_AXES):
        assert MN.compute(refs[2 * j], refs)["mood"][name] == -1.0
        assert MN.compute(refs[2 * j + 1], refs)["mood"][name] == 1.0
    m = MN.compute(FakeWorld.fake_vector("something ominous"), refs)
    assert len(m["fingerprint"]) == 16 and all(-1 <= x <= 1 for x in m["fingerprint"])
    assert m == MN.compute(FakeWorld.fake_vector("something ominous"), refs)  # deterministic
    line = MN.summary(m, "something ominous")
    assert line.startswith('meaning of "something ominous": mood_energy ') and "\nmeaning(k): 0 water " in line


def test_draw_curves_passes_the_meaning_of_the_intent(world):
    text = ws.draw_curves("m_one", MEANING + VIBE_CODE, 3, intent="something ominous and overwhelming")
    assert 'meaning of "something ominous and overwhelming": mood_energy' in text and "meaning(k): 0 water" in text
    code = world.runs[-1]["code"]
    assert "V.F.set_meaning({'energy': " in code and code.count("set_meaning(") == 1
    # the reference phrases are embedded once per process, prompts are cached
    ws.draw_curves("m_two", MEANING + VIBE_CODE, 3, intent="something ominous and overwhelming")
    ws.draw_curves("m_three", MEANING + VIBE_CODE, 3, intent="a slow, calm current")
    assert world.embeds[0] == MN.reference_texts() and len(world.embeds) == 3, world.embeds


def test_build_sdf_passes_the_meaning_too(world):
    text = ws.build_sdf("m_sdf", "# MEANING: x\n" + SDF_FORMULA, SDF_BOUNDS, intent="joy")
    assert 'meaning of "joy"' in text and "F.set_meaning(" in world.runs[-1]["code"], text


def test_meaning_service_down_still_builds_with_zeros(world):
    world.embed_down = True
    text = ws.draw_curves("m_down", MEANING + VIBE_CODE, 3, intent="joy")
    assert text.startswith("BUILT m_down") and "meaning service is unreachable" in text, text
    assert "set_meaning({'energy': 0.0" in world.runs[-1]["code"]


def test_only_plain_numbers_reach_the_script_text():
    script, err = ws.vibe_script("m_x", VIBE_CODE, 2, mood={"energy": 0.5, "evil": "__import__('os')",
                                                            "rise": float("nan")},
                                 fingerprint=["1", 2])
    assert err is None
    assert "set_meaning({'energy': 0.5}, [0.0, 0.0" in script and "__import__" not in script


# ---------------------------------------------------------------- inspiration + meaning use

import inspiration as INS  # noqa: E402


def test_inspiration_library_is_big_named_and_formula_free():
    names = [e[0] for e in INS.LIBRARY]
    assert len(INS.LIBRARY) >= 100 and len(set(names)) == len(names)
    assert len(INS.FAMILIES) >= 8
    for name, fam, tools, idea in INS.LIBRARY:
        assert tools in ("curves", "sdf", "both", "fractal", "all") and fam and 10 < len(idea) < 140, name
        assert "def " not in idea and "return" not in idea, name  # ideas, not code
    assert len(INS.for_tool("draw_curves")) >= 40 and len(INS.for_tool("build_sdf")) >= 40


def test_inspire_draws_random_spread_handfuls():
    import random as _r
    a = INS.draw("build_sdf", 6, _r.Random(1))
    b = INS.draw("build_sdf", 6, _r.Random(2))
    assert len(a) == 6 and len({e[1] for e in a}) == 6  # one per family
    assert a != b
    assert all(e[2] in ("sdf", "both") for e in a)
    text = ws.inspire("draw_curves", 4)
    assert text.count("\n- ") == 4 and "recall their equations yourself" in text and "draw_curves" in text, text
    assert ws.inspire("sdf", "lots").count("\n- ") == 6
    assert ws.inspire("build_sdf", 99).count("\n- ") == 10


def test_unused_meaning_numbers_warn_and_hold(world):
    unused = VIBE_CODE.replace("0.02 * mood_energy + ", "")
    assert "mood_" not in unused
    text = ws.draw_curves("m_unused", MEANING + unused, 3, intent="joy", place=True)
    assert "- your code never uses the meaning numbers" in text and "NOT placed yet" in text, text
    text = ws.draw_curves("m_used", MEANING + VIBE_CODE, 3, intent="joy", place=True)
    assert "never uses the meaning" not in text and "PLACED in the world" in text, text
    # a name in a comment does not count; no warning when the service gave no numbers
    commented = MEANING.replace("slow t", "slow t, mood_energy") + unused
    assert "never uses the meaning" in ws.draw_curves("m_comment", commented, 3, intent="joy")
    world.embed_down = True
    ws._meaning_cache.clear()
    assert "never uses the meaning" not in ws.draw_curves("m_down2", MEANING + unused, 3, intent="grief")


# ---------------------------------------------------------------- IDEAS

IDEAS = "# IDEAS: Hopf fibration + domain warping\n"


def test_named_ideas_match_library_names():
    assert ws.named_ideas("Hopf fibration + a bit of domain warping") == ["Hopf fibration", "domain warping"]
    assert "torus knot (p, q)" in ws.named_ideas("a torus knot, p=3 q=5")
    assert ws.named_ideas("flowing calm ribbons") == []


def test_missing_ideas_line_assigns_two_and_holds(world):
    text = ws.draw_curves("idea_one", MEANING_ONLY + VIBE_CODE, 3, intent="joy", place=True)
    assert "- start the code (after # MEANING) with an `# IDEAS:` line" in text and "NOT placed yet" in text, text
    picks = [n for n, _, _, _ in ws.assigned_ideas("idea_one", "draw_curves")]
    assert len(picks) == 2 and all(p in text for p in picks), text
    again = ws.draw_curves("idea_one", MEANING_ONLY + VIBE_CODE, 3, intent="joy")  # same piece, same assignment
    assert all(p in again for p in picks)
    vague = ws.draw_curves("idea_two", MEANING_ONLY + "# IDEAS: something swirly\n" + VIBE_CODE, 3, intent="joy")
    assert "names no concept I know" in vague, vague
    ok = ws.draw_curves("idea_three", MEANING_ONLY + IDEAS + VIBE_CODE, 3, intent="joy", place=True)
    assert "IDEAS" not in ok.split("warnings")[-1] and "PLACED in the world" in ok, ok


# ---------------------------------------------------------------- grow_fractal

FRACTAL_CODE = (
    "# MEANING: frost, slow, spreading -> three-way copies, small slow turn\n"
    "# IDEAS: three-way branching + breathing self-similarity\n"
    "def motif(s):\n"
    "    return vec3(0.0, s, 0.0)\n"
    "def child(k, p):\n"
    "    q = rotateY(rotateX(0.55 * p, 0.6 + 0.1 * mood_energy), 2.0 * pi * k / 3.0 + 0.3 * sin(0.5 * t))\n"
    "    return q + vec3(0.0, 1.0, 0.0)\n"
    "def thickness(level, s):\n"
    "    return 0.08 * (1.0 - 0.5 * s)\n")


def test_fractal_script_is_a_fixed_wrapper_and_really_builds(tmp_path):
    script, err = ws.fractal_script("frost_demo", FRACTAL_CODE, 3, 4, "all", near="pond", offset=[2, 0, 1])
    assert err is None and "CODE = " in script
    import ast as _ast
    kinds = [type(n).__name__ for n in _ast.parse(script).body]
    assert kinds == ["ImportFrom", "Import", "Expr", "Assign", "Assign", "If", "For", "Expr", "Try", "Expr"], kinds
    env = dict(os.environ, PYTHONPATH=os.path.abspath(TOOLKIT_DIR), WORLDGEN_OUT=str(tmp_path))
    p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=300, env=env,
                       cwd=str(tmp_path))
    assert p.returncode == 0, p.stderr + p.stdout
    assert ws.VIBE_METER_TAG + "fractal meter: 121 pieces" in p.stdout, p.stdout
    spec = json.load(open(tmp_path / "frost_demo.spec.json", encoding="utf-8"))
    assert [q["shape"] for q in spec["parts"]] == ["mesh", "mesh", "flow"] and spec["parts"][-1]["strands"] == 121


@pytest.mark.parametrize("kw, needle", [
    ({"code": "def curve(i, s):\n    return vec3(s)\n"}, "def motif"),
    ({"copies": 0}, "copies must be"),
    ({"copies": "9"}, "copies must be"),
    ({"depth": 7}, "depth must be"),
    ({"levels": "tips"}, "levels must be"),
    ({"copies": 5, "depth": 4}, "at most 256"),
    ({"near": "pond'); import os; ('"}, "landmark name"),
])
def test_grow_fractal_rejects_bad_inputs_without_running(world, kw, needle):
    args = dict(name="f_one", code=FRACTAL_CODE, copies=3, depth=3, intent="frost")
    args.update(kw)
    d = ws._grow_fractal(**args)
    assert d["ok"] is False and d["stage"] == "check" and needle in d["error"], d
    assert "grow_fractal" in d["next"] and not world.runs


def test_grow_fractal_runs_and_places_when_clean(world):
    world.runner_reply = lambda b: {"ok": True, "spec_json": json.dumps(mailbox(b["name"])),
                                    "stdout": ws.VIBE_METER_TAG + "fractal meter: 40 pieces over 3 levels\n"}
    text = ws.grow_fractal("frost_one", FRACTAL_CODE, "3", 3, intent="frost spreading", place=True)
    assert "PLACED in the world" in text and "fractal meter: 40 pieces" in text, text
    assert "FR.check(CODE, 3, 3, 'all')" in world.runs[-1]["code"]


def test_inspire_knows_the_fractal_rules():
    text = ws.inspire("grow_fractal", 5)
    assert text.count("\n- ") == 5 and "grow_fractal" in text


# ---------------------------------------------------------------- where things go

def stand(world, name, at, size=(1, 1, 1), **kw):
    """Put an asset straight into the fake world at footprint centre `at`."""
    world.assets[name] = {"name": name, "placement": {"at": list(at)},
                          "parts": [{"id": "a", "shape": "box", "size": [1, 1, 1]}], **kw}
    world.sizes[name] = list(size)


def rect_of(world, name):
    return ws._rect(world.summary(world.assets[name]))


def clear_of_all(world, gap=ws.PLACE_GAP):
    names = [n for n, a in world.assets.items() if not a.get("destroyed")]
    return all(not ws._touch(rect_of(world, a), rect_of(world, b), gap - 0.11)  # spots are rounded to 0.1 m
               for i, a in enumerate(names) for b in names[i + 1:])


def test_free_spot_starts_on_the_x_side_and_walks_outward():
    assert ws.free_spot(1, 1, [0, 0], [], [], start_r=6) == [6.0, 0.0]
    taken = [[4, -2, 8, 2]]
    spot = ws.free_spot(1, 1, [0, 0], taken, [([0, 0], 3.5)], start_r=6)
    r = [spot[0] - 1, spot[1] - 1, spot[0] + 1, spot[1] + 1]
    assert not ws._touch(r, taken[0], ws.PLACE_GAP - 0.11) and not ws._in_disc(r, [0, 0], 3.5)
    assert math.hypot(*spot) < 9  # still by the landmark, not across the map
    # nowhere left: one rect covers the whole world
    assert ws.free_spot(1, 1, [0, 0], [[-300, -300, 300, 300]], []) is None
    # never outside the world's placement limit
    far = ws.free_spot(5, 5, [198, 0], [], [], start_r=0)
    assert abs(far[0]) + 5 <= ws.WORLD_HALF


def test_builds_without_an_offset_do_not_stack(world):
    """Every build used to land on the same spot by the plaza."""
    del world.assets["lamp_post"]
    for k in range(5):
        world.sizes[f"piece_{k}"] = [6, 8, 6]
        text = ws.draw_curves(f"piece_{k}", MEANING + VIBE_CODE, 3, intent="x", place=True)
        assert "PLACED in the world at x=" in text, text
    assert len(world.assets) == 5 and clear_of_all(world)
    first = world.assets["piece_0"]["placement"]
    assert first == {"near": "plaza", "offset": [8.5, 0, 0.0]}, first  # plaza edge 3.5 + gap 2 + half 3
    for a in world.assets.values():  # the plaza itself stays clear
        assert not ws._in_disc(ws._rect(world.summary(a)), [0, 0], 3.5)


def test_a_build_by_another_landmark_goes_there(world):
    world.sizes["by_pond"] = [4, 4, 4]
    ws.draw_curves("by_pond", MEANING + VIBE_CODE, 3, intent="x", near="pond", place=True)
    pl = world.assets["by_pond"]["placement"]
    assert pl["near"] == "pond" and pl["offset"] == [9.0, 0, 0.0], pl  # pond radius 5 + gap 2 + half 2


def test_an_offset_from_the_agent_is_kept_as_given(world):
    world.runner_reply = lambda b: {"ok": True, "spec_json": json.dumps(mailbox(b["name"])), "stdout": ""}
    ws.draw_curves("exact_one", MEANING + VIBE_CODE, 3, intent="x", offset=[3, 0, 2], place=True)
    assert world.assets["exact_one"]["placement"] == {"near": "plaza", "offset": [3, 0, 2]}
    assert not any(c[1] == "/api/describe" for c in world.calls)


def test_a_rebuild_stays_where_the_piece_stands(world):
    """The same name again replaces the build; it must not hop back to the plaza."""
    ws.draw_curves("mover", MEANING + VIBE_CODE, 3, intent="x", place=True)
    assert ws.move_asset("mover", at=[40, -30])["ok"]
    ws.draw_curves("mover", MEANING + VIBE_CODE, 3, intent="x again", place=True)
    assert world.assets["mover"]["placement"] == {"at": [40.0, -30.0]}
    # ... unless a place is named
    ws.draw_curves("mover", MEANING + VIBE_CODE, 3, intent="x", near="pond", place=True)
    assert world.assets["mover"]["placement"]["near"] == "pond"


def test_move_asset_keeps_the_piece_and_changes_only_the_placement(world):
    stand(world, "calm_current", [5.5, 0], size=[8, 6, 8], created_by="probe",
          parts=[{"id": "tube", "shape": "mesh", "blob": "ab" * 32}])
    before = json.dumps(world.assets["calm_current"]["parts"])
    r = ws.move_asset("calm_current", at=[30, -12])
    assert r["ok"] and r["from"] == [5.5, 0.0] and r["to"] == [30.0, -12.0], r
    a = world.assets["calm_current"]
    assert json.dumps(a["parts"]) == before and a["created_by"] == "probe" and "destroyed" not in a
    assert a["placement"] == {"at": [30.0, -12.0]}
    methods = [c[0] for c in world.calls if c[1] == "/api/assets/calm_current"]
    assert methods.count("PUT") == 1 and "DELETE" not in methods and "POST" not in methods


def test_move_asset_by_a_landmark_picks_a_free_spot(world):
    stand(world, "a", [9, -8, ], size=[4, 4, 4])
    stand(world, "b", [40, 40], size=[4, 4, 4])
    r = ws.move_asset("b", near="pond")
    assert r["ok"] and "overlaps" not in r and clear_of_all(world), r
    assert math.hypot(r["to"][0] - 12, r["to"][1] + 8) < 16
    assert not ws._in_disc(rect_of(world, "b"), [12, -8], 5)
    # an exact offset is taken as given, even into something: it says so
    r = ws.move_asset("b", near="pond", offset=[-3, 0, 0])
    assert r["to"] == [9.0, -8.0] and r["overlaps"] == ["a"] and "nearest free spot" in r["next"], r
    # the name alone un-stacks it
    r = ws.move_asset("b")
    assert r["ok"] and clear_of_all(world), r
    assert ws.move_asset("b")["note"].startswith("it already stands clear")


def test_move_asset_height_and_turn_leave_the_spot(world):
    stand(world, "kite", [20, 20])
    r = ws.move_asset("kite", height=10, rotate_y=45)
    assert r["ok"] and r["to"] == [20.0, 20.0] and r["height"] == 10.0, r
    assert world.assets["kite"]["placement"] == {"at": [20.0, 20.0], "offset": [0, 10.0, 0], "rotate_y": 45.0}
    ws.move_asset("kite", at=[0, 30])  # height and turn survive a later move
    assert world.assets["kite"]["placement"] == {"at": [0.0, 30.0], "offset": [0, 10.0, 0], "rotate_y": 45.0}
    ws.move_asset("kite", height=0)
    assert "offset" not in world.assets["kite"]["placement"]


def test_a_piece_raised_clear_above_another_does_not_count_as_stacked(world):
    del world.assets["lamp_post"]
    stand(world, "ground", [20, 20], size=[4, 3, 4])
    stand(world, "floater", [20, 20], size=[4, 3, 4])
    assert ws.move_asset("floater", height=10)["ok"]
    world.calls.clear()
    assert "overlaps" not in ws.move_asset("floater", rotate_y=20)
    assert ws.spread_assets()["moved"] == []
    r = ws.move_asset("floater", height=0)  # back down into the other one: it says so
    assert r["overlaps"] == ["ground"], r
    assert [m["name"] for m in ws.spread_assets()["moved"]] == ["ground"]
    assert clear_of_all(world)


@pytest.mark.parametrize("kw, needle", [
    ({"near": "nowhere"}, "is not a landmark (have: plaza, pond)"),
    ({"at": [500, 0]}, "outside the world"),
    ({"at": "over there"}, "at must be [x, z]"),
    ({"offset": [1, 0, 1]}, "offset needs near"),
    ({"height": "high"}, "height must be a number"),
])
def test_move_asset_explains_bad_input(world, kw, needle):
    r = ws.move_asset("lamp_post", **kw)
    assert r["ok"] is False and needle in r["error"], r
    assert not any(c[0] == "PUT" for c in world.calls)


def test_move_asset_wants_a_standing_piece(world, monkeypatch):
    assert "no asset" in ws.move_asset("ghost")["error"]
    world.assets["lamp_post"]["destroyed"] = {"at": "2026-12-01T00:00:00.000Z"}
    assert "restore_asset" in ws.move_asset("lamp_post", at=[9, 9])["error"]
    monkeypatch.setattr(ws, "WORLD_TOKEN", "")
    assert "writes are disabled" in ws.move_asset("lamp_post", at=[9, 9])["error"]


def test_spread_assets_unstacks_a_pile_without_removing_anything(world):
    """The 2026-12-03 session: seven pieces on one spot, "spread them out"."""
    del world.assets["lamp_post"]
    for k in range(7):
        stand(world, f"pile_{k}", [5.5, 0], size=[8 - k, 6, 8 - k])
    stand(world, "loner", [-60, 60], size=[3, 3, 3])
    r = ws.spread_assets()
    assert r["ok"] and len(r["moved"]) == 6 and r["stayed"] == 2, r
    assert "pile_0" not in [m["name"] for m in r["moved"]]  # the largest keeps its place
    assert clear_of_all(world) and len(world.assets) == 8
    assert not any(a.get("destroyed") for a in world.assets.values())
    assert not any(c[0] in ("DELETE", "POST") for c in world.calls)
    for m in r["moved"]:  # nobody was sent across the map
        assert math.hypot(m["to"][0] - 5.5, m["to"][1]) < 40, m
    again = ws.spread_assets()
    assert again["moved"] == [] and "already stand clear" in again["next"]


def test_spread_assets_moves_only_the_named_ones(world):
    del world.assets["lamp_post"]
    stand(world, "big", [10, 10], size=[2, 2, 2])
    stand(world, "small", [10, 10], size=[1, 1, 1])
    r = ws.spread_assets(names='["big"]')  # a model may send the list as text
    assert [m["name"] for m in r["moved"]] == ["big"] and clear_of_all(world), r
    assert world.assets["small"]["placement"] == {"at": [10, 10]}
    assert "not standing in the world: nope" in ws.spread_assets(names=["nope"])["error"]


@pytest.mark.parametrize("tool", ["move_asset", "spread_assets"])
def test_moving_tools_say_never_rebuild_up_front(tool):
    import asyncio
    desc = {t.name: t for t in asyncio.run(ws.server.list_tools())}[tool].description
    head = desc[:ws.SEARCH_PREVIEW_CHARS]
    assert "as it is" in head and "rebuil" in head and len(desc) < 700, desc


# ---------------------------------------------------------------- low poly: size

def test_size_reaches_the_generator_and_defaults_to_25(world):
    ws.draw_curves("sized", MEANING + VIBE_CODE, 3, intent="x")
    assert "size=25.0)" in world.runs[-1]["code"]
    ws.draw_curves("sized", MEANING + VIBE_CODE, 3, intent="x", size=45)
    assert "size=45.0)" in world.runs[-1]["code"]
    ws.grow_fractal("sized_f", FRACTAL_CODE, 3, 3, intent="x", size="8")
    assert "size=8.0)" in world.runs[-1]["code"]


@pytest.mark.parametrize("size", [0, 4.9, 51, "big", float("nan")])
def test_a_bad_size_is_refused_before_running(world, size):
    text = ws.draw_curves("sized", MEANING + VIBE_CODE, 3, intent="x", size=size)
    assert "size must be metres across, 5..50" in text and not world.runs, text


def test_descriptions_say_low_poly_and_size():
    import asyncio
    tools = {t.name: t.description for t in asyncio.run(ws.server.list_tools())}
    assert "low poly" in tools["draw_curves"] and "size" in tools["draw_curves"]
    assert "size" in tools["grow_fractal"]


# ---------------------------------------------------------------- draw_object

OBJ_PARTS = [
    {"name": "block", "color": "main", "side": [[-1, 0], [1, 0], [1, 1], [-1, 1]], "width": [-0.5, 0.5]},
    {"name": "cap", "color": "#884422", "front": [[-0.6, 1], [0.6, 1], [0, 1.6]], "length": [-1.1, 1.1]},
    {"name": "post", "color": "main", "lathe": [[0.1, 0], [0.1, 0.5]], "at": [0.6, 0.3], "sides": 6, "mirror": True},
]
OBJ_PALETTE = {"main": "#cc8844"}


def test_object_script_is_a_fixed_wrapper_and_really_builds(tmp_path):
    pytest.importorskip("manifold3d")
    script, err = ws.object_script("obj_demo", OBJ_PARTS, OBJ_PALETTE, "block, cap, posts", 2, "plaza", [4, 0, 2])
    assert err is None and "OBJ = json.loads(" in script
    import ast as _ast
    kinds = [type(n).__name__ for n in _ast.parse(script).body]
    assert kinds == ["ImportFrom", "Import", "Assign", "Assign", "If", "For", "Assign", "Expr", "Assign", "Expr"], kinds
    env = dict(os.environ, PYTHONPATH=os.path.abspath(TOOLKIT_DIR), WORLDGEN_OUT=str(tmp_path))
    p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env,
                       cwd=str(tmp_path))
    assert p.returncode == 0, p.stderr + p.stdout
    assert ws.VIBE_METER_TAG + "object: 3 parts, 4 pieces" in p.stdout
    spec = json.load(open(tmp_path / "obj_demo.spec.json", encoding="utf-8"))
    assert [q["shape"] for q in spec["parts"]] == ["mesh"] * 3 and spec["role"] == "prop"
    assert spec["placement"] == {"near": "plaza", "offset": [4.0, 0.0, 2.0]}
    assert all(q["at"] == [0, 0, 0] for q in spec["parts"])
    ys = [v[1] for q in spec["parts"] for v in q["vertices"]]
    assert min(ys) == 0 and max(ys) == pytest.approx(3.2)  # grounded, scale 2


def test_object_script_errors_and_warnings_are_tagged(tmp_path):
    pytest.importorskip("manifold3d")
    env = dict(os.environ, PYTHONPATH=os.path.abspath(TOOLKIT_DIR), WORLDGEN_OUT=str(tmp_path))
    bad = [{"name": "a", "color": "#ffffff", "side": [[0, 0], [1, 0], [1, 1]]}]
    script, _ = ws.object_script("bad_obj", bad)
    p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env)
    assert p.returncode == 3 and p.stdout.startswith(ws.OBJECT_ERROR_TAG) and "nothing bounds z" in p.stdout, p.stdout
    loose = [{"name": "a", "color": "#ffffff", "side": [[0, 0], [1, 0], [1, 1], [0, 1]], "width": [0, 1]},
             {"name": "b", "color": "#ffffff", "side": [[0, 3], [1, 3], [1, 4], [0, 4]], "width": [0, 1]}]
    script, _ = ws.object_script("loose_obj", loose)
    p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=env,
                       cwd=str(tmp_path))
    assert p.returncode == 0 and ws.OBJECT_WARNING_TAG + "part(s) ['b'] touch nothing" in p.stdout, p.stdout


@pytest.mark.parametrize("kw, needle", [
    ({"parts": []}, "parts must be a list"),
    ({"parts": "[{bad"}, "parts is not valid JSON"),
    ({"parts": [1, 2]}, "parts must be a list"),
    ({"palette": ["#ffffff"]}, "palette must be"),
    ({"scale": 50}, "scale must be"),
    ({"scale": "big"}, "scale must be"),
    ({"near": "plaza'); import os; ('"}, "landmark name"),
    ({"offset": ["1", 0, 0]}, "offset must be"),
    ({"parts": [{"name": "x", "side": [[0, 0]] * 5000}]}, "over 24 KB"),
])
def test_draw_object_rejects_bad_inputs_without_running(world, kw, needle):
    args = dict(name="o_one", parts=OBJ_PARTS, intent="a small shed", palette=OBJ_PALETTE)
    args.update(kw)
    d = ws._draw_object(**args)
    assert d["ok"] is False and d["stage"] == "check" and needle in d["error"], d
    assert "draw_object" in d["next"] and d["recap"] == ws.OBJECT_RECAP and not world.runs


def test_draw_object_accepts_json_text_and_previews_without_critique(world):
    text = ws.draw_object("obj_demo", json.dumps(OBJ_PARTS), "a small shed", palette=json.dumps(OBJ_PALETTE),
                          plan="block, cap, posts", offset="[4, 0, 2]")
    assert text.startswith("BUILT obj_demo") and "MEDIA:" in text and "place=true" in text, text
    assert "look at the image" in text, text
    code = world.runs[-1]["code"]
    assert "from worldgen import objects as O" in code and '"plan":"block, cap, posts"' in code
    assert world.vlm == []


def test_draw_object_warnings_hold_placing_until_the_last_round(world):
    world.runner_reply = lambda b: {"ok": True, "spec_json": json.dumps(mailbox(b["name"])),
                                    "stdout": ws.OBJECT_WARNING_TAG + "part(s) ['ear'] touch nothing else\n"
                                    + ws.VIBE_METER_TAG + "object: 5 parts\n"}
    for rnd in (1, 2, 3):
        text = ws.draw_object("held_obj", OBJ_PARTS, "x", palette=OBJ_PALETTE, place=True)
        assert "NOT placed yet" in text and f"round {rnd} of 4" in text and "touch nothing" in text, text
        assert "draw_object again with the WHOLE parts list" in text
        assert world.assets.get("held_obj") is None
    text = ws.draw_object("held_obj", OBJ_PARTS, "x", palette=OBJ_PALETTE, place=True)
    assert "PLACED in the world" in text and "\nobject: 5 parts" in text, text


def test_draw_object_places_at_once_when_clean(world):
    text = ws.draw_object("clean_obj", OBJ_PARTS, "x", palette=OBJ_PALETTE, place=True)
    assert "PLACED in the world" in text and "warnings" not in text, text


def test_draw_object_error_comes_back_clean_with_the_object_recap(world):
    world.runner_reply = {"ok": False, "exit_code": 3, "error": "the script exited with code 3", "line": 5,
                          "traceback": "Traceback ... SystemExit: 3",
                          "stdout": ws.OBJECT_ERROR_TAG + "part 'leg': nothing bounds z; add a front or top view\n"}
    d = ws._draw_object("typo_obj", OBJ_PARTS, "x", palette=OBJ_PALETTE)
    assert d["ok"] is False and d["error"] == "part 'leg': nothing bounds z; add a front or top view", d
    assert "traceback" not in d and "WHOLE parts list" in d["next"]
    text = ws.formula_text(d)
    assert "Object mode recap" in text and "`if` blocks" not in text, text


def test_draw_object_description_leads_with_the_rules():
    import asyncio
    desc = {t.name: t for t in asyncio.run(ws.server.list_tools())}["draw_object"].description
    head = desc[:ws.SEARCH_PREVIEW_CHARS]
    for must in ('skill_view("world-builder")', '"side"', '"front"', '"top"', "faces +x", "ground y=0"):
        assert must in head, must


# ---------------------------------------------------------------- reads-as check

def test_reads_as_labels_put_the_subject_first_and_drop_overlaps():
    labels = ws.reads_as_labels("Farm  Tractor!")
    assert labels[0] == "farm tractor" and "tractor" not in labels and "car" in labels
    assert len(labels) == len(set(labels))
    assert ws.reads_as_labels("dragon").count("dragon") == 1


def test_sheet_trim_matches_the_label_strip():
    assert 40 <= ws._sheet_trim(384) <= 46   # the probe's measured 44 px at 384
    assert ws._sheet_trim(64) <= 64 // 3


def test_draw_object_reads_as_its_subject_and_places(world):
    text = ws.draw_object("tractor_one", OBJ_PARTS, "a red tractor", subject="tractor", palette=OBJ_PALETTE,
                          place=True)
    assert "PLACED in the world" in text and "\nreads as: tractor 0.70" in text and "warnings" not in text, text
    body = world.reads[-1]
    assert body["labels"][0] == "tractor" and body["tiles"] == 3 and body["gap"] == 4 and body["trim"] > 0
    assert world.render[-1]["views"] == ws.OBJECT_VIEWS


def test_draw_object_that_reads_as_something_else_is_held(world):
    world.reads_top = "dinosaur"
    for rnd in (1, 2, 3):
        text = ws.draw_object("dragon_one", OBJ_PARTS, "a dragon", subject="dragon", palette=OBJ_PALETTE,
                              place=True)
        assert "NOT placed yet" in text and f"round {rnd} of 4" in text, text
        assert 'it reads as "dinosaur" (0.70), not "dragon"' in text and "reads as: dinosaur 0.70" in text, text
    text = ws.draw_object("dragon_one", OBJ_PARTS, "a dragon", subject="dragon", palette=OBJ_PALETTE, place=True)
    assert "PLACED in the world" in text and "what the warnings still ask for" in text, text


def test_draw_object_without_subject_or_service_still_builds(world):
    text = ws.draw_object("plain_obj", OBJ_PARTS, "x", palette=OBJ_PALETTE, place=True)
    assert "PLACED in the world" in text and 'pass subject="<what it is>"' in text and not world.reads, text
    world.embed_down = True
    text = ws.draw_object("down_obj", OBJ_PARTS, "x", subject="shed", palette=OBJ_PALETTE, place=True)
    assert "PLACED in the world" in text and "reads-as check skipped: the vision service is unreachable" in text, text


def test_other_tools_never_run_the_reads_as_check(world):
    ws.draw_curves("vibe_demo", MEANING + VIBE_CODE, 3, intent="calm")
    assert not world.reads


# ---------------------------------------------------------------- the town

PLAN = {"spirit": "a small Western town; what stands here is up to you", "palette": {"timber": "#8a6242", "main": "#123456"},
        "floor": {"x": 45, "z": 75, "corner": 30}, "max_size": [14, 14, 18], "streets": [],
        "lots": [{"id": "main_w3", "where": "Main Street, west", "at": [-14, -14], "size": [12, 10, 9], "facing": "east"},
                 {"id": "main_end", "where": "the end of Main Street", "at": [0, -58], "size": [11, 15, 17], "facing": "south"}]}


@pytest.fixture
def town(world, monkeypatch):
    monkeypatch.setattr(ws, "TOWN", "beagleton")
    world.worlds["beagleton"] = {"doc": {"name": "Beagleton", "town": PLAN}, "assets": {},
                                 "landmarks": {"town_square": {"at": [0, 0], "radius": 7, "kind": "plaza"}}}
    world.sheet_size = [11, 8, 9]
    return world


def _lot(lot="main_w3", name="bakery", **kw):
    return ws.draw_object(name, OBJ_PARTS, "a bakery", palette=OBJ_PALETTE, lot=lot, **{"place": True, **kw})


def test_a_plot_build_stands_in_the_town_and_nowhere_else(town):
    text = _lot()
    assert 'PLACED in the world "beagleton"' in text and "/?world=beagleton" in text, text
    a = town.worlds["beagleton"]["assets"]["bakery"]
    assert a["placement"] == {"at": [-14, -14], "rotate_y": 90} and a["created_by"] == "hermes"
    assert list(town.assets) == ["lamp_post"], "the default world is untouched"
    assert '"main":"#123456"' in town.runs[-1]["code"], "the town's colours win over the agent's"
    assert ws._target.get() == ""


def test_town_plan_gives_the_spirit_and_what_is_free_but_no_ideas(town):
    text = ws.town_plan()
    assert text.startswith("a small Western town") and "STANDING: nothing yet" in text and "timber #8a6242" in text
    assert text.index("- main_w3: Main Street, west; at most 12 m wide x 10 m deep") < text.index("- main_end")
    _lot()
    text = ws.town_plan()
    assert "bakery (plot main_w3)" in text and "- main_w3" not in text
    ws.remove_asset("bakery", world="beagleton")
    assert "- main_w3" in ws.town_plan(), "a removed building frees its plot"


def test_a_taken_plot_is_refused_except_for_the_building_itself(town):
    _lot()
    text = _lot(name="forge")
    assert "taken by bakery" in text and "free plots: main_end" in text and "forge" not in town.worlds["beagleton"]["assets"]
    assert "PLACED" in _lot(), "building it again under its own name replaces it"


@pytest.mark.parametrize("lot", ["main_w3", ""])
def test_too_big_is_never_placed_and_names_the_scale(town, lot):
    town.sheet_size = [28, 8, 9]
    for _ in range(ws.MAX_VIBE_ROUNDS + 1):
        text = _lot(lot, force=True, world="beagleton")
        assert "NOT placed: too big" in text and f"pass scale={0.42 if lot else 0.5:g}" in text, text
    assert not town.worlds["beagleton"]["assets"]
    assert "pass scale=0.8" in _lot(scale=2) or "pass scale=0.85" in _lot(scale=2), "builds on the scale already given"


def test_small_things_are_welcome(town):
    town.sheet_size = [1, 1, 1]
    assert "PLACED" in _lot() and "PLACED" in _lot("", "wagon", world="beagleton")


def test_curves_in_the_town_keep_to_its_size_too(town):
    town.sheet_size = [28, 8, 9]
    text = ws.draw_curves("smoke", VIBE_CODE, 3, "smoke", place=True, force=True, world="beagleton")
    assert "NOT placed: too big" in text and not town.worlds["beagleton"]["assets"]


def test_in_the_town_reading_as_another_building_is_fine(town):
    town.reads_top = "house"
    assert "PLACED" in _lot(subject="bakery")
    town.reads_top = "truck"
    assert "NOT placed yet" in _lot("main_end", "chapel", subject="chapel")
    town.reads_top = "house"
    assert "NOT placed yet" in ws.draw_object("shop_one", OBJ_PARTS, "x", subject="bakery", palette=OBJ_PALETTE, place=True), \
        "outside the town nothing changes"


def test_nothing_goes_on_the_mountainside(town):
    far = {"near": "town_square", "offset": [70, 0, 0]}
    town.runner_reply = lambda body: {"ok": True, "spec_json": json.dumps({**mailbox(body["name"]), "placement": far}), "stdout": ""}
    text = ws.draw_object("wagon", OBJ_PARTS, "x", palette=OBJ_PALETTE, place=True, world="beagleton", offset=[70, 0, 0])
    assert "near='town_square'" in town.runs[-1]["code"], "an offset alone counts from the town's own landmark"
    assert "mountainside" in text and not town.worlds["beagleton"]["assets"]
    town.runner_reply = None
    _lot("", "wagon", world="beagleton")
    assert "mountainside" in ws.move_asset("wagon", at=[-80, 0], world="beagleton")["error"]
    assert ws.move_asset("wagon", at=[-30, 20], world="beagleton")["ok"]
    assert not ws._off_floor([-45, -10, -30, 10], PLAN["floor"]) and ws._off_floor([-45, -75, -30, -60], PLAN["floor"])


def test_unknown_plot_and_no_town(town, monkeypatch):
    assert 'no plot "casino"' in _lot("casino") and "main_w3, main_end" in _lot("casino")
    town.worlds.clear()
    assert "no world" in _lot() and "FAILED" in ws.town_plan()
    monkeypatch.setattr(ws, "TOWN", "")
    assert "there is no town here" in _lot()


def test_the_real_plan_is_readable_and_names_no_building(town):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "examples", "worlds", "beagleton.json")
    doc = json.load(open(path, encoding="utf-8"))
    doc.pop("assets")
    town.worlds["beagleton"]["doc"] = doc
    text = ws.town_plan()
    assert text.startswith("Beagleton is ") and len(text) < 3600, len(text)
    for x in doc["town"]["lots"]:
        assert x["facing"] in ws.FACING and f"- {x['id']}: " in text
    for word in ("saloon", "church", "bank", "store", "barn", "hotel", "sheriff", "cabin", "stable"):
        assert word not in text.lower(), f"the agent decides what to build, the plan must not suggest a {word}"


def test_big_things_are_not_compared_with_small_ones(town):
    assert "table" in ws.reads_as_labels("tractor", [2, 1.5, 3]) and "table" in ws.reads_as_labels("tractor")
    big = ws.reads_as_labels("general store", [9.6, 7.3, 9.2])
    assert "table" not in big and "house" in big and ws.READS_AS_SMALL <= set(ws.READS_AS_LABELS)
    assert ws.reads_as_labels("table", [9, 3, 9])[0] == "table", "the subject itself always counts"
    _lot(subject="bakery")
    assert "table" not in town.reads[-1]["labels"], "the size of the preview is used"


def test_a_written_name_becomes_an_asset_name(town):
    assert "PLACED" in _lot(name="Ada's Bakery") and "ada_s_bakery" in town.worlds["beagleton"]["assets"]


# ---------------------------------------------------------------- the journal

def _note(asset="bakery", **kw):
    return ws.town_journal(**{"asset": asset, "title": "Bread at last", "story": "Ada came over the pass with a sack of flour. She stayed.",
                              "summary": "A baker named Ada has settled.", "people": [{"name": "Ada", "who": "the baker"}],
                              "threads": ["Where does the flour come from?"], **kw})


def _journal_file(name="journal.json"):
    return os.path.join(ws.PREVIEW_DIR, "beagleton", name)


def test_the_journal_carries_the_story_into_the_next_plan(town):
    assert "nothing has happened yet" in ws.town_plan()
    text = _lot()
    assert 'write it down: town_journal(asset="bakery"' in text
    assert "WRITTEN" in _note() and "entry 1" in _note(), "said again the same day: still one entry"
    plan = ws.town_plan()
    for must in ("THE STORY SO FAR: A baker named Ada has settled.", "PEOPLE: Ada, the baker", "STILL OPEN: Where does", "Bread at last (bakery)"):
        assert must in plan, plan
    j = json.load(open(_journal_file(), encoding="utf-8"))
    assert os.path.exists(_journal_file(j["entries"][0]["image"])), "it keeps its own copy of the picture"


def test_only_what_stands_in_the_town_gets_an_entry(town):
    assert 'nothing called "bakery" stands' in _note() and not os.path.exists(_journal_file())
    assert "FAILED" in _note("lamp_post"), "another world's asset"


def test_people_are_kept_and_updated_threads_are_replaced(town):
    _lot()
    _note()
    _lot("main_end", "chapel")
    _note("chapel", title="A bell", people=json.dumps([{"name": "Ada", "who": "baker and bell-ringer"}, {"name": "Tom", "who": "a miner"}]),
          threads=[], summary="Ada rings the bell now.")
    j = json.load(open(_journal_file(), encoding="utf-8"))
    assert [e["asset"] for e in j["entries"]] == ["bakery", "chapel"] and j["threads"] == []
    assert {p["name"]: p["who"] for p in j["people"]} == {"Ada": "baker and bell-ringer", "Tom": "a miner"}


@pytest.mark.parametrize("kw", [{"story": " "}, {"summary": ""}, {"people": ["Ada"]}, {"threads": "[oops"}, {"people": "{}"}])
def test_a_bad_entry_changes_nothing(town, kw):
    _lot()
    _note()
    before = open(_journal_file(), encoding="utf-8").read()
    if kw == {"people": "{}"}:
        kw = {"people": '{"name": "x"}'}
    assert _note(**kw).startswith("FAILED") and open(_journal_file(), encoding="utf-8").read() == before


def test_a_broken_journal_is_never_overwritten(town):
    _lot()
    _note()
    open(_journal_file(), "w").write("{half")
    assert _note().startswith("FAILED") and open(_journal_file()).read() == "{half"
    assert "can't be read" in ws.town_plan()


def test_the_journal_page_escapes_and_clips(town):
    _lot()
    _note(title="<script>x</script>", story="Snow fell. " * 200)
    page = open(_journal_file("index.html"), encoding="utf-8").read()
    assert "<script>" not in page and "&lt;script&gt;" in page and "width=device-width" in page
    assert len(json.load(open(_journal_file(), encoding="utf-8"))["entries"][0]["story"]) <= 900


# ---------------------------------------------------------------- several worlds

@pytest.fixture
def worlds(town):
    town.worlds["old-world"] = {"doc": {"name": "Old world (Dec 16)"}, "assets": {"blue_knot": {**mailbox("blue_knot"), "created_by": "hermes"}}}
    town.worlds["bare"] = {"doc": {"name": "Bare"}, "assets": {}, "landmarks": {}}
    return town


def test_every_world_tool_takes_a_world(worlds):
    import asyncio
    tools = {t.name: t for t in asyncio.run(ws.server.list_tools())}
    for name, t in tools.items():
        props = (getattr(t, "input_schema", None) or t.inputSchema)["properties"]
        assert ("world" in props) == (name not in ("inspire", "list_worlds", "town_plan", "town_journal")), name
        if "world" in props:
            assert "list_worlds" in props["world"]["description"]


def test_a_tool_call_over_mcp_reaches_the_named_world(worlds):
    import asyncio
    asyncio.run(ws.server.call_tool("remove_asset", {"name": "blue_knot", "world": "Old world (Dec 16)"}))
    assert worlds.worlds["old-world"]["assets"]["blue_knot"]["destroyed"]


def test_list_worlds_has_names_counts_and_links(worlds):
    rows = {w["id"]: w for w in ws.list_worlds()["worlds"]}
    assert rows["main"]["main"] and "world=" not in rows["main"]["link"]
    assert rows["old-world"]["assets"] == 1 and rows["old-world"]["link"].endswith("/?world=old-world")
    assert "town_plan" in rows["beagleton"]["town"]


@pytest.mark.parametrize("said", ["old-world", "Old World", "the old world (dec 16)"[4:], "old"])
def test_a_world_is_found_by_what_people_call_it(worlds, said):
    assert ws.list_assets(world=said)["assets"] == ["blue_knot"]


def test_unknown_or_ambiguous_world_asks(worlds):
    r = ws.list_assets(world="moon")
    assert "no world matches" in r["error"] and "ask the user" in r["next"] and "Old world" in r["next"]
    worlds.worlds["old-barn"] = {"doc": {"name": "Old barn"}, "assets": {}}
    assert "more than one" in ws.list_assets(world="old")["error"]
    assert ws.draw_object("x_one", OBJ_PARTS, "x", world="moon").startswith("FAILED: no world")
    assert not worlds.runs, "nothing is built when the world is unclear"


def test_main_stays_the_default(worlds):
    for w in ("", "main", "meadow"):
        assert ws.list_assets(world=w)["assets"] == ["lamp_post"], w
    assert "PLACED in the world at" in ws.draw_object("in_main", OBJ_PARTS, "x", palette=OBJ_PALETTE, place=True)
    assert "in_main" in worlds.assets


def test_builds_go_to_the_named_world_at_its_own_landmark(worlds):
    text = ws.draw_object("wagon", OBJ_PARTS, "a wagon", palette=OBJ_PALETTE, place=True, world="Beagleton")
    assert 'PLACED in the world "beagleton"' in text and "/?world=beagleton" in text, text
    a = worlds.worlds["beagleton"]["assets"]["wagon"]
    assert a["placement"]["near"] == "town_square" and "wagon" not in worlds.assets
    ws.draw_object("wagon", OBJ_PARTS, "a wagon", palette=OBJ_PALETTE, place=True, world="bare")
    assert worlds.worlds["bare"]["assets"]["wagon"]["placement"]["at"], "a world without landmarks: near its middle"
    assert ws._target.get() == ""


def test_loose_things_in_the_town_keep_off_the_lots(worlds):
    worlds.worlds["beagleton"]["doc"]["town"] = {**PLAN, "lots": [
        {"id": "big", "where": "x", "at": [14, 0], "size": [20, 12, 9], "facing": "west"}]}
    ws.draw_object("wagon", OBJ_PARTS, "a wagon", palette=OBJ_PALETTE, place=True, world="beagleton")
    x, _, z = worlds.worlds["beagleton"]["assets"]["wagon"]["placement"]["offset"]
    assert not (8 < x < 20 and -10 < z < 10), (x, z)


def test_a_missing_asset_says_which_world_has_it(worlds):
    r = ws.remove_asset("blue_knot")
    assert not r["ok"] and 'world="old-world"' in r["next"]
    assert ws.remove_asset("blue_knot", world="old")["ok"]


def test_a_lot_in_another_world_is_refused(worlds):
    assert "plots are only in" in _lot(world="old-world")
    assert "PLACED" in _lot(world="Beagleton")
