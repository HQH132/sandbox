"""把打车城市素材生成沙箱能直接加载的城市文件和账户文件。

用法：
    python -m sandbox.domains.ride.world.build            # 生成
    python -m sandbox.domains.ride.world.build --check    # 只检查现有文件和素材是否一致
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sandbox.domains.ride.world import ACCOUNTS, SCENES, list_materials, load_material

NOTE = "由 materials/{name} 生成，不要手改。未校准：坐标是近似值，价格规则、司机、账户是虚构的。"
RIDE_TYPES = {"discount": 1, "express": 2, "comfort": 3}


def place(prefix: str, row: list) -> dict:
    key, title, address, adcode, lat, lng, names, pickup, *rest = row
    # 上车点在大门外几十米。只写了上车点的地点，上下车是同一处：这样用常用地址询价和搜地点询价，价格一样
    gate = {"lat": round(lat + 0.0004, 4), "lng": round(lng + 0.0004, 4)}
    drop = {"title": rest[0], "lat": round(lat - 0.0004, 4), "lng": round(lng - 0.0004, 4)} if rest else None
    return {"id": f"{prefix}-{key}", "title": title, "address": address, "adcode": adcode, "lat": lat, "lng": lng,
            "keywords": list(names), "pickup": [{"title": pickup, **gate}], "dropoff": [drop or {"title": pickup, **gate}]}


def build(material: dict, source: str) -> dict[Path, dict]:
    name, prefix = material["worldId"], material["prefix"]
    world = {
        "_note": NOTE.format(name=source),
        "city": material["city"],
        "places": [place(prefix, row) for row in material["places"]],
        "products": [{"rideType": RIDE_TYPES[row["riderClassify"]], **row} for row in material["products"]],
        "supplier": {"code": "tx_sim", "name": "腾讯出行", "aliasName": "腾讯出行"},
        "roadFactor": 1.35,
        "speedKmh": material["speedKmh"],
        "drivers": [dict(zip(("name", "phone", "brand", "model", "color", "plate", "eta", "eda"), row))
                    for row in material["drivers"]],
        "timeline": [1, 2, 3, 4, 5],
        "cancelFee": {"1": 0, "2": 0, "3": 500},
        "flags": {},
    }
    files = {SCENES / f"{name}.json": world}
    for spec in material["accounts"]:
        iris = {}
        if spec.get("city"):
            iris["city"] = spec["city"]
        if spec.get("addresses"):
            iris["addresses"] = {label: f"{prefix}-{key}" for label, key in spec["addresses"].items()}
        account = f"{name}-{spec['id']}"
        files[ACCOUNTS / f"{account}.json"] = {"accountId": account, "_note": NOTE.format(name=source), "orders": [], "iris": iris}
    return files


def render(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1) + "\n"


def stale_files() -> dict[Path, str]:
    """和素材不一致（或还没生成）的文件 → 应有的内容。"""
    found = {}
    for path in list_materials():
        for target, data in build(load_material(path), path.name).items():
            text = render(data)
            current = target.read_text(encoding="utf-8").replace("\r\n", "\n") if target.exists() else None
            if current != text:
                found[target] = text
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成打车城市")
    parser.add_argument("--check", action="store_true", help="只比较，不写文件")
    args = parser.parse_args(argv)
    stale = stale_files()
    for target, text in stale.items():
        if args.check:
            print(f"和素材不一致：{target.name}")
        else:
            target.write_text(text, encoding="utf-8", newline="\n")
    if not args.check:
        print(f"写入 {len(stale)} 个文件")
    return 1 if args.check and stale else 0


if __name__ == "__main__":
    sys.exit(main())
