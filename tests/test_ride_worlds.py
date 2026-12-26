"""打车城市：素材和生成的文件一致、检查全过；检查脚本确实能查出问题。"""
from __future__ import annotations

import pytest

from sandbox.domains.ride import Ride
from sandbox.domains.ride.world import build, check, list_materials, load_material

MATERIALS = {path.stem: load_material(path) for path in list_materials()}


def test_there_are_four_cities_and_the_files_match_the_materials():
    assert set(MATERIALS) == {"ride-shenzhen", "ride-shanghai", "ride-chengdu", "ride-hangzhou"}
    assert build.stale_files() == {}


@pytest.mark.parametrize("name", sorted(MATERIALS))
def test_every_city_can_be_used_for_tasks(name):
    assert check.check_city(MATERIALS[name]) == []
    world = Ride().load_world(name, 0)
    assert len(world["places"]) >= 20 and len(world["drivers"]) >= 6


def broken(monkeypatch, change) -> list[str]:
    """把上海的城市数据改坏一处，看检查能不能报出来。"""
    material = MATERIALS["ride-shanghai"]
    world = Ride().load_world("ride-shanghai", 0)
    change(world)
    monkeypatch.setattr(Ride, "load_world", lambda self, world_id, seed: world)
    return check.check_city(material)


def place(world, name):
    return next(row for row in world["places"] if row["id"] == f"sh-{name}")


@pytest.mark.parametrize("change, message", [
    (lambda w: place(w, "pearl").update(lat=31.2401, lng=121.4920), "只隔"),
    (lambda w: place(w, "sjtu")["keywords"].append("复旦大学"), "复旦大学"),
    (lambda w: place(w, "bund")["pickup"][0].update(lat=31.25), "离得太远"),
    (lambda w: place(w, "kerry")["dropoff"][0].update(lat=31.2251), "不是同一处"),
    (lambda w: w["products"][1].update(w["products"][0], riderClassify="express"), "价格并列"),
    (lambda w: w["drivers"][1].update(plate=w["drivers"][0]["plate"]), "车牌有重复"),
])
def test_the_check_reports_each_kind_of_problem(monkeypatch, change, message):
    assert any(message in line for line in broken(monkeypatch, change))
