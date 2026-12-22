"""Tests for worldgen.objects (2D-view carving) and the objects probe's
non-network parts. Skipped where manifold3d isn't installed."""
import json
import os
import sys

import pytest

pytest.importorskip("manifold3d")
np = pytest.importorskip("numpy")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "skills", "homelab", "world-builder", "scripts"))
sys.path.insert(0, HERE)

from worldgen import objects as O  # noqa: E402

import objects_probe as P  # noqa: E402

RECT = [[0, 0], [2, 0], [2, 1], [0, 1]]


def one(**part):
    return {"parts": [{"name": "a", "color": "#ffffff", **part}]}


def solid(obj):
    built, problems, warnings, stats = O.build(obj)
    assert not problems, problems
    return built, warnings, stats


def test_two_views_carve_their_intersection():
    built, _, stats = solid(one(side=RECT, front=[[-0.5, 0], [0.5, 0], [0, 1]]))
    s = built[0][2][0]
    assert s.volume() == pytest.approx(1.0, rel=1e-6)   # 2 m long x triangle of area 0.5
    assert np.allclose(s.bounding_box(), [0, 0, -0.5, 2, 1, 0.5])
    assert stats["groups"] == 1


def test_clockwise_outlines_work_too():
    built, _, _ = solid(one(side=RECT[::-1], width=[0, 1]))
    assert built[0][2][0].volume() == pytest.approx(2.0)


def test_top_view_and_ranges():
    built, _, _ = solid(one(top=[[0, 0], [2, 0], [0, 2]], height=[0, 1]))
    assert built[0][2][0].volume() == pytest.approx(2.0)


def test_three_ranges_make_a_block():
    built, _, _ = solid(one(length=[0, 2], height=[0, 1], width=[0, 3]))
    assert built[0][2][0].volume() == pytest.approx(6.0)


def test_scale_enlarges_the_spec_parts():
    built, _, _ = solid(one(length=[0, 2], height=[0, 1], width=[0, 1]))
    v = np.array(O.to_spec_parts(built, scale=3)[0]["vertices"])
    assert np.allclose(v.max(0) - v.min(0), [3, 3, 6])


def test_lathe_stands_at_its_axis():
    built, _, _ = solid(one(lathe=[[0.5, 0], [0.5, 2]], at=[3, 1], sides=6))
    bb = built[0][2][0].bounding_box()
    assert (bb[0] + bb[3]) / 2 == pytest.approx(3)
    assert (bb[2] + bb[5]) / 2 == pytest.approx(1)
    assert bb[1] == pytest.approx(0) and bb[4] == pytest.approx(2)


def test_mirror_and_repeat_make_copies():
    built, _, stats = solid(one(side=RECT, width=[0.5, 1], repeat={"count": 3, "step": [3, 0, 0]}, mirror=True))
    assert len(built[0][2]) == 6
    assert stats["pieces"] == 6
    zs = sorted(round(c.bounding_box()[2], 3) for c in built[0][2])
    assert zs[0] == -1 and zs[-1] == 0.5


@pytest.mark.parametrize("part, needle", [
    ({"side": RECT}, "nothing bounds z"),
    ({"side": RECT, "front": [[0, 5], [1, 5], [1, 6]]}, "do not overlap along y"),
    ({"side": [[0, 0], [1, 1], [1, 0], [0, 1]], "width": [0, 1]}, "crosses itself"),
    ({"side": [[0, 0], [1, 1], [2, 2]], "width": [0, 1]}, "no area"),
    ({"side": RECT, "width": [1, 0]}, "to > from"),
    ({"lathe": [[0.5, 0], [0.5, 1]], "side": RECT}, "EITHER lathe OR views"),
    ({"length": [0, 1], "height": [0, 1]}, "side/front/top outlines"),
])
def test_problems_say_what_to_fix(part, needle):
    rep = O.check(one(**part))
    assert not rep["ok"]
    assert any(needle in p for p in rep["problems"]), rep["problems"]


def test_bad_colour_and_palette():
    rep = O.check({"palette": {"a": "red"}, "parts": [{"name": "a", "color": "a", "side": RECT, "width": [0, 1]}]})
    assert not rep["ok"]
    assert any("palette" in p for p in rep["problems"])


def test_floating_part_and_off_ground_are_warned():
    rep = O.check({"parts": [
        {"name": "base", "color": "#111111", "side": RECT, "width": [0, 1]},
        {"name": "loose", "color": "#222222", "side": [[0, 3], [1, 3], [1, 4], [0, 4]], "width": [0, 1]},
    ]})
    assert rep["ok"]
    assert any("loose" in w and "touch nothing" in w for w in rep["warnings"])
    rep = O.check(one(side=[[0, 1], [1, 1], [1, 2], [0, 2]], width=[0, 1]))
    assert any("lowest point" in w for w in rep["warnings"])


def test_touching_parts_are_one_group():
    rep = O.check({"parts": [
        {"name": "base", "color": "#111111", "side": RECT, "width": [0, 1]},
        {"name": "top", "color": "#222222", "side": [[0, 1], [1, 1], [1, 2], [0, 2]], "width": [0, 1]},
    ]})
    assert rep["ok"] and rep["stats"]["groups"] == 1 and not rep["warnings"]


def test_spec_parts_face_world_front_ground_and_wind_outward():
    built, _, _ = solid(one(side=[[0, 1], [4, 1], [4, 2], [0, 2]], width=[0, 1]))
    (p,) = O.to_spec_parts(built)
    assert p["shape"] == "mesh" and p["at"] == [0, 0, 0] and p["color"] == "#ffffff"
    v = np.array(p["vertices"])
    f = np.array(p["faces"])
    # the object's length (x) runs along world z (front = +Z), grounded, centred
    assert np.allclose(v.min(0), [-0.5, 0, -2]) and np.allclose(v.max(0), [0.5, 1, 2])
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    assert np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6 == pytest.approx(4.0)


def test_probe_extracts_json_and_checks_prims():
    obj = P.extract('plan\n```json\n{"palette": {"w": "#888888"}, "parts": ['
                    '{"name": "b", "shape": "box", "size": [4, 1, 2], "at": [0, 0.5, 0], "color": "w"}]}\n```')
    rep, parts = P.prims_check(obj)
    assert rep["ok"]
    assert parts[0]["size"] == [2, 1, 4] and parts[0]["at"] == [0, 0.5, 0]   # x <-> z swap to world
    with pytest.raises(ValueError):
        P.extract("no block")
    with pytest.raises(ValueError):
        P.extract("```json\n{bad\n```")


def test_cards_do_not_name_the_test_subjects():
    for card in (P.carve_card(), P.PRIMS_CARD):
        low = card.lower()
        for s in {w for st in P.SETS.values() for v in st.values() for w in v.split()} - {"sailing"}:
            assert f" {s} " not in low and f" {s}s " not in low and f"a {s}" not in low, s
    json.loads(P.PRIMS_CARD.split("```json")[1].split("```")[0])   # the example is valid json


def test_carve_card_is_the_skill_section_and_its_example_builds():
    card = P.carve_card()
    assert card.startswith("## Object mode") and "## Vibe curves" not in card
    block = card.split("```")[1]
    obj = {"palette": json.loads(block.split("palette:")[1].split("parts:")[0]),
           "parts": json.loads(block.split("parts:")[1])}
    rep = O.check(obj)
    assert rep["ok"] and not rep["warnings"], rep
