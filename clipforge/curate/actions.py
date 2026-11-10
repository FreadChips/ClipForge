"""零样本动作打分：缓存的图像嵌入 × 动作类别的文本嵌入。

类别构成（按需求的 taxonomy_overrides 动态组装）：
- 被 include 的子类：提示词并入主类；
- 被 exclude 的子类：单独成为一个竞争类（例如"削皮"），抢走相似画面；
- 没澄清的边界子类：同样单独成类，保守处理，并在 warnings 里提示；
- 其他类别和负类：作为竞争类参与判别。
文本嵌入按 (模型, 提示词) 缓存在 lake/text_cache，新增类别只算新提示词。
"""

from __future__ import annotations

import numpy as np
import pyarrow as pa

from clipforge.curate.spec import Request
from clipforge.engine.store import Store

TEXT_CACHE_SCHEMA = pa.schema([pa.field("key", pa.string()), pa.field("emb", pa.list_(pa.float32()))])


def build_classes(req: Request, taxonomy: dict) -> tuple[dict[str, list[str]], list[str]]:
    """返回 {类别名: 提示词列表} 和可被选中的类别（需求里的类别）。"""
    classes: dict[str, list[str]] = {}
    requested = [c for c in req.quota if c != "any"]
    for c, cls in taxonomy.get("classes", {}).items():
        subs = cls.get("subtypes", {}) or {}
        prompts = list(cls.get("prompts", []))
        ov = req.taxonomy_overrides.get(c, {})
        include = set(ov.get("include", []) or [])
        boundary = set(cls.get("boundary", []) or [])
        for s, sub in subs.items():
            if c in requested and (s not in include):
                if s in boundary or s in set(ov.get("exclude", []) or []):
                    classes[f"{c}:{s}"] = list(sub.get("prompts", []))
                    continue
            prompts += list(sub.get("prompts", []))
        classes[c] = prompts
    for n, neg in (taxonomy.get("negatives", {}) or {}).items():
        classes[f"neg:{n}"] = list(neg.get("prompts", []))
    return classes, requested


class TextBank:
    """提示词 → 文本向量，按 (模型, 提示词) 缓存在 lake/text_cache。只有缓存里没有的提示词才加载模型去编码。"""

    def __init__(self, store: Store, model: str, pretrained: str) -> None:
        self.store, self.model, self.pretrained = store, model, pretrained
        self._net = None

    def _encode(self, prompts: list[str]) -> np.ndarray:
        import torch

        from clipforge.ops.embed import load_clip

        if self._net is None:
            self._net, _, self._tok = load_clip(self.model, self.pretrained)
        with torch.no_grad():
            e = self._net.encode_text(self._tok(prompts))
            e = e / e.norm(dim=-1, keepdim=True)
        return e.cpu().numpy().astype(np.float32)

    def get(self, prompts: list[str]) -> dict[str, np.ndarray]:
        prefix = f"{self.model}|{self.pretrained}|"
        cache: dict[str, np.ndarray] = {}
        t = self.store.read("text_cache")
        if t is not None:
            for r in t.to_pylist():
                if r["key"].startswith(prefix):
                    cache[r["key"][len(prefix):]] = np.asarray(r["emb"], dtype=np.float32)
        missing = sorted({p for p in prompts if p not in cache})
        if missing:
            embs = self._encode(missing)
            self.store.append("text_cache", [{"key": prefix + p, "emb": e.tolist()}
                                             for p, e in zip(missing, embs)], TEXT_CACHE_SCHEMA)
            cache.update(dict(zip(missing, embs)))
        return {p: cache[p] for p in prompts}


class AttributeScorer:
    """零样本属性（taxonomy.yaml 的 attributes）：每帧判断"更像 positive 还是 negative"。

    得分 = 给定帧里判为 positive 的比例（0–1）。团队规则拿它和阈值比，例如多人画面比例 < 0.8 才保留。
    """

    def __init__(self, store: Store, taxonomy: dict, model_cfg: dict) -> None:
        self.attrs = taxonomy.get("attributes", {}) or {}
        self.temperature = float(model_cfg.get("temperature", 50.0))
        prompts = [p for a in self.attrs.values() for p in a["positive"] + a["negative"]]
        bank = TextBank(store, model_cfg.get("model", "ViT-B-16-SigLIP"), model_cfg.get("pretrained", "webli"))
        vec = bank.get(prompts) if prompts else {}
        self.mats = {n: (np.stack([vec[p] for p in a["positive"]]), np.stack([vec[p] for p in a["negative"]]))
                     for n, a in self.attrs.items()}

    def frame_probs(self, name: str, frame_embs) -> np.ndarray:
        if name not in self.mats:
            raise KeyError(f"taxonomy.yaml 里没有属性 {name!r}，可用：{sorted(self.mats)}")
        e = np.asarray(frame_embs, dtype=np.float32)
        pos, neg = self.mats[name]
        margin = (e @ pos.T).max(axis=1) - (e @ neg.T).max(axis=1)  # 各组取最像的那句，和动作的 max 一致
        return 1.0 / (1.0 + np.exp(-self.temperature * margin))

    def score(self, name: str, frame_embs) -> float:
        p = self.frame_probs(name, frame_embs)
        return float((p > 0.5).mean()) if len(p) else 0.0


class ActionScorer:
    def __init__(self, store: Store, req: Request, taxonomy: dict, model_cfg: dict) -> None:
        self.store = store
        self.model = model_cfg.get("model", "ViT-B-16-SigLIP")
        self.pretrained = model_cfg.get("pretrained", "webli")
        self.bank = TextBank(store, self.model, self.pretrained)
        self.temperature = float(model_cfg.get("temperature", 50.0))
        # 类别得分怎么由多句提示词得到：
        #   mean：先把一个类的提示词向量平均成一个类别向量，再和帧比（画面差别大的子类会被平均"稀释"）
        #   max ：帧和每句提示词分别比，取这个类里最像的那句（打蛋的帧只要像"打蛋"那句就行）
        self.pooling = model_cfg.get("pooling", "mean")
        self.classes, self.requested = build_classes(req, taxonomy)
        self.names = list(self.classes)
        self.text_mat, self.prompt_mat, self.prompt_cls = self._text_matrix()

    def _text_matrix(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        cache = self.bank.get(sorted({p for ps in self.classes.values() for p in ps}))
        mat, prompts, owner = [], [], []
        for ci, n in enumerate(self.names):
            v = np.mean([cache[p] for p in self.classes[n]], axis=0)
            mat.append(v / (np.linalg.norm(v) + 1e-8))      # mean 用：类别平均向量
            for p in self.classes[n]:
                prompts.append(cache[p])                     # max 用：每句提示词单独一行
                owner.append(ci)                             # 这一行属于第几个类别
        return np.stack(mat), np.stack(prompts), np.asarray(owner)

    def class_sims(self, e: np.ndarray) -> np.ndarray:
        """(N 帧, C 类) 的相似度。"""
        if self.pooling == "max":
            sim = e @ self.prompt_mat.T                      # (N, 提示词数)
            return np.stack([sim[:, self.prompt_cls == ci].max(axis=1) for ci in range(len(self.names))], axis=1)
        return e @ self.text_mat.T

    def probs(self, frame_embs: list[list[float]]) -> np.ndarray:
        """(N 帧, C 类) 的概率矩阵。"""
        e = np.asarray(frame_embs, dtype=np.float32)
        logits = self.temperature * self.class_sims(e)
        logits -= logits.max(axis=1, keepdims=True)
        p = np.exp(logits)
        return p / p.sum(axis=1, keepdims=True)
