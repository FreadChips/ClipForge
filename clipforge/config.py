from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIGS = ROOT / "configs"


def load_dotenv(path: str | Path = ROOT / ".env") -> dict[str, str]:
    """读项目根目录的 .env（每行 KEY=VALUE，# 开头是注释，值可以带引号），填进环境变量。

    已经存在的环境变量不覆盖：命令行里临时设置的值优先于文件。返回这次新填进去的变量（不含值以外的信息）。
    文件不存在就什么都不做。
    """
    import os

    p = Path(path)
    if not p.exists():
        return {}
    loaded = {}
    for line in p.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip().removeprefix("export ").strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and value and key not in os.environ:
            os.environ[key] = value
            loaded[key] = value
    return loaded


def load_yaml(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


@dataclass
class PipelineConfig:
    lake: str
    shots: dict[str, Any]
    ops: list[dict[str, Any]]
    thresholds: dict[str, float]
    action_model: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | Path = CONFIGS / "pipeline.yaml") -> PipelineConfig:
        d = load_yaml(path)
        return cls(lake=d.get("lake", "lake"), shots=d.get("shots", {}), ops=d.get("ops", []),
                   thresholds=d.get("thresholds", {}), action_model=d.get("action_model", {}))

    def enabled_ops(self, only: list[str] | None = None) -> list[dict[str, Any]]:
        ops = [o for o in self.ops if o.get("enabled", True)]
        if only:
            by_name = {o["name"]: o for o in self.ops}
            missing = [n for n in only if n not in by_name]
            if missing:
                raise KeyError(f"pipeline.yaml 里没有这些算子：{missing}")
            ops = [by_name[n] for n in only]
        return ops

    def op_params(self, name: str) -> dict[str, Any]:
        for o in self.ops:
            if o["name"] == name:
                return o.get("params", {}) or {}
        return {}


def load_taxonomy(path: str | Path = CONFIGS / "taxonomy.yaml") -> dict:
    return load_yaml(path)


def load_team_rules(path: str | Path = CONFIGS / "team_rules.yaml") -> list[dict]:
    return load_yaml(path).get("rules", []) or []
