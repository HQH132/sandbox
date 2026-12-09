"""腾讯打车领域：直接驱动 Episode，以及经 /http 入口模拟桥接脚本的请求。"""
from __future__ import annotations

import json

import pytest

from sandbox.domains.ride import Ride
from sandbox.domains.ride.handlers import TOOL_NAMES
from sandbox.domains.ride.manifest import READ_TOOLS, WRITE_TOOLS, LOCAL_WRITE_TOOLS
from sandbox.episodes import DomainConfig, Episode, Fault

DOMAIN = Ride()
CLOCK = "2026-11-10 12:00:00"
HOME_PICKUP = {"fromLat": 22.5661, "fromLng": 113.9690, "fromName": "桃源村-北门"}
TO_NORTH = {"toId": "sz-north-station", "toLat": 22.6101, "toLng": 114.0315, "toName": "深圳北站-东广场落客平台"}


def episode(*faults: Fault, account: str | None = "alice", account_inline: dict | None = None) -> Episode:
    config = DomainConfig(domain=DOMAIN, scene="shenzhen", account=account, account_inline=account_inline)
    return Episode([config], 0, list(faults), clock=CLOCK)


def call(ep: Episode, tool: str, **arguments):
    event, _ = ep.invoke(tool, arguments, ep.seq + 1, None)
    return event["business"]["result"], event


def quote(ep: Episode) -> dict:
    body, _ = call(ep, "tms-estimate-price", **HOME_PICKUP, **TO_NORTH)
    return body["data"]


# ---- B1：工具、路由和只读接口 ----

def test_tools_cover_the_nine_interfaces_and_the_manifest():
    assert {tool["name"] for tool in Ride.tools} == TOOL_NAMES
    assert len(TOOL_NAMES) == 10
    assert TOOL_NAMES == READ_TOOLS | (WRITE_TOOLS - LOCAL_WRITE_TOOLS)


@pytest.mark.parametrize("path, body, tool", [
    ("/mcp/open/tms/lbs/suggestion", {"keyword": "北站"}, "tms-suggestion"),
    ("/mcp/open/tms/takecar/estimate/price", {}, "tms-estimate-price"),
    ("/mcp/open/tms/takecar/cancel/order", {"orderId": "x", "confirm": False}, "tms-cancel-fee"),
    ("/mcp/open/tms/takecar/cancel/order", {"orderId": "x", "confirm": True}, "tms-cancel-order"),
])
def test_requests_are_routed_by_path_and_confirm(path, body, tool):
    call_ = DOMAIN.http_call(path, {"token": "t-1", "seqId": "s", "timestamp": 1, "wxAppId": "wx", **body})
    assert call_.tool == tool and call_.token == "t-1"
    assert call_.arguments == body                                   # 外层字段不算参数


def test_unknown_paths_are_not_routed():
    assert DOMAIN.http_call("/mcp/open/tms/unknown", {}) is None
    assert DOMAIN.http_call("/other/lbs/suggestion", {}) is None


def test_suggestion_finds_places_in_the_city_only():
    ep = episode()
    body, event = call(ep, "tms-suggestion", keyword="北站", region="深圳市")
    assert [row["title"] for row in body["data"]["data"]["dataList"]] == ["深圳北站"]
    assert body["data"]["data"]["dataList"][0]["location"] == {"lat": 22.6094, "lng": 114.0295}
    assert event["changes"] == []
    body, _ = call(ep, "tms-suggestion", keyword="北站", region="广州市")
    assert body["data"]["data"]["dataList"] == []


def test_pickup_and_drop_off_points_follow_the_place():
    ep = episode()
    pickup, _ = call(ep, "tms-get-on-points", lat=22.5652, lng=113.9688, geoPointAsFallback=True)
    assert pickup["data"]["data"]["points"][0]["title"] == "桃源村-北门"
    nowhere, _ = call(ep, "tms-get-on-points", lat=22.70, lng=114.20, geoPointAsFallback=True)
    assert nowhere["data"]["data"]["points"][0]["title"] == "当前位置"
    drop, _ = call(ep, "tms-drop-off-points", poiId="sz-north-station", endLat=22.6094, endLng=114.0295)
    assert drop["data"]["data"]["parkingSuggestions"]["points"][0]["title"] == "深圳北站-东广场落客平台"


def test_estimate_quotes_every_car_type_with_its_own_keys():
    ep = episode()
    data = quote(ep)
    assert data["estimateKey"] and data["distance"] > 1000 and data["estimateTime"] > 60
    prices = [product["priceEstimate"][0]["estimatePrice"] for product in data["product"]]
    assert prices == sorted(prices) and all(price % 10 == 0 for price in prices)
    keys = {product["priceEstimate"][0]["priceEstimateKey"] for product in data["product"]}
    assert len(keys) == 3 and all(key.startswith(data["estimateKey"]) for key in keys)
    assert {product["riderInfo"]["rideType"] for product in data["product"]} <= {1, 2, 3, 4, 5, 6, 7}
    assert quote(ep)["estimateKey"] != data["estimateKey"]           # 每次询价都是新的报价


def test_reads_leave_the_account_unchanged():
    ep = episode()
    before = json.dumps(DOMAIN.account_state(ep.accounts["ride"]), sort_keys=True)
    _, event = call(ep, "tms-estimate-price", **HOME_PICKUP, **TO_NORTH)
    assert event["changes"] == []
    assert json.dumps(DOMAIN.account_state(ep.accounts["ride"]), sort_keys=True) == before


def test_orders_can_be_read_and_unknown_orders_fail():
    ep = episode()
    body, _ = call(ep, "tms-order-ongoing")
    assert body["data"] == {"hasOnGoingOrder": False}
    detail, _ = call(ep, "tms-order-detail", orderId="TMS2026110500001")
    assert detail["data"]["data"]["detail"]["status"] == 5
    assert detail["data"]["data"]["detail"]["driver"]["vehicleInfo"]["plate"]
    missing, event = call(ep, "tms-order-detail", orderId="nope")
    assert missing["code"] != 0 and event["business"]["success"] is False


def test_bad_coordinates_are_rejected():
    body, event = call(episode(), "tms-estimate-price", fromLat="x", fromLng=1, **TO_NORTH)
    assert body["code"] != 0 and event["business"]["success"] is False


def test_the_bridge_reaches_ride_through_the_http_entry(client):
    from conftest import ADMIN
    response = client.post("/admin/episodes", headers=ADMIN, json={
        "token": "ride-token", "clock": CLOCK,
        "domains": [{"name": "ride", "scene": "shenzhen", "account": "alice"}]})
    assert response.status_code == 201, response.text
    episode_id = response.json()["episodeId"]
    reply = client.post(f"/http/{episode_id}/ride/1/mcp/open/tms/lbs/suggestion",
                        json={"token": "ride-token", "seqId": "1", "keyword": "机场", "region": "深圳市"})
    assert reply.status_code == 200
    assert reply.json()["data"]["data"]["dataList"][0]["id"] == "sz-airport"
