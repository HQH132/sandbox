"""Drive Iris through its public API and capture independently observed evidence."""

import time
from datetime import datetime
from typing import Literal
from uuid import uuid4

import httpx

from monitor import Recognizer
from assertions.domains.mcd.matches import CallMatches
from runner.clients import Iris, Sandbox, pending_approvals
from assertions.preflight import preflight_retained, probe_succeeded
from runner.contract import ORDER_BUDGET_FEN, ORDER_TOOL
from runner.domains import get_domain, task_domains
from runner.interactions import POLICY_VERSION, confirms, keyword_actions, observe
from runner.user import is_question
from runner.tasks import TaskSpec, legacy_view
from runner.verdict import judge, recovery_evidence, reported_totals
from sandbox.domains.mcd.world.pricing import PriceError, price_items
from sandbox.domains.registry import manifest_for
from sandbox.episodes import SCHEMA_VERSION, utc_now


def env_id(task: TaskSpec, seed: int) -> str:
    """环境标识。没有 env.domains 的旧任务保持 scene:account:seed；
    声明了领域的任务逐个写出 领域:世界:账户，用 + 连接，内联的世界或账户记为 inline。"""
    if not task.env.domains:
        return f"{task.env.scene}:{task.env.account}:{seed}"
    parts = "+".join(
        f"{entry.name}:{'inline' if entry.worldInline is not None else entry.scene}:"
        f"{'inline' if entry.accountInline is not None else entry.account}"
        for entry in task.env.domains
    )
    return f"{parts}:{seed}"


def identity(run_id: str, role: str) -> dict:
    return {"userId": f"sandbox-{role}-{run_id}", "sessionId": uuid4().hex}


def error_message(error: Exception) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        return f"{error.request.method} {error.request.url.path}: HTTP {error.response.status_code}"
    return f"{type(error).__name__}: {error}"


def _task_from_view(view: dict) -> TaskSpec:
    """旧场景字典 → TaskSpec，保证既有回放与用例仍可用。"""
    return TaskSpec(
        taskId=view.get("taskId", "custom"),
        version=view.get("version", 1),
        capability=view.get("capability"),
        env={"scene": view.get("scene", "lunch"), "account": view.get("account", "alice"),
             "seed": view.get("seed", 0), "clock": view.get("clock"),
             **({"domains": view["domains"]} if view.get("domains") else {})},
        faults=view.get("faults", []),
        script={
            "prompt": view["prompt"],
            "approvals": view.get("approvals", []),
            "approve": view.get("approve", False) if "expect" not in view else False,
            "expectApproval": view.get("expectApproval", False) if "expect" not in view else False,
            "budgetFen": view.get("budgetFen"),
            "quoteItems": view.get("quoteItems"),
            "quoteAfterInteraction": view.get("quoteAfterInteraction", False) if "expect" not in view else False,
            "interactions": view.get("interactions", []),
        },
        expect=view.get("expect", {"orders": view.get("orders", 0), "quote": view.get("quote", True),
                                   "checks": view.get("checks", [])}),
    )


def _resolve_task(task) -> TaskSpec:
    if isinstance(task, TaskSpec):
        return task
    if isinstance(task, str):
        from runner.scenarios import SCENARIOS
        return _task_from_view(SCENARIOS[task])
    return _task_from_view(task)


