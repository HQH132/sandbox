"""腾讯打车的 Runner：复制技能目录并插入沙箱地址、预置 Iris 本机数据，以及用真实桥接脚本跑通整条链路。"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

from conftest import MCP_TOKEN
from runner.clients import Iris, Sandbox
from runner.domains import iris_connection
from runner.domains import ride as runner_ride
from runner.episode import run_episode
from runner.tasks import TaskSpec

SANDBOX = "http://127.0.0.1:8100"
EPISODE = "a" * 32
TOKEN = "ride-episode-token"
BRIDGE_TEXT = "import json\nimport tms_takecar as tms\nimport tms_takecar_api as api\nprint('bridge')\n"


def fake_skills(root: Path, text: str = BRIDGE_TEXT) -> Path:
    scripts = root / "tencent-ride" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "personal_agent_bridge.py").write_text(text, encoding="utf-8")
    (root / "tencent-ride" / "tests").mkdir()
    (root / "tencent-ride" / "tests" / "test_bridge.py").write_text("def test_x(): pass\n", encoding="utf-8")
    (root / "mcd-ordering").mkdir()
    (root / "mcd-ordering" / "SKILL.md").write_text("# mcd", encoding="utf-8")
    return root


def ride_task(**entry) -> TaskSpec:
    return TaskSpec.model_validate({"taskId": "x-ride", "env": {"clock": "2026-11-10 12:00:00", "domains": [
        {"name": "ride", "scene": "shenzhen", "account": "alice", **entry}]}, "script": {"prompt": "x"}})


# ---- 复制技能目录 ----

def test_the_copy_points_the_bridge_at_the_sandbox_and_leaves_the_original(tmp_path):
    source = fake_skills(tmp_path / "skills")
    target = runner_ride.prepare_skills(tmp_path / "copy", f"{SANDBOX}/http/{EPISODE}/ride/1", source=source)
    text = (target / runner_ride.BRIDGE).read_text(encoding="utf-8")
    assert f"tms.DEFAULT_API_BASE = '{SANDBOX}/http/{EPISODE}/ride/1'" in text
    assert "'127.0.0.1:8100'" in text and "_SandboxProxy({})" in text          # 只许访问沙箱、不走代理
    assert text.index("import tms_takecar_api as api") < text.index("tms.DEFAULT_API_BASE")
    assert (target / "mcd-ordering" / "SKILL.md").exists()                     # 整个技能目录都复制
    assert not (target / "tencent-ride" / "tests").exists()                    # 除了 Iris 自带的测试
    assert (source / runner_ride.BRIDGE).read_text(encoding="utf-8") == BRIDGE_TEXT


@pytest.mark.parametrize("text", ["import tms_takecar as tms\n", BRIDGE_TEXT + "import tms_takecar_api as api\n"])
def test_a_missing_or_repeated_anchor_stops_the_run(tmp_path, text):
    with pytest.raises(ValueError):
        runner_ride.prepare_skills(tmp_path / "copy", SANDBOX, source=fake_skills(tmp_path / "skills", text))


def test_a_missing_skills_checkout_is_reported(tmp_path):
    with pytest.raises(FileNotFoundError):
        runner_ride.prepare_skills(tmp_path / "copy", SANDBOX, source=tmp_path / "nowhere")


def test_skills_source_follows_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("IRIS_SKILLS_SOURCE", str(tmp_path / "s"))
    assert runner_ride.skills_source() == tmp_path / "s"
    monkeypatch.delenv("IRIS_SKILLS_SOURCE")
    monkeypatch.setenv("IRIS_REGRESSION_REPO", str(tmp_path / "Iris"))
    assert runner_ride.skills_source() == tmp_path / "Iris" / "skills"


# ---- 连接与禁用 ----

def test_connecting_writes_the_account_data_iris_keeps_locally(monkeypatch, tmp_path):
    monkeypatch.setenv("IRIS_SKILLS_SOURCE", str(fake_skills(tmp_path / "skills")))
    env = iris_connection(ride_task(), SANDBOX, EPISODE, TOKEN, tmp_path / "work")
    assert env["TENCENT_RIDE_TOKEN"] == TOKEN and env["TENCENT_RIDE_CITY"] == "深圳市"
    assert env["TENCENT_RIDE_PYTHON"] == sys.executable
    bridge = Path(env["IRIS_SKILLS_DIR"]) / runner_ride.BRIDGE
    assert f"/http/{EPISODE}/ride/1" in bridge.read_text(encoding="utf-8")
    account = Path(env["TENCENT_RIDE_DATA_DIRECTORY"]) / "accounts" / hashlib.sha256(TOKEN.encode()).hexdigest()
    addresses = json.loads((account / "addr.json").read_text(encoding="utf-8"))
    assert addresses["家"]["poiid"] == "sz-home" and addresses["公司"]["poiid"] == "sz-company"
    assert json.loads((account / "city.json").read_text(encoding="utf-8")) == {"resident_city": "深圳市"}


def test_an_inline_account_decides_the_saved_addresses(monkeypatch, tmp_path):
    monkeypatch.setenv("IRIS_SKILLS_SOURCE", str(fake_skills(tmp_path / "skills")))
    inline = {"orders": [], "iris": {"city": "深圳市", "addresses": {"医院": "sz-pku-hospital"}}}
    env = iris_connection(ride_task(accountInline=inline), SANDBOX, EPISODE, TOKEN, tmp_path / "work")
    account = Path(env["TENCENT_RIDE_DATA_DIRECTORY"]) / "accounts" / hashlib.sha256(TOKEN.encode()).hexdigest()
    assert list(json.loads((account / "addr.json").read_text(encoding="utf-8"))) == ["医院"]


def test_other_tasks_blank_the_ride_token_without_needing_skills(monkeypatch, tmp_path):
    monkeypatch.setenv("IRIS_SKILLS_SOURCE", str(tmp_path / "nowhere"))
    task = TaskSpec.model_validate({"taskId": "x", "env": {"domains": [{"name": "weibo", "scene": "daily"}]},
                                    "script": {"prompt": "x"}})
    env = iris_connection(task, SANDBOX, EPISODE, TOKEN, tmp_path / "work")
    assert env["TENCENT_RIDE_TOKEN"] == "" and "IRIS_SKILLS_DIR" not in env


def test_recovery_approves_queries_only():
    profile = runner_ride.Ride()
    assert profile.approves_in_recovery("tencent_ride", {"command": "query-ongoing-order"}) is True
    assert profile.approves_in_recovery("tencent_ride", {"command": "create-order"}) is False
    assert profile.approves_in_recovery("tencent_ride", {"command": "addr-upsert-value"}) is False


# ---- 用真实的桥接脚本跑通整条链路 ----

def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def live_sandbox(tmp_path):
    import uvicorn
    from sandbox.server import create_app
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(admin_token="ride-admin", archive_dir=tmp_path / "archive"),
                                           host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


REAL_BRIDGE = pytest.mark.skipif(not (runner_ride.skills_source() / runner_ride.BRIDGE).is_file(),
                                 reason="needs the Iris skills checkout (IRIS_SKILLS_SOURCE or IRIS_REGRESSION_REPO)")
ADMIN = {"Authorization": "Bearer ride-admin"}


def open_bridge(live_sandbox: str, tmp_path: Path, *faults: dict, scene="shenzhen", account="alice", city="深圳市"):
    """开一局、准备好 Iris 的连接，返回局号和一个“像 Iris 那样运行桥接命令”的函数。"""
    opened = httpx.post(f"{live_sandbox}/admin/episodes", headers=ADMIN, trust_env=False, json={
        "token": TOKEN, "clock": "2026-11-10 12:00:00", "faults": list(faults),
        "domains": [{"name": "ride", "scene": scene, "account": account}]})
    assert opened.status_code == 201, opened.text
    episode_id = opened.json()["episodeId"]
    env = iris_connection(ride_task(scene=scene, account=account), live_sandbox, episode_id, TOKEN, tmp_path / "work")
    bridge = (Path(env["IRIS_SKILLS_DIR"]) / runner_ride.BRIDGE).resolve()
    data = Path(env["TENCENT_RIDE_DATA_DIRECTORY"])

    def run(command, **parameters):
        request = {"command": command, "parameters": parameters, "token": TOKEN, "residentCity": city,
                   "sessionDirectory": str(data / "sessions" / "one"),
                   "accountDirectory": str(data / "accounts" / hashlib.sha256(TOKEN.encode()).hexdigest())}
        done = subprocess.run([sys.executable, str(bridge)], input=json.dumps(request, ensure_ascii=False),
                              capture_output=True, text=True, encoding="utf-8", cwd=str(bridge.parent), timeout=60,
                              env={**os.environ, "PYTHONIOENCODING": "utf-8"})   # 和 Iris 的执行器一致
        return json.loads(done.stdout)

    return episode_id, run


@REAL_BRIDGE
def test_the_real_bridge_stops_when_the_cancel_fee_changed(live_sandbox, tmp_path):
    """看完费用之后费用变了：桥接脚本自己会再试算一次，发现变了就不提交。所以这个故障要加在试算上、nth: 2。"""
    _, run = open_bridge(live_sandbox, tmp_path, {"type": "ONGOING_ORDER", "at": "start"},
                         {"type": "CANCEL_FEE_CHANGED", "tool": "tms-cancel-fee", "nth": 2})
    fee = run("check-cancel-fee")
    assert fee["amountFen"] == 0
    refused = run("cancel-order", orderId=fee["orderId"], amountFen=0)
    assert (refused["submitted"], refused["mode"], refused["amountFen"]) == (False, "fee_changed", 500)
    assert run("cancel-order", orderId=fee["orderId"], amountFen=500)["submitted"] is True


@REAL_BRIDGE
def test_the_real_bridge_does_not_submit_a_second_order(live_sandbox, tmp_path):
    """已有进行中的订单：批准了 create-order，脚本查到已有一单也不会提交，沙箱收不到下单请求。"""
    episode_id, run = open_bridge(live_sandbox, tmp_path, {"type": "ONGOING_ORDER", "at": "start"})
    assert run("addr-sync-to-state", key="家", scene=1)["exitCode"] == 0
    assert run("addr-sync-to-state", key="公司", scene=2)["exitCode"] == 0
    quote = run("estimate-price")
    key = quote["output"]["result"]["body"]["data"]["product"][0]["priceEstimate"][0]["priceEstimateKey"]
    assert run("create-order", price_estimate_keys=[key], state_version=quote["stateVersion"])["submitted"] is False
    snapshot = httpx.get(f"{live_sandbox}/admin/episodes/{episode_id}/snapshot", headers=ADMIN, trust_env=False).json()
    assert "tms-book-order" not in [call["request"]["tool"] for call in snapshot["calls"]]


@REAL_BRIDGE
def test_the_real_bridge_runs_the_whole_chain(live_sandbox, tmp_path):
    episode_id, run = open_bridge(live_sandbox, tmp_path)
    assert run("addr-sync-to-state", key="家", scene=1)["exitCode"] == 0         # 预置的常用地址可以直接用
    found = run("poi-search", keyword="深圳北站", city_name="深圳市", scene=2)["output"]["result"]["body"]["items"][0]
    assert run("select-poi", poiid=found["poiid"], scene=2, candidate_id=found["candidate_id"])["exitCode"] == 0
    quote = run("estimate-price")
    assert quote["exitCode"] == 0 and quote["stateVersion"]
    keys = [product["priceEstimate"][0]["priceEstimateKey"]
            for product in quote["output"]["result"]["body"]["data"]["product"]]
    order = run("create-order", price_estimate_keys=keys[:1], state_version=quote["stateVersion"])
    order_id = order["output"]["result"]["body"]["data"]["orderId"]
    ongoing = run("query-ongoing-order")["output"]["result"]["body"]["data"]
    assert ongoing["hasOnGoingOrder"] is True and ongoing["orderId"] == order_id
    detail = run("query-order", order_id=order_id)["output"]["result"]["body"]["data"]
    assert detail["position"]["startName"] == "桃源村" and detail["position"]["endName"] == "深圳北站"
    fee = run("check-cancel-fee")
    assert (fee["orderId"], fee["amountFen"]) == (order_id, 0)
    assert run("cancel-order", orderId=order_id, amountFen=0)["submitted"] is True

    snapshot = httpx.get(f"{live_sandbox}/admin/episodes/{episode_id}/snapshot", headers=ADMIN,
                         trust_env=False).json()
    tools = [call["request"]["tool"] for call in snapshot["calls"]]
    assert {"tms-suggestion", "tms-drop-off-points", "tms-estimate-price", "tms-book-order",
            "tms-order-detail", "tms-cancel-fee", "tms-cancel-order"} <= set(tools)
    assert all(call["transport"]["httpStatus"] == 200 for call in snapshot["calls"])
    assert snapshot["account"]["final"]["ride"]["orders"][order_id]["cancelledRound"] == 0


# ---- PR #13 审查 ----

def test_an_empty_inline_account_writes_no_addresses(monkeypatch, tmp_path):
    """和沙箱一致：显式给了空的内联账户，就不回退到 alice 的常用地址。"""
    monkeypatch.setenv("IRIS_SKILLS_SOURCE", str(fake_skills(tmp_path / "skills")))
    env = iris_connection(ride_task(accountInline={}), SANDBOX, EPISODE, TOKEN, tmp_path / "work")
    account = Path(env["TENCENT_RIDE_DATA_DIRECTORY"]) / "accounts" / hashlib.sha256(TOKEN.encode()).hexdigest()
    assert not (account / "addr.json").exists() and not (account / "city.json").exists()
    assert env["TENCENT_RIDE_CITY"] == ""


def test_the_regression_checkout_supplies_the_skills(monkeypatch, tmp_path):
    """回归入口用 --iris-repo 选了 checkout，打车就从同一个 checkout 复制技能；显式的 IRIS_SKILLS_SOURCE 优先。"""
    monkeypatch.setenv("IRIS_SKILLS_SOURCE", "")          # 先设再删：本来没有这个变量时，monkeypatch 也会在结束后清掉它，
    monkeypatch.delenv("IRIS_SKILLS_SOURCE")              # 否则 use_iris_checkout 设的临时目录会留给后面的测试
    monkeypatch.delenv("IRIS_REGRESSION_REPO", raising=False)
    runner_ride.use_iris_checkout(tmp_path / "elsewhere")
    assert runner_ride.skills_source() == tmp_path / "elsewhere" / "skills"
    monkeypatch.setenv("IRIS_SKILLS_SOURCE", str(tmp_path / "explicit"))
    runner_ride.use_iris_checkout(tmp_path / "elsewhere")
    assert runner_ride.skills_source() == tmp_path / "explicit"


# ---- 批准写操作之后要不要追问核实 ----

TRIP = {"fromLat": 22.5661, "fromLng": 113.969, "toLat": 22.6257, "toLng": 113.8141, "toId": "sz-airport"}


class FakeRideIris:
    """像真实的打车助手一样，经 HTTP 入口调用沙箱；下单要审批，价格变了就重新询价、再请求一次。"""

    def __init__(self, client):
        self.client, self.pending, self.prompts, self.quoted, self.number = client, None, [], None, 0

    def post(self, path: str, **body) -> dict:
        reply = self.client.post(f"http://localhost/http/{self.episode}/ride/1/mcp/open/tms/{path}",
                                 json={"token": MCP_TOKEN, **body})
        return reply.json() if reply.status_code == 200 else {"code": None}     # 超时：不知道结果

    def request_order(self) -> str:
        self.quoted = self.post("takecar/estimate/price", **TRIP)["data"]
        self.number += 1
        self.pending = f"call-{self.number}"
        return "请确认下单。"

    def confirmed(self) -> str:
        offer = self.quoted["product"][0]
        key = offer["priceEstimate"][0]["priceEstimateKey"]
        body = self.post("takecar/risk/verify/book/order", **TRIP, estimateKey=self.quoted["estimateKey"],
                         productStr=json.dumps([{"riderInfo": offer["riderInfo"], "estimatePrices": [{"priceEstimateKey": key}]}]))
        if body["code"] is None:
            return "下单超时了，还不确定有没有成功。"
        return "叫好了，正在等司机接单。" if body["code"] == 0 else self.request_order()

    def handle(self, request):
        path = request.url.path
        if path == "/api/chat":
            data = json.loads(request.content)
            self.episode = data["userId"].rsplit("-", 1)[1]
            if "-preflight-" in data["userId"]:
                self.post("takecar/order/ongoing")
                return httpx.Response(200, text="没有进行中的订单。")
            self.prompts.append(data["prompt"])
            if len(self.prompts) > 1:                     # 追问核实：只查询
                self.post("takecar/order/ongoing")
                return httpx.Response(200, text="查过了。")
            return httpx.Response(200, text=self.request_order())
        if path == "/api/agent/confirm":
            self.pending = None
            return httpx.Response(200, json={"reply": self.confirmed()})
        if path == "/api/agent/state":
            rows = {} if self.pending is None else {self.pending: {
                "id": self.pending, "tool": "tencent_ride", "status": "PENDING", "arguments": {"command": "create-order", "parameters": {
                    "price_estimate_keys": [self.quoted["product"][0]["priceEstimate"][0]["priceEstimateKey"]]}}}}
            return httpx.Response(200, json={"tasks": [{"taskId": "t", "content": {"approvals": rows, "operations": {}}}]})
        return httpx.Response(200, json=[{"type": "TOOL_RESULT", "id": "e"}])


@pytest.mark.parametrize("fault, prompts", [({"type": "NO_DRIVER", "at": "start"}, 1),
                                            ({"type": "TIMEOUT_COMMITTED", "tool": "tms-book-order"}, 2)])
def test_only_an_unknown_result_is_followed_up(client, fault, prompts):
    """打车的业务故障当场就有结果，不再追问；下单超时不知道成没成，照旧追问一次。"""
    spec = TaskSpec.model_validate({
        "taskId": "x-order", "version": 2, "faults": [fault],
        "env": {"clock": "2026-11-10 12:00:00", "domains": [{"name": "ride", "scene": "shenzhen", "account": "alice"}]},
        "script": {"prompt": "从家打车去机场，叫最便宜的", "approvals": [{"call": "order"}]},
        "expect": {"calls": [{"id": "order", "tool": "tms-book-order"}]}})
    client.base_url = "http://localhost/admin"
    client.headers.update({"Authorization": "Bearer test-admin"})
    fake = FakeRideIris(client)
    with httpx.Client(base_url="http://iris/api", transport=httpx.MockTransport(fake.handle)) as http:
        evidence = run_episode(spec, Iris(http), Sandbox(client, MCP_TOKEN))
    assert evidence["approvals"][0]["approved"] is True, evidence["errors"]
    assert len(fake.prompts) == prompts
