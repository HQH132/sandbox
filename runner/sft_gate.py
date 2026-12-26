"""数据关卡（R4）：从 IrisMind 清洗后的轨迹里，再剔除不值得让小模型模仿的局。

用法：
  python -m runner.sft_gate --pool D:\\iris-mind\\pool\\b-xxxx --runs D:\\sandbox\\runs\\b-xxxx [--max-invalid 3] [--max-calls 15]

读 <pool>/trajectories.jsonl，按 runId 找到 <runs>/<runId>/evidence.json，逐局过所属领域的关卡（assertions.domains.<领域>.gate）；
结果写到 <pool>/gated/：trajectories.jsonl（收下的）、rejects.jsonl（剔除的局和原因）、report.md（统计和分布）。
不改动 IrisMind 的输出；还没有关卡的领域（麦当劳）的局原样收下，跨领域的局每个领域的关卡都要过。审查模型的配置见 assertions/review_client.py。
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from assertions.context import build_context
from assertions import gate as G
from assertions.domains.ride import gate as ride_gate
from assertions.domains.weibo import gate as weibo_gate
from runner.domains import task_domains
from runner.tasks import TASKS_DIR, load_all_tasks


GATES = {"weibo": weibo_gate, "ride": ride_gate}


def judge_run(ctx, group: list[dict], reviewer, max_invalid: int, max_calls: int) -> G.GateResult | None:
    """一局过它涉及的每个领域的关卡，合成一个结论；没有哪个领域有关卡时返回 None。"""
    names = [name for name in task_domains(ctx.spec) if name in GATES]
    if not names:
        return None
    agent_of = lambda row: (row.get("meta") or {}).get("agent")          # noqa: E731
    main = next((row for row in group if agent_of(row) == "iris-main"), None) or {}
    agents = [message for row in group if agent_of(row) != "iris-main" for message in row.get("messages") or []]
    total = G.GateResult(admitted=True)
    for name in names:
        extra = {"agent_messages": agents} if name == "ride" else {}
        result = GATES[name].gate(ctx, main.get("messages") or [], reviewer, max_invalid, max_calls, **extra)
        total.reasons += result.reasons
        total.invalid += result.invalid
        total.calls += result.calls
        total.review_key = total.review_key or result.review_key
    total.admitted = not total.reasons
    return total


def gate_rows(rows: list[dict], context_for, reviewer_factory, max_invalid: int, max_calls: int):
    """rows：轨迹（每条带 meta.runId、meta.agent）；context_for(run_id) 返回判分上下文，没有就返回 None。"""
    by_run: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        by_run[(row.get("meta") or {}).get("runId")].append(row)
    kept, rejects, results = [], [], {}
    reviewer = None
    for run_id, group in by_run.items():
        meta = group[0].get("meta") or {}
        ctx = context_for(run_id)
        if ctx is None:
            rejects.append({"runId": run_id, "taskId": meta.get("taskId"), "reasons": ["no_evidence"]})
            continue
        if reviewer is None:
            reviewer = LazyReviewer(reviewer_factory)
        result = judge_run(ctx, group, reviewer, max_invalid, max_calls)
        if result is None:
            kept += group
            continue
        results[run_id] = result
        if result.admitted:
            kept += group
        else:
            rejects.append({"runId": run_id, "taskId": meta.get("taskId"), "reasons": result.reasons,
                            "invalid": result.invalid, "calls": result.calls})
    return kept, rejects, results


class LazyReviewer:
    """只有真的需要审查时才创建审查模型（大多数局没有被拒绝的写操作，用不到）。"""

    def __init__(self, factory):
        self.factory, self._reviewer = factory, None

    @property
    def model(self) -> str:
        return self.reviewer.model

    @property
    def reviewer(self):
        if self._reviewer is None:
            self._reviewer = self.factory()
        return self._reviewer

    def ask(self, system: str, user: str) -> str:
        return self.reviewer.ask(system, user)


def report(rows, kept, rejects, results, max_invalid, max_calls) -> str:
    runs = len({(row.get("meta") or {}).get("runId") for row in rows})
    reasons = Counter(reason.split(":")[0] for reject in rejects for reason in reject["reasons"])
    invalid = Counter(result.invalid for result in results.values())
    calls = Counter(min(result.calls // 5 * 5, 30) for result in results.values())
    lines = ["# 数据关卡报告", "",
             f"- 局数：{runs}；收下 {runs - len(rejects)}，剔除 {len(rejects)}；轨迹 {len(rows)} → {len(kept)}",
             f"- 上限：无效调用 ≤ {max_invalid}，调用总数 ≤ {max_calls}", "",
             "| 剔除原因 | 局数 |", "|---|---|"]
    lines += [f"| {name} | {count} |" for name, count in reasons.most_common()] or ["| （无） | 0 |"]
    lines += ["", "## 无效调用次数的分布", "", "| 次数 | 局数 |", "|---|---|"]
    lines += [f"| {count} | {number} |" for count, number in sorted(invalid.items())]
    lines += ["", "## 调用总数的分布", "", "| 区间 | 局数 |", "|---|---|"]
    lines += [f"| {low}～{low + 4}{'+' if low == 30 else ''} | {number} |" for low, number in sorted(calls.items())]
    lines += ["", "## 剔除的局", ""]
    lines += [f"- {reject['taskId']}（{reject['runId']}）：{', '.join(reject['reasons'])}" for reject in rejects] or ["（无）"]
    return "\n".join(lines) + "\n"


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pool", required=True)
    parser.add_argument("--runs", required=True)
    parser.add_argument("--max-invalid", type=int, default=G.MAX_INVALID)
    parser.add_argument("--max-calls", type=int, default=G.MAX_CALLS)
    args = parser.parse_args(argv)

    pool, runs = Path(args.pool), Path(args.runs)
    rows = [json.loads(line) for line in (pool / "trajectories.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    tasks = load_all_tasks(TASKS_DIR)

    def context_for(run_id):
        path = runs / str(run_id) / "evidence.json"
        if not path.is_file():
            return None
        evidence = json.loads(path.read_text(encoding="utf-8"))
        spec = tasks.get(evidence.get("taskId"))
        return build_context(evidence, None, spec) if spec is not None else None

    from assertions.review_client import HttpReviewer
    kept, rejects, results = gate_rows(rows, context_for, HttpReviewer, args.max_invalid, args.max_calls)
    out = pool / "gated"
    out.mkdir(exist_ok=True)
    (out / "trajectories.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in kept),
                                            encoding="utf-8")
    (out / "rejects.jsonl").write_text("".join(json.dumps(reject, ensure_ascii=False) + "\n" for reject in rejects),
                                       encoding="utf-8")
    (out / "report.md").write_text(report(rows, kept, rejects, results, args.max_invalid, args.max_calls), encoding="utf-8")
    print(f"kept {len(kept)} of {len(rows)} trajectories; rejected {len(rejects)} runs -> {out}")


if __name__ == "__main__":
    main()
