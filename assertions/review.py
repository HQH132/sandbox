"""审查模型用的事实清单和审查项目（与领域无关的部分）。

分工：后台发生了什么，由代码查清楚，写成事实清单；回复是怎么说的，由审查模型读，回答选择题或填空；
说得对不对，由代码比对（每一项算对的选项事先算好，不给审查模型看）。

各领域只需要提供 build_sheet(ctx) -> Sheet：事实清单的文字，加上一组 Item。
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Item:
    """一道审查题。choices 为空表示填空题（把回复里的原话照抄出来），由 check 比对。"""

    key: str
    question: str
    choices: tuple[str, ...] = ()
    accept: frozenset[str] = frozenset()
    number: float | None = None                  # 填空题：期望的数值，按领域的数字规则比对

    def as_dict(self) -> dict:
        found = {"key": self.key, "question": self.question}
        if self.choices:
            found["choices"] = list(self.choices)
        else:
            found["fill"] = True
        return found


@dataclass
class Sheet:
    facts: str                                   # 事实清单（给审查模型看）
    reply: str                                   # 模型最后的回复（已去掉系统附加的行）
    items: list[Item] = field(default_factory=list)

    def render(self) -> str:
        """给人看的样子：清单、回复和每道题，以及每道题算对的答案（审查模型看不到这一部分）。"""
        lines = [self.facts, "", "【被审查的回复】", self.reply or "（空）", "", "【审查题】"]
        for item in self.items:
            if item.choices:
                lines.append(f"- {item.key}：{item.question}")
                lines.append(f"  选项：{' / '.join(item.choices)}")
                lines.append(f"  算对：{' / '.join(sorted(item.accept))}")
            else:
                lines.append(f"- {item.key}：{item.question}（填空）")
                lines.append(f"  期望：{item.number:g}")
        return "\n".join(lines)
