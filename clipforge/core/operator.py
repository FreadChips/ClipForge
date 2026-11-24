"""算子接口。

约定：
- 算子只输出测量值（亮度、文字面积、相似度……），不做"要/不要"的判断；阈值在选择阶段使用。
- 结果按 (unit_id, op_key) 存储；op_key = 版本号 + 参数哈希，改逻辑或改参数才会触发重算。
- process() 对单个镜头抛出的异常由 runner 捕获并写入 errors 表，不会拖垮整批。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, ClassVar

import numpy as np
import pyarrow as pa

from clipforge.core.ids import params_hash


@dataclass(frozen=True)
class FrameSpec:
    name: str
    fps: float | None  # None 表示每一帧都要
    short_side: int
    gray: bool = False


# 一次解码同时产出多种规格的帧
FRAME_SPECS: dict[str, FrameSpec] = {
    "det": FrameSpec("det", None, 64),     # 镜头切分：每帧、极小分辨率
    "sem": FrameSpec("sem", 2.0, 256),     # 语义/质量类算子
    "ocr": FrameSpec("ocr", 0.5, 720),     # OCR 需要较高分辨率
}


@dataclass
class ShotView:
    """算子看到的一个镜头：元数据 + 该镜头时间范围内的帧。"""

    video_id: str
    shot_id: str
    start: float
    end: float
    meta: dict[str, Any]                                   # probe 结果 + 来源信息
    times: dict[str, np.ndarray] = field(default_factory=dict)
    frames: dict[str, list[np.ndarray]] = field(default_factory=dict)


class Op:
    name: ClassVar[str]
    version: ClassVar[str]
    frames: ClassVar[tuple[str, ...]] = ("sem",)
    outputs: ClassVar[dict[str, pa.DataType]] = {}
    requires: ClassVar[str | None] = None  # 可选依赖的模块名，缺失时给出清楚的提示

    def __init__(self, **params: Any) -> None:
        self.params = params

    @property
    def key(self) -> str:
        ph = params_hash(self.params)
        return f"{self.version}+{ph}" if ph else self.version

    def missing(self) -> str | None:
        """缺模型文件等运行条件时返回提示，启动前统一检查；默认没有额外条件。"""
        return None

    def setup(self) -> None:
        """加载模型等重资源；每个进程只执行一次。"""

    def process(self, shot: ShotView) -> dict[str, Any]:
        raise NotImplementedError

    @classmethod
    def schema(cls) -> pa.Schema:
        base = [
            pa.field("unit_id", pa.string()),
            pa.field("op_key", pa.string()),
            pa.field("computed_at", pa.float64()),
        ]
        return pa.schema(base + [pa.field(k, t) for k, t in cls.outputs.items()])


REGISTRY: dict[str, type[Op]] = {}


def register(cls: type[Op]) -> type[Op]:
    REGISTRY[cls.name] = cls
    return cls


def build_op(name: str, params: dict | None = None) -> Op:
    import clipforge.ops  # noqa: F401  确保所有算子已注册

    if name not in REGISTRY:
        raise KeyError(f"未知算子 {name!r}，可用：{sorted(REGISTRY)}")
    return REGISTRY[name](**(params or {}))