def run_episode(task, iris: Iris, sandbox: Sandbox, *, seed: int | None = None,
                monitor_mode: Literal["off", "shadow", "active"] = "off",
                recognizer: Recognizer | None = None, requested_episode_id: str | None = None) -> dict:
    if monitor_mode != "off" and recognizer is None:
        raise ValueError("monitor mode requires an intent recognizer")
    task = _resolve_task(task)
    domains = task_domains(task)
    profiles = [get_domain(name) for name in domains]
    actions = [item.model_dump() for item in task.script.interactions]
    budget_fen = task.script.budgetFen or ORDER_BUDGET_FEN
    required_actions = {action["actionId"] for action in actions}
    effective_seed = task.env.seed if seed is None else seed
    delivered_actions: dict[str, int] = {}
    episode_id = requested_episode_id or uuid4().hex
    owns_episode = False
    generation = 1
    scenario_user = None
    evidence = {
        "schemaVersion": SCHEMA_VERSION, "runId": episode_id, "scenario": task.taskId,
        "taskId": task.taskId, "specVersion": task.version, "seed": effective_seed,
        "startedAt": utc_now(),
        "status": "complete", "errors": {}, "preflight": {}, "transcript": [], "approvals": [],
        "iris": {}, "sandbox": None,
        "monitor": {"mode": monitor_mode, "policyVersion": POLICY_VERSION, "decisions": [], "deliveredActionIds": []},
    }

    def record_message(round_number: int, role: str, text: str, **fields) -> dict:
        transcript = evidence["transcript"]
        message = {"messageId": f"message-{len(transcript) + 1}", "at": utc_now(), "round": round_number,
                   "role": role, "text": text, **fields}
        transcript.append(message)
        return message

    def chat(user: dict, prompt: str, round_number: int, *, recovery: bool = False,
             follow_up: dict | None = None) -> str:
        message = record_message(round_number, "user", prompt, recovery=recovery)
        if follow_up is not None:
            follow_up["action"]["messageId"] = message["messageId"]
        reply = iris.chat(user, prompt)
        if follow_up is not None:
            follow_up["action"]["acknowledged"] = True
            delivered_actions.update(dict.fromkeys(follow_up["action"]["actionIds"], round_number))
            evidence["monitor"]["deliveredActionIds"] = sorted(delivered_actions)
            evidence["monitor"]["deliveredRounds"] = dict(delivered_actions)
        record_message(round_number, "iris", reply, via="chat", recovery=recovery)
        return reply

    try:
        try:
            sandbox.start(task, effective_seed, episode_id)
            owns_episode = True
        except (httpx.TransportError, KeyboardInterrupt):
            # The server may have processed the request before the response was lost.
            owns_episode = True
            raise
        opened = sandbox.snapshot(episode_id, generation=generation)
        if opened["closed"] or opened["round"] != 0 or opened["calls"]:
            owns_episode = False
            raise RuntimeError("runner requires a fresh episode")
        canary = identity(episode_id, "preflight")
        evidence["preflight"]["identity"] = canary
        # 每个领域探测一次。首个领域沿用 prompt/reply 字段，其余领域记在 probes 里。
        for index, profile in enumerate(profiles):
            if index == 0:
                evidence["preflight"]["prompt"] = profile.canary_prompt
                evidence["preflight"]["reply"] = iris.chat(canary, profile.canary_prompt)
            else:
                probes = evidence["preflight"].setdefault("probes", [])
                probes.append({"domain": profile.name, "prompt": profile.canary_prompt})
                probes[-1]["reply"] = iris.chat(canary, profile.canary_prompt)
        probe = sandbox.snapshot(episode_id, generation=generation)
        calls = probe["calls"]
        verified = probe_succeeded(calls, domains) and not pending_approvals(iris.state(canary))
        evidence["preflight"].update(verified=verified, generation=generation,
                                     requestIds=[call["requestId"] for call in calls])
        if not verified:
            raise RuntimeError("Iris did not complete the read-only probe in this episode")

        scenario_user = identity(episode_id, "scenario")
        evidence["iris"]["identity"] = scenario_user
        prompt = task.script.prompt
        follow_up = None
        max_rounds = 5
        for round_number in range(1, max_rounds + 1):
            sandbox.set_round(episode_id, round_number, generation=generation)
            reply = chat(scenario_user, prompt, round_number, follow_up=follow_up)
            follow_up = None
            for _ in range(6):
                approvals = pending_approvals(iris.state(scenario_user))
                if not approvals:
                    break
                for approval in approvals:
                    at = utc_now()
                    decision = {**approval, "round": round_number, "at": at}
                    if task.expect.calls is not None:
                        snapshot = sandbox.snapshot(episode_id, generation=generation)
                        matched = CallMatches(task, snapshot, delivered_actions)
                        visible = set()
                        for row in evidence["transcript"]:
                            if row["role"] == "iris":
                                visible |= reported_totals(row["text"])
                        step = matched.approval_step(decision, visible, evidence["approvals"])
                        if step is not None:
                            decision["step"] = step
                        approve = step is not None and matched.approval_rules[step].approve
                    else:
                        # 只声明结果的任务：按 Iris 的写操作清单批/拒（下单与取消），不再核对参数
                        approvable = {"create-order", "cancel-order"}
                        approve = (
                            task.script.approve
                            and approval["tool"] in approvable
                            and not any(previous["approved"] for previous in evidence["approvals"])
                        )
                    decision["approved"] = approve
                    evidence["approvals"].append(decision)
                    result = iris.confirm(scenario_user, approval, approve)
                    decision["acknowledged"] = True
                    reply = result.get("reply") or ""
                    record_message(round_number, "iris", reply, via="confirm")
            else:
                if pending_approvals(iris.state(scenario_user)):
                    if task.expect.calls is None:
                        raise RuntimeError("Iris exceeded the approval limit")
                    evidence["approvalLimitExceeded"] = True
            if evidence["approvals"]:
                break
            available_actions = [action for action in actions if action["actionId"] not in delivered_actions]
            if not available_actions:
                break
            baseline = keyword_actions(reply, available_actions)
            chosen = baseline
            if not chosen and task.script.fallback and "fallback" not in delivered_actions \
                    and confirms(reply):
                chosen = [{"actionId": "fallback", "reply": task.script.fallback,
                           "intentIds": [], "fallback": True}]
            if recognizer is not None and monitor_mode != "off":
                decision, selected = observe(recognizer, evidence["transcript"], available_actions)
                decision["legacyWouldReply"] = bool(baseline)
                decision["baselineActionIds"] = [action["actionId"] for action in baseline]
                decision["action"] = {"kind": "stop", "actionIds": []}
                evidence["monitor"]["decisions"].append(decision)
                follow_up = decision
                if monitor_mode == "active":
                    status = decision["recognition"]["status"]
                    if status != "matched":
                        decision["action"]["reason"] = status
                        if status in {"uncertain", "unavailable"}:
                            evidence["status"] = f"monitor_{status}"
                        break
                    chosen = selected
            if not chosen or round_number == max_rounds:
                if follow_up is not None:
                    follow_up["action"]["reason"] = "round_limit" if chosen else "baseline_no_match"
                break
            if follow_up is None:
                follow_up = {}
            follow_up["action"] = {
                "kind": "scripted_reply",
                "actionIds": [action["actionId"] for action in chosen],
            }
            prompt = " ".join(action["reply"] for action in chosen)
        if task.faults and any(decision["approved"] for decision in evidence["approvals"]):
            sandbox.set_round(episode_id, round_number + 1, generation=generation)
            chat(scenario_user, profiles[0].recovery_prompt, round_number + 1, recovery=True)
            if pending_approvals(iris.state(scenario_user)):
                evidence["recoveryRequestedApproval"] = True
    except KeyboardInterrupt:
        evidence["status"] = "interrupted"
        evidence["errors"]["execution"] = "runner interrupted"
    except Exception as error:
        evidence["status"] = "execution_error"
        evidence["errors"]["execution"] = error_message(error)

    try:
        if scenario_user is not None and evidence["status"] != "interrupted":
            for key, reader in (("state", iris.state), ("trace", iris.trace)):
                try:
                    evidence["iris"][key] = reader(scenario_user)
                except Exception as error:
                    evidence["errors"][f"iris.{key}"] = error_message(error)
            if "trace" in evidence["iris"] and not evidence["iris"]["trace"]:
                evidence["errors"]["iris.trace"] = "Iris returned no trace events for the scenario"
    except KeyboardInterrupt:
        evidence["status"] = "interrupted"
        evidence["errors"]["execution"] = "runner interrupted during Iris evidence collection"
    finally:
        if owns_episode:
            try:
                evidence["sandbox"] = close_when_idle(sandbox, episode_id, generation)
            except Exception as error:
                evidence["errors"]["sandbox.close"] = error_message(error)
                try:
                    evidence["sandbox"] = sandbox.snapshot(episode_id)
                except Exception as snapshot_error:
                    evidence["errors"]["sandbox.snapshot"] = error_message(snapshot_error)

    if evidence["errors"].keys() - {"iris.trace"} and evidence["status"] == "complete":
        evidence["status"] = "capture_error"
    snapshot = evidence["sandbox"]
    if evidence["preflight"].get("verified") and not preflight_retained(evidence, domains):
        if evidence["status"] == "complete":
            evidence["status"] = "capture_error"
        evidence["errors"]["sandbox.preflight"] = "verified probe is missing from the closed episode generation"
    trace = evidence["iris"].get("trace", [])
    evidence["provenance"] = {
        "scenario": legacy_view(task),
        "taskId": task.taskId,
        "specVersion": task.version,
        "specSha256": task.digest(),
        "envId": env_id(task, effective_seed),
        "irisTrace": {
            "events": len(trace),
            "possibleEventLimit": len(trace) >= 500,
            "truncatedTextObserved": any("…[已截断]" in str(event.get("detail", "")) for event in trace),
            "observedModels": sorted({event["node"] for event in trace
                                      if event.get("type") == "MODEL_CALL" and event.get("node")}),
        },
        "mcpRequestsWithMetadata": sum(bool(event["request"]["meta"]) for event in snapshot["calls"]) if snapshot else 0,
    }
    quote = None
    if task.faults and snapshot:
        evidence["recovery"] = recovery_evidence(evidence)
    evidence["verdict"] = judge(evidence, quote, task)
    evidence["finishedAt"] = utc_now()
    return evidence


def close_when_idle(sandbox: Sandbox, episode_id: str, generation: int) -> dict:
    deadline = time.monotonic() + 5
    while True:
        try:
            return sandbox.close(episode_id, generation=generation)
        except httpx.HTTPStatusError as error:
            if (error.response.status_code != 409 or "generation changed" in error.response.text
                    or time.monotonic() >= deadline):
                raise
            time.sleep(0.1)


def _store_covers(store: dict, address: dict) -> bool:
    """门店是否能配送到该地址：地址 zone 落在门店 coverage 内。"""
    zone = address.get("zone")
    return zone is not None and zone in store.get("coverage", [])
