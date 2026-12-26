"""打车城市的素材、生成和检查。素材在 ../materials/*.yaml，生成到 ../scenes 和 ../accounts。

build   素材 → 城市文件和账户文件（--check 只比较）
check   检查地点能不能唯一搜到、会不会混在一起、价格有没有并列，出题前必须通过
"""
from __future__ import annotations

from pathlib import Path

import yaml

RIDE = Path(__file__).resolve().parents[1]
MATERIALS = RIDE / "materials"
SCENES = RIDE / "scenes"
ACCOUNTS = RIDE / "accounts"


def list_materials() -> list[Path]:
    return sorted(MATERIALS.glob("ride-*.yaml"))


def load_material(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def aliases(material: dict) -> dict[str, list[str]]:
    """地点编号 → 别名；第一个是题目里用的叫法。"""
    return {f"{material['prefix']}-{row[0]}": list(row[6]) for row in material["places"]}
