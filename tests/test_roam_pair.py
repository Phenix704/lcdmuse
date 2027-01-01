# SPDX-License-Identifier: GPL-3.0-or-later
import json

import pytest
from PIL import Image

from lcdmuse.compose import Composition
from lcdmuse.lcd_comm import InvalidArgument
from lcdmuse.pet import Pet
from lcdmuse.roam import RoamingPet


@pytest.fixture
def bundle(tmp_path):
    for name, color in (("sun", "red"), ("moon", "blue"), ("pair", "green")):
        root = tmp_path / name
        root.mkdir()
        Image.new("RGBA", (40, 50), color).save(root / "sprite.png")
        spec = {"states": {s: {"frames": ["sprite.png"]} for s in ("idle", "walk", "wave", "sleep")}}
        if name == "pair":
            spec["roam_pair"] = ["sun", "moon"]
        (root / "pet.json").write_text(json.dumps(spec))
    return tmp_path / "pair"


@pytest.mark.parametrize("names", [["sun"], ["sun", "SUN"], ["sun", "../moon"], ["sun", "pair"], ["sun", "absent"]])
def test_invalid_pair_rejected_before_switch(bundle, names):
    file = bundle / "pet.json"
    spec = json.loads(file.read_text())
    spec["roam_pair"] = names
    file.write_text(json.dumps(spec))
    with pytest.raises(InvalidArgument):
        Pet.load(bundle)


def test_separate_screens_activity_and_switch(bundle):
    r = RoamingPet(Pet.load(bundle), order=["a", "b"], mood=False)
    r.set_activity("welcome", "hello", now=100)
    second = r._partner
    second._last, second._next_ambient, second._action = 100, 110, "walk"
    start = second.x
    a = r.draw_on("a", 400, 200, 0, now=100.2)
    assert second.x == start
    b = r.draw_on("b", 400, 200, 0, now=100.2)
    assert second.x < start and r.x == .34
    assert a.bubble == "hello" and not b.bubble
    assert r._actor.state == "wave" and second.pet.state == "walk"
    assert [m["current"] for m in r.snapshot()["members"]] == ["a", "b"]
    r.enabled = False
    assert all(r.draw_on(k, 400, 200, 1, now=101) is None for k in r.order)
    r.replace_pet(Pet.load(bundle.parent / "moon"))
    assert "members" not in r.snapshot()
    assert r.draw_on("b", 400, 200, 2, now=102) is None
    r.replace_pet(Pet.load(bundle))
    assert r.draw_on("b", 400, 200, 3, now=103) is not None


def test_same_screen_turns_before_contact_and_renders_both(bundle):
    pair = Pet.load(bundle)
    r = RoamingPet(pair, order=["only"], mood=False)
    for actor in (r, r._partner):
        actor._last, actor._next_ambient, actor._action = 100, 120, "walk"
    for i in range(25):
        poses = r.draw_on("only", 400, 200, i, now=100 + i / 10)
        a, b = poses
        assert a.x + a.sprite.width < b.x
    assert r.direction < 0 or r._partner.direction > 0
    canvas = Composition(pet=pair).render((400, 200), metrics={}, pet_draw=poses)
    assert canvas.getpixel((a.x + 3, a.y + 3)) == (255, 0, 0)
    assert canvas.getpixel((b.x + 3, b.y + 3)) == (0, 0, 255)


def test_arrival_avoids_sleeping_partner_at_entrance(bundle):
    r = RoamingPet(Pet.load(bundle), order=["a", "b"], mood=False)
    r._since_hop, r._last, r.x = r.dwell, 100, .85
    r._partner.x = .14
    r._partner.set_activity("sleepy", now=100, seconds=20)
    for i in range(40):
        now = 100 + i / 4
        r.draw_on("a", 400, 200, i, now=now)
        poses = r.draw_on("b", 400, 200, i, now=now)
        if isinstance(poses, tuple):
            a, b = poses
            assert b.x + b.sprite.width < a.x
            if not r._travel:
                break
    assert r.current == "b" and not r._travel and r.direction == -1
    assert r._partner.x == .14 and r._partner.pet.state == "sleep"
