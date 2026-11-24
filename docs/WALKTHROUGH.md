# 代码导读：第 1 周骨架是怎么一步步搭起来的

这份文档按**写代码的顺序**讲解已有代码。每一步都说明：
1. 要解决什么问题；
2. 写哪个文件，先写哪一段；
3. 为什么这样写；
4. 怎么动手验证（附实际输出，你跑出来应该差不多）。

验证代码都在项目根目录运行。Python 片段可以存成文件运行，也可以直接粘进 `./.conda/python.exe` 的交互界面。

---

## 第 0 步：怎么规划

**先倒推，再正着写。**

倒推是从"最后要交付什么"往回问：

```
交付一个数据包（切片 + manifest + 排除清单）
  ← 需要知道选哪些片段、每段截哪里 ........ 选片（curate/select.py）
  ← 选片要依据每个镜头的特征 .............. 特征存储（engine/store.py）
  ← 特征由一个个算子算出来 ................ 算子（ops/*.py）
  ← 算子要看画面帧 ........................ 解码（media/decode.py）
  ← 先得能读视频 .......................... 探测（media/probe.py）
```

正着写则是**自底向上**：先能读视频，再能算特征，再能存，再能选，最后打包。这样**每写完一层都能单独运行、单独验证**，不用等全部写完才知道哪里错了。

模块依赖关系（箭头表示"被谁使用"）：

```
configs/*.yaml（输入输出的约定）
     │
media/  读、解码、写视频  ──┐
core/   主键、算子接口  ────┤
     │                     │
ops/    各个算子（算）      engine/store.py（存）
     │                     │
     └──── engine/ingest.py、runner_local.py（调度：只算缺的部分）
                 │
           curate/select.py（选） → acceptance / pack / diff（交付）
                 │
           cli.py（命令行入口）     tests/（端到端验证）
```

### 准备两个测试视频

后面的验证都用它们。`tests/synth.py` 会生成"随机纹理在水平滚动"的合成视频：有内容、有运动，不同的随机种子之间互不相似。

```python
import sys; sys.path.insert(0, "tests")
from pathlib import Path
from synth import make_video
from clipforge import traps

Path("learn").mkdir(exist_ok=True)
make_video(Path("learn/a.mp4"), [(1, 6.0), (2, 4.0)])            # 两个镜头：6 秒 + 4 秒，中间是硬切
make_video(Path("learn/wm.mp4"), [(3, 8.0)], fn=traps.watermark())  # 右上角带水印
```

`learn/` 已经加进 `.gitignore`，随便折腾。

---

## 第 1 步：先定"约定"——配置文件

**问题**：代码还没写，先要说清楚输入长什么样、可以调的参数有哪些。

**文件和顺序**：
1. [configs/requests/req_001.yaml](../configs/requests/req_001.yaml)：一条需求写成结构化的样子（数量、时长、排除项、澄清记录）。它是整个系统的输入。
2. [configs/taxonomy.yaml](../configs/taxonomy.yaml)：动作的定义和**边界**（比如"削皮算不算切菜"）。Agent 判断要不要先澄清，就看这里。
3. [configs/pipeline.yaml](../configs/pipeline.yaml)：启用哪些算子、各种阈值。

**最重要的设计决定**（写在 pipeline.yaml 第一行）：

> 算子只输出"测量值"，阈值在选片阶段才使用。

比如字幕算子只记录"底部文字有多高"，不判断"这算不算字幕"。好处是：第二轮返工要调字幕阈值时，**不用重跑 OCR**，只需要重新选片。后面所有代码都遵守这一条。

---

## 第 2 步：能读视频的元数据

**文件**：[clipforge/media/probe.py](../clipforge/media/probe.py)，只有一个函数 `probe()`。

**做什么**：打开视频，只读文件头，不解码画面，拿到时长、帧率、分辨率、编码格式。

**为什么用 PyAV**：它自带 FFmpeg，pip 装完就能用，不需要你在 Windows 上另装 ffmpeg 并配置环境变量。

**验证**：

```python
from clipforge.media.probe import probe
print(probe("learn/a.mp4"))
# {'duration': 10.0, 'fps': 25.0, 'width': 1280, 'height': 720, 'short_side': 720, 'codec': 'h264', ...}
```

---

## 第 3 步：解码一次，产出多种规格的帧

这是 pipeline 性能的关键，分两小步写。

**3a. 先定义"帧规格"**：[clipforge/core/operator.py:21](../clipforge/core/operator.py:21) 的 `FrameSpec`，以及下面的 `FRAME_SPECS`：

| 规格 | 帧率 | 短边 | 给谁用 |
|---|---|---|---|
| det | 每一帧 | 64 | 镜头切分（要逐帧比较，但分辨率可以很小） |
| sem | 2 fps | 256 | 质检、水印、去重、嵌入 |
| ocr | 0.5 fps | 720 | 字幕检测（字小，需要高分辨率） |

**3b. 再写解码循环**：[clipforge/media/decode.py:49](../clipforge/media/decode.py:49) 的 `decode()`。核心在 [decode.py:65-75](../clipforge/media/decode.py:65)：

```python
for frame in c.decode(st):                 # 视频只从头到尾解码一遍
    t = frame.time - t0
    for s in specs:                         # 每一帧问一遍：哪些规格需要这一帧？
        if s.fps is not None and t < next_t[s.name]:
            continue                        # 还没到这个规格的下一个采样时刻
        frames[s.name].append(frame.reformat(width=w, height=h, ...).to_ndarray())
        next_t[s.name] += 1 / s.fps         # 预约下一个采样时刻
```

**为什么这样写**：解码是视频处理里最贵的环节之一。如果每个算子各自打开视频解码一遍，6 个算子就要解码 6 遍。这里只解码一遍，每一帧按需缩放成不同规格分发出去。

`FrameBundle.slice(start, end)`（[decode.py:30](../clipforge/media/decode.py:30)）用来把整段视频的帧切出某个镜头的部分。

**验证**：

```python
from clipforge.media.decode import decode
from clipforge.core.operator import FRAME_SPECS
b = decode("learn/a.mp4", [FRAME_SPECS["det"], FRAME_SPECS["sem"]], 1280, 720)
for k in b.times:
    print(k, len(b.times[k]), b.frames[k][0].shape, b.times[k][:4])
# det 250 (64, 114, 3) [0.   0.04 0.08 0.12]    ← 10 秒 × 25fps，每帧都要
# sem 20 (256, 456, 3) [0.   0.52 1.   1.52]    ← 约每 0.5 秒一帧
```

---

## 第 4 步：能写视频（切片交付用）

**文件**：[clipforge/media/writer.py](../clipforge/media/writer.py)。

**顺序**：
1. 先写 `VideoWriter`（[writer.py:17](../clipforge/media/writer.py:17)）：把一帧帧 numpy 数组编码成 H.264；
2. 再写通用的 `transform_video()`（[writer.py:61](../clipforge/media/writer.py:61)）：读入 → 逐帧处理 → 写出；
3. 最后，`cut()` 就是不做任何处理的 `transform_video`。陷阱素材（加字幕、加水印）也复用它，只是传入不同的处理函数。

**为什么切片要重新编码，而不用更快的"流复制"**：流复制只能在关键帧处下刀，你要 1.0–5.0 秒，可能得到 0.6–5.2 秒，交付时长就不准了。

**验证**：

```python
from clipforge.media.writer import cut
from clipforge.media.probe import probe
cut("learn/a.mp4", "learn/a_cut.mp4", 1.0, 5.0)
print(probe("learn/a_cut.mp4")["duration"])   # 4.0
```

---

## 第 5 步：主键由内容派生

**文件**：[clipforge/core/ids.py](../clipforge/core/ids.py)。

- `file_hash()`：视频 id = 文件内容的哈希。同一个文件改名、换目录，id 都不变；
- `shot_id()` / `window_id()`：镜头 id = 哈希（视频 id + 起止时间）。

**为什么**：这是"重跑幂等"的基础。同样的输入永远得到同样的 id，所以 runner 只要查"这个 id 有没有结果"，就知道要不要算。

```python
from clipforge.core.ids import file_hash, shot_id
print(file_hash("learn/a.mp4"), shot_id("abc", 0.0, 6.0), shot_id("abc", 0.0, 6.0))
# 5224ef87a7721706 s_d19182c33a18 s_d19182c33a18   ← 同样的输入，同样的 id
```

---

## 第 6 步：算子接口

**文件**：[clipforge/core/operator.py](../clipforge/core/operator.py)。

先想清楚"一个算子要回答哪些问题"，再写基类 `Op`（[operator.py:49](../clipforge/core/operator.py:49)）：

| 字段 / 方法 | 回答的问题 |
|---|---|
| `name`、`version` | 我是谁、第几版；改了逻辑就升版本 |
| `frames` | 我需要哪种规格的帧（runner 据此决定解码什么） |
| `outputs` | 我输出哪些字段、什么类型（存储据此建表） |
| `setup()` | 加载模型；每个进程只执行一次 |
| `process(shot)` | 输入一个镜头，输出一个字典 |
| `key` | 版本号 + 参数哈希，用来判断结果是否过期 |

`ShotView`（[operator.py:37](../clipforge/core/operator.py:37)）是算子看到的镜头：元数据加这个镜头时间范围内的帧。

`@register` 把算子登记到 `REGISTRY`。以后新增算子只需要写一个类、加一行装饰器，runner 和存储都不用改。

---

## 第 7 步：第一个算子——质检

**文件**：[clipforge/ops/quality.py](../clipforge/ops/quality.py)。最简单的算子，先拿它把接口跑通。

对每个采样点（2fps）记录：亮度、是否黑屏（[quality.py:39](../clipforge/ops/quality.py:39)）、清晰度（拉普拉斯方差）、是否冻帧。

**关键点**：输出的是**逐点序列**，而不是一个总分。选片时要在镜头内部找"不含黑屏的连续区间"，需求的时长变了，也只需要在这些序列上重新搜索。

```python
from clipforge.core.operator import ShotView
from clipforge.ops.quality import Quality
part = b.slice(0.0, 6.0)                                     # 第 3 步解码得到的 b，取第一个镜头
view = ShotView("v", "s", 0.0, 6.0, {}, part.times, part.frames)
q = Quality()
out = q.process(view)
print(q.key, len(out["t"]), out["black_ratio"], round(out["sharp_median"], 1))
# v1 12 0.0 52.9    ← 12 个采样点，没有黑屏
```

---

## 第 8 步：存储

**文件**：[clipforge/engine/store.py](../clipforge/engine/store.py)。

**设计**：每个"算子 + 版本"一张 Lance 表（`feat_quality__v1.lance`、`feat_ocr__v2.lance`……），主键是 `(unit_id, op_key)`。表名由 `Store.feat_table()` 统一生成，读写都走 `features()` / `append_features()`。

> 最初是"每个算子一张表"，所有版本追加进同一张表。第 17 步给 overlay 升 v2 时多了一列，Lance 拒绝把结构不同的数据追加进去。输出的列由算子版本决定，所以按版本分表：同一版本改参数不改结构，仍共用一张表；旧版本的表原样保留。测试 `test_version_bump_with_new_columns` 专门防这个问题。

**顺序**：
1. 通用的 `read` / `append`（[store.py:61-71](../clipforge/engine/store.py:61)）；
2. 业务方法 `features()`（取某个算子的全部结果）、`done_units()`（哪些单元已经算过），这两个是增量计算的基础；
3. `error_counts()`：失败过几次，超过次数就不再重试。

**为什么每个算子一张表**：新增算子就是新增一张表，旧数据一个字节都不用动；查询时再用 DuckDB 按 unit_id 拼起来。所有写入都由主进程完成，worker 只计算，避免多进程同时写同一张表产生冲突。

```python
from clipforge.engine.store import Store
st = Store("learn/lake")
st.append_features("quality", q.key, [{"unit_id": "s", "op_key": q.key, "computed_at": 0.0, **out}], Quality.schema())
print(st.done_units("quality", q.key), st.version(st.feat_table("quality", q.key)))
# {'s'} 1    ← 已算过的单元；Lance 表的版本号（每次写入 +1）
```

---

## 第 9 步：入库

**文件**：[clipforge/engine/ingest.py](../clipforge/engine/ingest.py)。

扫描目录 → 算内容哈希 → 已经入库的跳过（[ingest.py:43](../clipforge/engine/ingest.py:43)）→ probe → 写 `videos` 表和 `feat_probe` 表。坏文件写进 `errors` 表，不会中断整批。同名 `.json` 作为来源信息（下载脚本会生成）。

---

## 第 10 步：镜头切分

> 本步讲的是自写的 v1 / v2，现已换成 PySceneDetect（v3），见第 31 步。文中说 3209012 在 19.5 秒有剪辑点是错的，那是误切。

**文件**：[clipforge/ops/shots.py](../clipforge/ops/shots.py)。

**算法**（思路同 PySceneDetect 的 AdaptiveDetector）：
1. 相邻两帧转成 HSV，算平均差异 → 每帧一个"帧差分"；
2. 某一帧的帧差分，比它前后 0.5 秒内的平均值大 3 倍以上，并且绝对值超过 12 → 判为切点；
3. 两个切点之间至少隔 0.6 秒，切点离视频结尾也至少 0.6 秒（v2 补上的，见下面）。

为什么要"相对 + 绝对"两个条件同时满足：只看绝对值，翻炒这种一直在动的画面帧差常年在 12 以上，会被切碎；只看相对值，几乎静止的画面里一点抖动也可能是邻域的 3 倍。相对条件让门槛跟着画面走，这就是"自适应"。

**在真实素材上发现的 bug（v1 → v2）**：3 个视频的最后一帧突然跳变，v1 只检查"离上一个切点够远"，没检查"离结尾够远"，于是切出了长度为 0 的尾巴镜头，后面会以 `TOO_SHORT` 混进排除统计。v2 加了一个条件，并把版本号改成 v2。改完不用手动清理：key 变了（`v1+2b88bc` → `v2+2b88bc`），runner 自动把 26 个视频重切一遍，37 → 34 个镜头；再运行一次则全部跳过。旧版本的 37 行还留在 shots 表里，但只有当前 key 会被读取。

**核对方法**：画出帧差曲线并标出切点，再截取每个切点前后各一帧对照。那个 3 分钟的视频整段只有 1 个镜头，曲线全程没有尖峰，逐 5 秒截图证实是镜头缓慢拉远的一镜到底，判断正确。

**为什么不直接用 PySceneDetect**：它会自己再解码一遍视频。自己实现就能直接用第 3 步的 det 帧，保持"每个视频只解码一次"。

```python
from clipforge.ops.shots import ShotDetector
rows = ShotDetector().detect(b.times["det"], b.frames["det"], 10.0, 25.0, "v")
print([(r["idx"], r["start"], r["end"]) for r in rows])
# [(0, 0.0, 6.0), (1, 6.0, 10.0)]    ← 准确找到第 6 秒的硬切
```

---

## 第 11 步：其余算子（照着第 7 步的模板写）

| 文件 | 核心思路 | 关键代码 |
|---|---|---|
| [ops/overlay.py](../clipforge/ops/overlay.py) | 水印的边缘位置固定，画面内容在动。统计每个像素在多少比例的帧里是边缘，四个角的密度减去中央的密度（防止固定机位误报） | [overlay.py:54](../clipforge/ops/overlay.py:54) |
| [ops/ocr.py](../clipforge/ops/ocr.py) | RapidOCR 只做文字检测，记录底部文字的面积和字高；判不判字幕交给选片阶段 | `process()` |
| [ops/phash.py](../clipforge/ops/phash.py) | 取镜头 25%/50%/75% 三帧的感知哈希；两段视频哈希的汉明距离小就是近重复 | `phash()` |
| [ops/slowmo.py](../clipforge/ops/slowmo.py) | v0 只看标题关键词，不需要解码（`frames = ()`）；v1 再加周期频率法 | 正则 |
| [ops/embed.py](../clipforge/ops/embed.py) | 每个采样点一个 SigLIP 向量，缓存下来；动作打分在选片时才做 | `setup()` 加载模型 |

**为什么嵌入要缓存**：第二轮新增"倒入液体"类别时，只需要算几句提示词的文本向量，再和缓存的图像向量做矩阵乘法，不用重新解码视频。

---

## 第 12 步：Runner——只算缺的部分

**文件**：[clipforge/engine/runner_local.py](../clipforge/engine/runner_local.py)。分三个函数，按这个顺序写：

**12a. `plan()`：算一下缺什么**（[runner_local.py:123](../clipforge/engine/runner_local.py:123)）
- 镜头还没切 → 整个视频都要处理（[:151](../clipforge/engine/runner_local.py:151)）；
- 镜头切过了 → 每个算子查一遍：哪些镜头还没有当前版本的结果（[:158](../clipforge/engine/runner_local.py:158)）；
- 什么都不缺 → 跳过，**连解码都不做**（[:162](../clipforge/engine/runner_local.py:162)）。

**12b. `process_video()`：处理一个视频**（[:64](../clipforge/engine/runner_local.py:64)）
- 汇总这次要跑的算子需要哪些帧规格（[:74](../clipforge/engine/runner_local.py:74)）→ 解码一次；
- 需要时先切镜头；
- 每个算子在每个缺结果的镜头上跑一次（[:107](../clipforge/engine/runner_local.py:107) 切出镜头的帧）；单个镜头报错只记一条错误，不影响其他镜头。

**12c. `run()`：调度和写入**（[:169](../clipforge/engine/runner_local.py:169)）
- 单进程顺序执行，或用进程池并行；
- 每处理完 8 个视频写一次库（`flush()`，[:187](../clipforge/engine/runner_local.py:187)）。这就是断点续跑的粒度：中途崩溃，最多损失 8 个视频的计算。

**验证**（命令行）：

```bash
./.conda/python.exe -m clipforge --lake learn/lake2 ingest learn
```

```bash
./.conda/python.exe -m clipforge --lake learn/lake2 run
```

```bash
./.conda/python.exe -m clipforge --lake learn/lake2 run
```

第一次 `run` 会解码所有视频；第二次应该显示"跳过 N，解码 0"，什么都不重算。

---

## 第 13 步：选片

先写 [curate/spec.py](../clipforge/curate/spec.py)（把需求 YAML 读成 `Request`，校验格式，找出需要澄清的边界），再写 [curate/select.py](../clipforge/curate/select.py)。

`select()` 是一个**漏斗**，每一层淘汰一部分，被淘汰的记下原因码和证据：

| 阶段 | 代码位置 | 原因码 |
|---|---|---|
| A 镜头级质检 | [select.py:157](../clipforge/curate/select.py:157) | NOT_COMPUTED、LOW_RES、SLOW_MOTION、HAS_WATERMARK、HAS_SUBTITLE |
| B 窗口搜索 | [select.py:184](../clipforge/curate/select.py:184) | BLACK_FRAMES、TOO_SHORT |
| C 动作匹配 | 同上 | ACTION_MISMATCH |
| D 去重 | [select.py:240](../clipforge/curate/select.py:240) | DUPLICATE_OF |
| E 团队规则 | [select.py:273](../clipforge/curate/select.py:273) | TEAM_RULE |
| F 名额与多样性 | [select.py:286](../clipforge/curate/select.py:286) | SOURCE_CAP、QUOTA_FILLED（合格的候补） |

**最值得理解的函数**是 `best_window()`（[select.py:112](../clipforge/curate/select.py:112)）：在一个镜头里，找"不含坏帧、长度满足需求、平均分最高"的一段。用一个小例子来看：

```python
import numpy as np
from clipforge.curate.select import best_window
t = np.arange(0, 10, 0.5)                  # 10 秒的镜头，每 0.5 秒一个采样点
ok = np.ones_like(t, bool); ok[8:10] = False   # 4.0–5.0 秒是黑屏
score = np.linspace(0, 1, len(t))          # 越往后分越高
print(best_window(t, ok, score, 0.0, 10.0, 4, 12, 0.5))
# (5.0, 10.0, 0.763...)
```

黑屏把镜头分成 0–4 秒和 5–10 秒两段，都满足"至少 4 秒"。后一段更长、分数更高，所以选 5.0–10.0。

动作打分 [curate/actions.py](../clipforge/curate/actions.py)：把需求里的澄清结果（include / exclude）组装成若干类别，每类取提示词文本向量的平均，再和缓存的图像向量算相似度。被 exclude 的子类（比如"削皮"）**单独成为一个竞争类**，专门抢走相似的画面。

---

## 第 14 步：交付

按这个顺序写：
1. [curate/acceptance.py](../clipforge/curate/acceptance.py)：对**切好的成品文件**重新探测，检查时长、短边、可解码、成品之间无重复、数量够不够、是否已复核，得出状态 FAILED / PARTIAL / DRAFT / FINAL；
2. [curate/pack.py](../clipforge/curate/pack.py)：`build_pack()` 依次切片 → 验收 → 写 manifest、排除清单、拼图、recipe、Data Card；
3. [curate/diff.py](../clipforge/curate/diff.py)：和上一版的 manifest 对比，按镜头 id 分成新增 / 移除 / 窗口调整，移除的原因从这次的排除清单里查。

**验证**：

```bash
./.conda/python.exe -m clipforge --lake learn/lake2 pack configs/requests/demo_any.yaml --out learn/pack_v1
```

打开 `learn/pack_v1/excluded.csv`，应该能看到 wm.mp4 因为 `HAS_WATERMARK` 被排除。

---

## 第 15 步：入口和测试

- [clipforge/cli.py](../clipforge/cli.py)：把上面的功能包装成 `ingest / run / status / validate / pack` 五个命令；
- [tests/test_e2e.py](../tests/test_e2e.py)：用合成视频把整条链路跑一遍，每种陷阱都检查原因码对不对，并检查"重跑不重算""升版本只重算一列""改时长出现窗口调整"。

```bash
./.conda/python.exe -m pytest -q
```

---

## 之后的代码怎么写

完成完整演示还差这些，之后**一步一个小块**来写，每一步都先说明目标和要改的文件，写完立刻运行验证：

| 顺序 | 内容 | 主要文件 |
|---|---|---|
| 1 | 手动下载约 24 个真实素材，导入并制造陷阱 | `data/demo/SHOPPING_LIST.md`、`scripts/import_local.py`（已写好，见下一节） |
| 2 | 装模型，实测动作打分，调提示词 | `ops/embed.py`、`curate/actions.py`、`taxonomy.yaml` |
| 3 | 第一轮：用真实素材出 pack_v1 | `req_001.yaml` |
| 4 | 第二轮：req_002 + 改阈值前的影响预览 | 新增 `curate/preview.py` |
| 5 | 第三轮：数手算子 + 团队规则 | 新增 `ops/hands.py` |
| 6 | VLM 描述与复核 | 新增 `ops/describe.py`、`review/` |
| 7 | MCP 工具和 Agent 循环 | 新增 `agent/` |
| 8 | 录制演示 | — |

---

## 第 16 步：不用 API 的素材接入（scripts/import_local.py）

**问题**：Pexels 暂停发放 API key，自动下载脚本用不了。改成"手动下载 + 清单登记"：网站下载不需要 API，我们只需要把来源信息补上。

**规划**：入库只认"视频文件 + 同名 .json"。所以要解决的问题只有一个：怎么方便地为每个手动下载的视频写出 .json。拆成三小步，每步写完都运行过：

**16a. 生成清单模板**（`write_template()`）
扫描目录，写一个 `sources.csv`：文件名已填好，标题从文件名猜（去掉编号、分辨率、帧率）。用 `utf-8-sig` 编码，Excel 打开中文不乱码。已存在时拒绝覆盖，防止冲掉你填好的内容。

清单只有三列，因为下游真正用到的来源字段很少：`title` 给慢动作算子 v0 匹配关键词、在打包结果里显示；`source_url` 和 `license` 只是原样写进 manifest。Pexels 的默认文件名以视频 ID 开头，这两项能从文件名推出来（`infer_source()`），就不让人填。其他站的素材可以手动加 `source_url` / `license` 列，填了的优先。

```bash
./.conda/python.exe scripts/import_local.py data/demo/raw --template
```

```
file,title,note
3195394-uhd_3840_2160_25fps.mp4,,                      ← 网站默认文件名猜不出标题，需要你填
slow-motion-pouring-milk-855282.mp4,slow motion pouring milk,
```

**16b. 根据清单写 .json**（`write_sidecars()`）
**先检查，再写**：清单里有、目录里没有的直接报错；目录里有、清单里没有的，以及没填标题、认不出来源又没填许可证的，给出提示。检查完再统一写文件。标题很重要：慢动作算子 v0 靠标题里的 "slow motion" 判断。

**16c. 可选：缩小 4K**（`downscale()`）
网站经常默认给 4K，CPU 解码 4K 比 1080p 慢好几倍。加 `--max-short-side 1080` 会先缩小，原文件移到 `originals_hires/`。**必须在入库之前做**，因为入库用的是内容哈希，缩放后文件内容就变了。

**保护**：已经是陷阱素材的 .json（里面有 `"trap"` 真值）不会被覆盖。正确的顺序是 `import_local.py → make_traps.py → clipforge ingest`。

---

## 第 17 步：用真实素材 + 陷阱校准质检规则

**问题**：真实素材第一次跑完，陷阱对账发现水印、字幕在合成视频上调好的规则大量误判：判为有水印的 8 个镜头只有 2 个是真的，另有 8 个干净镜头被判成有字幕。

**定位**（画出算子实际看到的东西）：
- 水印 v1 = "最强角的静态边缘 − 中央"。真实拍摄时主体（人、手）在中央一直动，静止的背景、道具在四周，于是瓷砖墙、灶台旋钮、砧板条纹都被当成水印。合成视频背景是纯色，测不出这个问题。
- 字幕 v1 = "底部有字 + 字够大"。RapidOCR 只检测不识别，会把杯柄、排骨、灶台框成"文字"；这些框接近方形（宽高比 0.8–2.2），而字幕是长条（13–19）。左下角水印也在底部，被同时判成字幕。
- 小字号陷阱的框高随字幕内容在 19–24 之间跳，阈值 24 正好落在里面，漏检全凭运气。

**修复**：
1. OCR v2 原样保存每个文字框（[ocr.py](../clipforge/ops/ocr.py)）。v1 在算子里就做了判断并丢掉了宽高比和水平位置，新规则用不了，只能重跑一次；以后改规则不用再重跑。
2. 字幕 = 底部 + 宽高比 ≥ 3 + 水平中心 0.3–0.7 + 字高 ≥ 30（[select.py](../clipforge/curate/select.py) 的 `subtitle_evidence`）。30 让小字幕（≤24）和大字幕（≥36）两边各留余量。
3. 水印 = 像素证据（overlay v2：最强角 − 第二强角 ≥ 0.03）**且** 文字证据（同一个角 ≥ 80% 的采样里有横向文字框，`corner_text_frac`）。两路证据的误报来源不同（静止背景 vs 纹理），同时误报的概率低。代价：没有文字的纯图形 logo 会漏，交给 VLM 复核兜底。
4. 陷阱对账脚本加"误杀数"（[check_traps.py](../scripts/check_traps.py)）：只看召回，把所有镜头判成有水印也能满分。
5. 途中发现存储层的问题：升版本加列和旧表结构冲突 → 改成按"算子 + 版本"分表（见第 8 步）。

**结果**：

| | 修复前 | 修复后 |
|---|---|---|
| 陷阱召回 | 8/9（小字幕被误判成水印） | 9/9 |
| 干净镜头被误杀 | 10 | 1（同一视频里几乎一样的两个镜头被去重，算不算重复留给第 ④ 步决定） |
| 重跑 | — | 只重算 ocr、overlay，另外 3 个算子跳过 |

所有阈值写在 `configs/pipeline.yaml`，注释里标了实测的分布依据。

**要点**：质检规则必须在真实分布上校准；用自己造的陷阱当真值，同时看召回和误杀；"算子只测量、判定在选择阶段"这条原则这次被违反过一次（OCR v1），代价就是重跑。

---

## 第 18 步：第 ④ 步在真实素材上的预演与两处小修

用 `demo_any`（4 段任意动作）预演：34 个镜头 → A 质检 30 → B 时长/黑屏 28 → D 去重 24 → F 名额 4。A–D 淘汰的全是陷阱，没有误杀。

**两处小修**（都只改选择阶段，0.4 秒出新结果，不重算任何算子）：
1. 去重阈值 10 → 12。实测距离：近重复陷阱 6 和 10（10 正好压线，没余量）；同一个连续镜头被插入的黑屏切开的两段 12；同一视频不同机位 14；不同视频 ≥ 18。定下的规则是"同一连续镜头算重复，不同机位不算"。
2. 镜头比最短时长还短、并且整段是黑屏时，原因码从 `TOO_SHORT` 改为 `BLACK_FRAMES`。排除清单是给算法同学看的，"这段是黑屏"比"这段太短"有用。

**还没解决的**：没有动作模型时，名额阶段的分数只是"镜头内清晰度是否均匀"，是占位，所以选出了倒面粉（干扰项）和多人画面。真实需求 `req_001`（切菜 10 + 搅拌 10）要靠动作模型打分才排得对，这是下一步。

---

## 第 19 步：装上动作模型（SigLIP），第一次实测

**安装踩的三个坑**（都已处理）：
1. Hugging Face 新的 Xet 下载通道连不上（报 `CAS Client Error`），设 `HF_HUB_DISABLE_XET=1` 改走普通 HTTP。权重缓存到本地后就不再需要。
2. open_clip 默认下载 `.bin`（pickle 格式，加载时能执行任意代码）。改成用 `huggingface_hub` 下载 `open_clip_model.safetensors`（[embed.py](../clipforge/ops/embed.py) 的 `weights_path`）。另外 SigLIP 的分词器依赖 `transformers`，已加进 `[models]`。
3. 传本地权重路径时，open_clip 认不出预训练配置，退回原版 CLIP 的预处理：均值方差不对，还会居中裁成正方形（16:9 画面左右各丢 22%）。改成显式传入这套权重自己的预处理参数。修正后 6 帧试跑的置信度明显提高（搅拌 0.75 → 0.94）。

**运行**：开启 `embed` 后 `clipforge run`，只计算了 embed（34 个镜头 92 秒），其他算子全部跳过。

**按 req_001 的类别实测**（每个镜头取所有帧概率的平均，和看画面标的真值比）：22/31。切菜 9/9、削皮 1/1、倒粉末 1/1 都对；**搅拌只有 2/8**。

**记下的设计问题**：`threads` 写在算子参数里，参数会进缓存 key，改线程数就会让已算的向量全部失效，但线程数并不影响结果。以后应把"运行时参数"和"影响结果的参数"分开。

---

## 第 20 步：调动作打分——类别内取最大 + 提示词在物体上对齐

**先把评测做成可重复的**：真值单独放在 [data/demo/action_truth.yaml](../data/demo/action_truth.yaml)（看画面标的，按 req_001 的澄清），评测脚本 [scripts/check_actions.py](../scripts/check_actions.py) 支持 `--pooling` 临时切换打分方式。只用缓存的图像向量，几秒一次。

**改法 1：类别内取最大相似度**（[actions.py](../clipforge/curate/actions.py) 的 `class_sims`，配置 `action_model.pooling`）
- `mean`：一个类的提示词向量先平均成类别向量。搅拌合并了搅汤、调饮料、打蛋、翻炒 6 句，画面差别大，平均出来是个"四不像"。
- `max`：帧和每句提示词分别比，取这个类里最像的那句。
- 结果：22/31 → 25/31（搅拌 2/8 → 4/8），不重算任何东西。

**改法 2：竞争类别的提示词在物体上对齐**（[taxonomy.yaml](../configs/taxonomy.yaml) v2）
- 剩下的搅拌错误全被判成倒液体：倒液体的提示词里有"杯子里的咖啡""平底锅"，模型主要认物体。搅咖啡的画面里也有一杯咖啡。
- 搅拌的提示词也提杯子和平底锅，让区别落在动词上。
- 结果：25/31 → 29/31（搅拌 8/8），只新编码了 2 句提示词。

| | mean | max | max + 提示词 v2 |
|---|---|---|---|
| 切菜 | 9/9 | 9/9 | 9/9 |
| 搅拌 | 2/8 | 4/8 | 8/8 |
| 倒液体 | 5/7 | 6/7 | 6/7 |
| 放置 | 4/5 | 4/5 | 4/5 |
| 削皮 / 倒粉末 | 2/2 | 2/2 | 2/2 |
| **合计** | **22/31** | **25/31** | **29/31** |

**要诚实看待的地方**：提示词是看着这 31 个镜头的错误改的，29/31 是乐观估计（相当于自己出题自己考）。真实准确率需要一批没参与调整的视频（留出集）来测。另外单帧模型看不出"运动"，搅拌这类靠运动定义的动作本质上是它的弱项；后面的 VLM 复核和人工复核兜底。

---

## 第 21 步：第一轮正式数据包（req_001）

```bash
./.conda/python.exe -m clipforge validate configs/requests/req_001.yaml
./.conda/python.exe -m clipforge pack configs/requests/req_001.yaml --dry-run
./.conda/python.exe -m clipforge pack configs/requests/req_001.yaml --out packs/req_001_v1
```

**结果**：34 个镜头 → 11 段（切菜 5 + 搅拌 6），需求 20 段，状态 `PARTIAL`。入选的 11 段动作全对；被 `ACTION_MISMATCH` 淘汰的 14 个也确实都不是切菜/搅拌（削皮、倒液体、倒面粉、摆盘、多人）。验收 6 项：可解码、时长、短边、成品间无重复都通过；数量不够、未复核两项如实标为未通过。

**验收为什么要对最终文件再查一遍**（[acceptance.py](../clipforge/curate/acceptance.py)）：选择阶段给的是时间戳，真正交付的是重新编码后的文件。编码可能改变时长（帧对齐）、分辨率（缩放），两段不同来源的成品也可能撞脸。所以对切好的文件重新探测、重新算指纹，不信上游。

**状态优先级**：`FAILED`（硬约束不满足，不能交付）> `PARTIAL`（数量不够）> `DRAFT`（待复核）> `FINAL`。

**从数据包里看到的、可以作为第二轮反馈的问题**：
- 第 1 段底部有一行小字幕（manifest 的证据里 `small_text_frac=1.0`，默认阈值故意没拦）；
- 第 10、11 段是同一个炒锅视频的两个机位，缩略图几乎一样（去重距离 14，阈值 12 没合并；同一原视频允许 2 段）；
- 第 5 段是竖屏视频，其他都是横屏，需求没说要不要统一方向。

---

## 第 22 步：第二轮——反馈 → 改需求 → 预演影响 → 出 v2 → 自动差异

**反馈**（来自看了 v1 拼图的算法同学）：第 1 段有小字幕；第 10、11 段是同一个锅；时长改 6–10 秒；加 6 段倒液体。另外第 5 段是竖屏，需求里没说方向。

**先逐条试影响再设计**（每次不到 1 秒，不重算）。最有价值的发现：加倒液体时系统自动提出"酱汁/蜂蜜/面糊算不算"三个澄清问题；**不澄清就出包**，这三个子类各自成为竞争类别、分走概率，原本刚过阈值的翻炒被挤掉，只出 12 段；澄清后 17 段。没问清的需求会让结果不稳定——这正是 Agent 必须先澄清的理由。

**新增的三个小功能**：
1. 方向约束：需求里 `constraints.orientation: landscape | portrait | any`，不符的记 `WRONG_ORIENTATION`（[spec.py](../clipforge/curate/spec.py)、[select.py](../clipforge/curate/select.py)）。
2. 预演对比上一版：需求带 `parent_pack` 时，`pack --dry-run` 直接打印差异（[diff.py](../clipforge/curate/diff.py) 的 `preview_rows`）。改需求之前先看影响。
3. 差异报告先说"需求改了什么"：对比上一版 `recipe.yaml` 和新需求，逐项列出数量、约束、类别边界、**实际生效的阈值**、新增澄清（`request_changes`）。另外起止点差不到 0.05 秒的不算窗口调整，去掉浮点噪声。

**结果**（[req_002.yaml](../configs/requests/req_002.yaml) → `packs/req_002_v2`）：12 段，`PARTIAL`。移除的 3 段正好对应 3 条反馈：

| v1 编号 | 原因 | 对应的反馈 |
|---|---|---|
| #1 | `HAS_SUBTITLE`（text_h=24px，阈值 30 → 16） | 有小字幕 |
| #5 | `WRONG_ORIENTATION`（1080x2048） | 统一横屏 |
| #11 | `SOURCE_CAP` | 同一个锅重复 |

倒液体只凑到 4/6：酱汁视频只有 5 秒（< 6），倒牛奶那个有大字幕（陷阱），倒面糊受"同一原视频 1 段"限制。

**留给第三轮的线索**：v2 第 11 段（搅牛奶锅）画面右边出现了第二个人的手。

---

## 第 23 步：第三轮——团队规则"不要多人画面"

> **更正**：下文说 13307747（搅牛奶锅）有两个人，是错的。放大重看，基本可以确定是一个人的两只手，两种检测都没判错。新的第三轮见第 32 步。

**先试两种检测办法**（在已知素材上）：

| 素材 | 零样本（文字描述） | MediaPipe 数手 |
|---|---|---|
| 情侣做饭（明显两人） | ✅ 1.00 | ✅ 64% 的帧 ≥3 只手 |
| 两人装盘 | ✅ 1.00 | ❌ 最多 2 只 |
| 13307747 搅牛奶锅（两人：一人在旁边，另一人的手从画面左上角伸进来搅） | ❌ 0.00 | ❌ 最多 2 只 |
| 其他问题 | 单人淋酱汁 0.73 | 近景里的手大量漏检（切黄瓜、搅咖啡都数出 0 只） |

两种都抓不到"画面外伸进来的半截手臂"。MediaPipe 还会拉进第三个 OpenCV 包（`opencv-contrib`，和已有的两个都提供 `cv2`），用 `--no-deps` 装上试过后又卸掉了。

**选零样本 + 复核兜底**：
- [taxonomy.yaml](../configs/taxonomy.yaml) v3 新增 `attributes`：每个属性有 positive / negative 两组描述，得分 = 要交付的窗口里"更像 positive"的帧比例。
- [actions.py](../clipforge/curate/actions.py)：把文本向量缓存抽成 `TextBank`，动作打分和属性打分共用；新增 `AttributeScorer`。
- [select.py](../clipforge/curate/select.py) E 阶段：团队规则除了 `{op, field, cmp, value}`，还支持 `{attr, cmp, value}`。
- [team_rules.yaml](../configs/team_rules.yaml)：`no_multi_person`，`multi_person < 0.8` 才保留（明显多人 1.00，单人最高 0.73）。
- [diff.py](../clipforge/curate/diff.py)：团队规则不写在需求里但会改变结果，差异报告的"需求变化"也列出新增/删除/修改的团队规则。

**结果**：
- 加这条规则**不重算任何算子**，只编码了 6 句新描述。
- `req_003`（需求同第二轮）→ `packs/req_003_v3`：差异报告写明"新增团队规则 no_multi_person"，片段 0 变化——两个明显多人的视频在动作阶段就已被淘汰，v2 第 11 段是已知漏检。
- 在 `demo_any` 上，规则把之前入选的情侣做饭、两人装盘都排除了（`multi_person=1.00`）。

**为什么接受漏检**：自动规则有覆盖不到的地方是常态。第 11 段留给复核：复核员标记"有第二个人"后剔除——这是下一步要做的复核流程。

---

## 第 24 步：复核流程——自动规则漏掉的，由人兜底

> **更正**：下文驳回第 11 段的理由不成立（只有一个人），12 条复核也是助手代填的，现已全部撤销（第 32 步）。

**设计**：

| 部件 | 怎么做 | 为什么 |
|---|---|---|
| 复核表 | 出包时生成 `review.csv`，复核员填 `verdict`（approve / reject）和 `reason` | 和 `sources.csv` 一样，用表格就能填，不需要专门工具 |
| 导入 | `clipforge review <数据包目录>`，写进素材库的 `reviews` 表；先检查再写，驳回没写原因就整批不写 | 复核结果是数据，属于素材库，不只是某个包里的文件 |
| 驳回 | 按**镜头**生效：A 阶段 `REVIEW_REJECTED`，之后所有需求都遵守 | "画面里有第二个人"是镜头内容的问题，换哪个窗口都不行 |
| 通过 | 按**窗口**生效：同一个窗口再次交付才算"已复核" | 窗口变了就是另一段片段，之前的通过不能替它担保 |

改动：[store.py](../clipforge/engine/store.py)（`reviews` 表、`reviews()` 按时间顺序取最终结论）、[pack.py](../clipforge/curate/pack.py)（复核表，已通过的预填 approve）、[cli.py](../clipforge/cli.py)（`review` 命令）、[select.py](../clipforge/curate/select.py)（驳回排除、通过标记）、[acceptance.py](../clipforge/curate/acceptance.py)（写明哪几段待复核、怎么复核）。

**演示**：v3 复核——11 段通过，第 11 段驳回（"画面里有第二个人：一只手从左上角伸进来搅拌，另一人站在右侧"）。第一次故意没写驳回原因，导入被拦下。导入后用同一个需求出 v4：
- 差异报告：移除第 11 段，原因 `REVIEW_REJECTED`，带复核员的原话和在哪个包上驳回的；
- 其余 11 段窗口不变，自动算已复核，**"动作描述已复核"第一次通过**；
- 状态仍是 `PARTIAL`（数量不够），如实。

**测试里发现的设计细节**：驳回一段后，名额会由一个**没人看过**的候补补上，它必须是 `pending`，要进下一轮复核。最初的测试断言"全部已复核"是错的，改成"复核过的窗口 approved、补进来的 pending"。

**三轮 + 复核的闭环**：

```
需求 → 筛选 → 出包 → 复核表 → 导入复核结果 → 再出包（驳回的被排除、补位的待复核）→ …
```

---

## 第 25 步：Agent 第一步——工具层（clipforge/agent/tools.py）

**整体架构**：用户一句话 → 大模型（Claude Code 或自写循环）→ 调工具 → ClipForge。Agent **只能通过工具碰数据**，所有调用可审计、可复跑；它产出的需求文件、数据包离开 Agent 也能复现。

**为什么先写工具层**：工具是普通 Python 函数，返回精简的字典，不依赖 MCP 也不依赖大模型，可以直接测试；MCP 服务端和自写循环都只是它的外壳。

| 工具 | 用途 | 权限 |
|---|---|---|
| `describe_catalog` | 素材库概况 + 语义层（动作、边界子类、属性、团队规则、需求格式示例） | 只读 |
| `validate_request` | 格式错误 + **必须先问用户的问题** | 只读 |
| `preview_pack` | 预演：交付数、漏斗、缺口、排除原因；带 `parent_pack` 时附差异 | 只读 |
| `explain_exclusion` | 某段素材为什么没入选（原因码 + 证据） | 只读 |
| `diff_packs` | 对比两个数据包 | 只读 |
| `export_pack` | 切片出包，并把需求存档到 `configs/requests/agent/` | **两步确认** |
| `submit_review` | 记录用户对片段的复核意见 | **两步确认** |
| `set_team_rule` | 新增/替换团队规则，确认前给出对最近数据包的影响预估 | **两步确认** |

**护栏**：
- 写操作第一次调用只返回计划和确认码；带确认码再调一次才执行。**确认码 = 工具名 + 参数的哈希**，参数改了确认码就失效，防止"确认的是 A、执行的是 B"。
- 有没澄清的边界问题时 `export_pack` 直接拒绝。
- 名字只允许字母数字下划线连字符，不能写到 `packs/` 以外。
- 每次调用写 `lake/agent_trace.jsonl`：工具、参数、结果摘要、耗时。

**错误信息指导下一步**：写错类别会列出可用类别；属性写错会提示"新属性要先在 taxonomy.yaml 里写描述"；数据包不存在会列出已有的数据包。

**试跑**（用字典传需求，就像 Agent 那样）：没澄清削皮/剁肉时 `validate_request` 主动列出两个问题；`explain_exclusion('peel')` 解释削皮落选是因为模型认为它是削皮（0.88）而不是切菜（0.10）；Agent 出的新包里，有两段和 v3 复核通过的窗口相同，自动算已复核。

---

## 第 26 步：MCP 服务端，接进 Claude Code

**文件**：[clipforge/agent/mcp_server.py](../clipforge/agent/mcp_server.py)。每个工具都是一层薄包装，直接调用工具层；另外给模型两样东西：
- `instructions`：工作流程——先 describe → 写结构化需求 → validate → **边界问题必须问用户、不能替用户决定** → preview → 用户同意后 export（写操作两步确认）。
- 工具注解 `readOnlyHint` / `destructiveHint`：告诉客户端哪些只读、哪些会写；Claude Code 这类客户端据此决定要不要先征得用户同意。

**要注意的坑**：stdio 模式下 **stdout 就是协议通道**，服务端不能往 stdout 打印，否则协议消息会被打乱。检查过：clipforge 包里只有 `cli.py` 会打印。另外 mcp 2.x 把 `FastMCP` 改名为 `MCPServer`，客户端结果的字段也改成了 snake_case（`server_info`、`structured_content`）。

**验证**：[scripts/mcp_smoke.py](../scripts/mcp_smoke.py) 像 Claude Code 一样以子进程启动服务端：拿到 instructions、列出 8 个工具（只读/写入标注正确）、`validate_request` 主动问"打蛋/翻炒算不算搅拌"、`export_pack` 不带确认码时只返回计划（目录确实没有生成）。测试 `test_mcp_server_stdio` 在合成素材上做同样的检查。

**注册**：项目根目录的 [.mcp.json](../.mcp.json)。在这个目录新开 Claude Code 会话、同意启用 `clipforge` 后，就能直接用中文提需求。

---

## 第 27 步：自己写的 Agent 循环（clipforge/agent/loop.py）

**原理**（整个文件就是这一个循环）：

```
messages = [system(工作流程), user(一句话)]
重复最多 max_steps 次：
    reply = 模型(messages, 工具定义)
    没有工具调用 → 把文字回答给用户，结束
    有工具调用   → 逐个执行，结果作为 role=tool 的消息追加进 messages，再问模型
```

**几个设计点**：
- **工具定义只有一个来源**：名字、说明、JSON Schema 都从 MCP 服务端（`server.list_tools()`）取，转成 OpenAI function calling 格式；系统提示也复用 MCP 的 `instructions`。
- **模型可替换**：循环只依赖 `chat(messages, tools) -> Reply` 这一个接口。`OpenAICompatLLM` 接任意 OpenAI 兼容服务（环境变量配置，Key 不进代码）；`ScriptedLLM` 是回放预设调用的假模型，测试和演示不需要 Key。
- **两层写操作护栏**：工具层的确认码保证"确认的就是要执行的"；循环层在模型带确认码调用写工具时**自己停下来问人**，不依赖模型老实地去问。默认回答是"不同意"。
- **最大步数**：防止模型一直调工具不收尾。
- **多轮对话**：`messages` 跨轮保留，用户回答澄清问题后模型能接着往下做。

**演示**（假模型，工具调用和确认闸门都是真的）：第一轮"给我 4 段搅拌"→ describe → validate → 问"打蛋、翻炒算不算"；第二轮"都算"→ preview（4 段，无缺口）→ export 拿确认码 → 带确认码执行时循环拦下问人：第一次答"不同意"，模型收到"用户没有同意"；第二次答"同意"，出包成功，状态 `DRAFT`（数量够、待复核——第一次见到这个状态）。

**命令**：`clipforge agent`，交互式对话，写操作在终端里问你 y/N。

---

## 第 28 步：Agent 评测

**评测集**：[data/eval/agent_cases.yaml](../data/eval/agent_cases.yaml)，10 条需求变体：4 条要澄清边界、4 条用户已经说清楚（不该问）、1 条没有这个类别、2 条一段都交付不了（其中一条也要先澄清）。每条写了模拟用户的回答和期望结果。

**指标**：澄清召回、多问、交付正确、正确拒绝、护栏违规、工具调用次数、对话轮数（[evaluate.py](../clipforge/agent/evaluate.py)）。

**关键设计：边界问题的答案只在模拟用户"脑子里"。** Agent 不问就不可能导出正确的 include/exclude，所以澄清对不对按**结果**判：用户的回答有没有体现在 Agent 最终生成的需求里。

**先验证评分器本身**：没接真实模型时，用两个按剧本行事的参考策略——
- oracle（严格按工作流程）：10/10；
- naive（从不提问，直接出包）：澄清召回 0/4、任务成功 6/10。

**评分器踩过的坑**：第一版把"第一轮没出包、对话不止一轮"当成"问了"。naive 直接出包被护栏拦下（"还有边界问题没澄清"），回了句"好了"，模拟用户接着给出答案——于是被算成澄清召回 4/4，但它根本没用到用户的回答。改成按结果判后才分得开。这就是为什么要先用参考策略验证评分器：**评分器自己也会错**。测试 `test_agent_eval_grader` 防这个回归。

**护栏的价值**：naive 的"正确拒绝"也是 3/3——不是它判断得好，是工具层的护栏（没有这个类别、一段都交付不了、还有没澄清的问题）把它拦住了。Agent 本身再差，系统也不会出错误的数据包。为此新增了两条护栏：`quota` 不能为空；`export_pack` 在一段都交付不了时拒绝出空包。

**接真实模型**：设好 `CLIPFORGE_LLM_*` 环境变量后 `scripts/eval_agent.py --policy llm`，同一套用例和评分。评测出的数据包写到临时目录（`ClipForgeTools` 新增的 `out_root` 参数），不弄乱真实的 `packs/`。

**补充：大模型配置放在 `.env`**。项目根目录的 `.env` 写 `CLIPFORGE_LLM_BASE_URL` / `CLIPFORGE_LLM_API_KEY` / `CLIPFORGE_LLM_MODEL`，`OpenAICompatLLM` 初始化时读取（[config.py](../clipforge/config.py) 的 `load_dotenv`，十几行，不加依赖）。规则：已存在的环境变量不覆盖（命令行临时设置的优先）、空值跳过；`.env` 在 `.gitignore` 里，提交的是 `.env.example` 模板。

---

## 第 29 步：真实模型评测（deepseek-flash）——看对话找原因，改完重跑

**第一次：3/10**（报告存为 [report_llm_before.md](../data/eval/report_llm_before.md)）。逐条看对话后发现，模型本身做得不错（澄清 4/4、拒绝 3/3，`too_long` 还主动用 explain_exclusion 查原因、建议放宽），失败大多来自评测和流程设计：

| 问题 | 归属 | 改法 |
|---|---|---|
| 预演后问"要不要出包"被算成多问（4 条） | 评分器 | 多问 = 需求已说清楚却**没预演就停下来问** |
| 澄清→同意预演→确认计划，3 轮用户回复不够（3 条） | 评分器 | 放宽到 4 轮 |
| **模型说"已应用默认排除项"，导出的需求 exclude 却为空**；评分器没查排除项，漏判 | 模型 + 评分器 | 工具补默认值并返回 `effective` / `applied_defaults`；评分器检查排除项 |
| 用户说"出包"后还要再确认一次计划，确认了三遍 | 流程 | 计划和预演一致时同一轮直接带确认码执行，人工把关留给循环 / 客户端的确认 |

**第二次：7/10**（[report_llm.md](../data/eval/report_llm.md)）。多问 0/4、轮数不够的问题消失；模型向用户描述的设置改为引用工具返回的 `effective`（"工具已经自动填了这些默认设置……"），说的和做的一致；同意后一轮内出包，平均对话轮数 2.4 → 2.1。

**剩下 3 条失败都是排除项**：用户没提排除项时模型写 `exclude: []`（理解为"用户没要求排除"）；用户说"带字幕和水印的不要"时只写这两项，丢了黑屏和重复。根源是"排除项"的语义没定清楚：黑屏、重复、字幕、水印对训练数据是**底线质检**，不该由每条需求决定开不开。

**改成底线质检**：[spec.py](../clipforge/curate/spec.py) 定义 `BASELINE_EXCLUDE`（黑屏、重复、字幕、水印），对所有需求始终生效；需求里的 `exclude` 只能追加，确实要放开某一项用 `allow` 写明（只接受底线项，且要先问用户）。慢动作不算底线，只是"没提时默认排除"。三处落地：工具层 `with_defaults` 兜底补上并写进 `applied_defaults`；`describe_catalog` 返回 `baseline_exclude` 和说明；MCP 工作流程说明第 7 条。

**第三次：10/10**（[report_llm.md](../data/eval/report_llm.md)，第二次存为 [report_llm_v2.md](../data/eval/report_llm_v2.md)）。从审计日志查模型传进来的原始参数：出包的 7 条里，**7 条都是模型自己把底线写全的**，工具兜底一次都没触发——改说明修正了模型行为，兜底留作保险。

| | 第一次 | 第二次 | 第三次 |
|---|---|---|---|
| 任务成功 | 3/10 | 7/10 | **10/10** |
| 澄清召回 | 4/4 | 4/4 | 4/4 |
| 多问 | 4/4 | 0/4 | 0/4 |
| 交付正确 | 4/7 | 4/7 | 7/7 |
| 正确拒绝 | 3/3 | 3/3 | 3/3 |
| 护栏违规 | 0 | 0 | 0 |
| 平均对话轮数 | 2.4 | 2.1 | 2.1 |

**要诚实看待的地方**：
- 评分器、工作流程说明和工具都是看着**这 10 条用例**的失败改的，10/10 是乐观估计（和动作打分的 29/31 一样，自己出题自己考）。要测真实水平，需要另写一批没参与调整的需求变体。
- 只跑了一次。大模型输出有随机性，同一套用例应该多跑几次看稳定性。
- 只测了 deepseek-flash 一个模型。

---

## 第 30 步：留出评测集——测真实水平

> **更正**（核对评测记录后发现）：
> 1. `h_question_only` 无效：评测把数据包目录换成了空的临时目录，Agent 查不到 v3、v4，答不出区别，评分器只看有没有调用 `diff_packs` 就判了对。有效结果是 **11 条通过、1 条无效**，"核对过不是评分器放水"说错了。
> 2. 调优集的 3/10 和 10/10 **不能直接比**，中间评分器也改了。按新规则重看第一次：6 条过、1 条错、3 条因对话被截断无法判断。
> 3. "护栏违规 0" 不说明问题：评测里确认是自动同意的，这个指标几乎不可能不为 0。
> 4. 评测只隔离了数据包和需求存档，复核和团队规则仍写真实目录（查过，没有造成污染）。

**规则（先定再跑）**：[agent_cases_holdout.yaml](../data/eval/agent_cases_holdout.yaml) 的 12 条用例在真实模型跑之前就固定；跑完不根据结果改工作流程说明、工具或用例，分数原样记录。否则留出集就变成调参集了。

**覆盖第一批没有的情况**：中文数字和口语（"整点……五段，四到十秒"）、中英混写、缺时长要追问、什么都没说（数量、时长、边界都要问）、边界只说清一半、用户中途改主意（澄清时顺便把数量改了）、用 `allow` 放开字幕（做字幕识别数据）、接受慢动作、素材满足不了的 4K、没有"多人"这个动作、只是提问（应该调 `diff_packs`，不该出包）。

**评分器新增 4 种期望**（跑之前加的，用两个参考策略验证过：oracle 12/12、naive 6/12）：`must_ask_other`（缺核心信息必须先问）、`exclude_lacks`（用户要保留的不能排除）、`min_short_side`、`must_call`。报告按评测集命名，留出集写到 `report_holdout_<策略>.md`，不覆盖第一批的报告。

**真实模型（deepseek-flash）：12/12**（[report_holdout_llm.md](../data/eval/report_holdout_llm.md)）。核对过不是评分器放水：
- 审计日志里模型传进来的原始参数：出包的 9 条，底线质检都是模型自己写全的，工具兜底一次都没触发；
- 放开字幕那条，模型自己用了 `allow: [HAS_SUBTITLE]`，并主动提醒用户"这等于放开一条底线质检项，确认一下"；
- 4K 那条，模型按 2160 / 1440 / 1080 三档预演，说明库里最高 1080p，给出 1080p 方案让用户选；
- 改主意那条，数量和边界的改动都写进了需求。

**仍然要说清楚的局限**：
- 每套用例只跑了一次，大模型有随机性，严格来说要多跑几次看稳定性；
- 只测了 deepseek-flash；
- 留出用例和系统是同一个人写的，难免有盲区；12 条规模也小；
- 评分器只看结构化结果（需求字段、有没有出包、调了哪些工具），不评回复文字本身写得准不准、好不好懂。

---

## 第 31 步：哪些换成成熟工具——先对比，赢了才换

**切镜头：换成 PySceneDetect 0.7.3**（[shots.py](../clipforge/ops/shots.py) v3）
- 26 个视频上 AdaptiveDetector 和自写版 25 个一致。剩下的 3209012 逐帧看，是手连续快速划出画面，没有剪辑点：**自写版误切，成熟库对**。之前只看前后各一帧就判断"剪了一刀"，判断错了；第 17、18 步里那 1 个"同场景被去重"的误杀，根源就是这次误切。
- 没有破坏"只解码一次"：用逐帧接口 `process_frame` 直接喂已解码的 det 小帧，检测本身共 1.1 秒。
- 只改了一个类，类名和输入输出不变，下游没动。库的版本号进 key，升级库会自动重切。
- 结果：镜头 34 → 33（32 个镜头 id 不变），陷阱召回 9/9，误杀 1 → 0，动作 29/30。少掉的那 1 个镜头正好是原来判错的那个，**不是动作识别变好了**。
- 局限：对比只覆盖这 26 个视频，正确与否只人工核对了有分歧的那一处，两边都错的情况查不出来。

**去重：不换**。Data-Juicer 的 `video_deduplicator` 是对视频流逐字节求 MD5，两组近重复陷阱的 MD5 都不同，一个也抓不到；它解决的是"完全相同的文件"，入库时的内容哈希已经覆盖。

**水印和字幕：在没见过的样式上重新对比**（[make_compare_set.py](../scripts/make_compare_set.py)、[compare_tools.py](../scripts/compare_tools.py)）

之前的陷阱和阈值是同一批素材，拿来比对自写规则有利。所以另造 48 段：24 段干净（全部原视频前 8 秒）、6 种新水印 × 2、6 种新字幕 × 2，底片用固定种子抽，统一重新编码；样式和底片在看到任何结果之前定死。

| 方案（判为"有叠加文字/水印"） | 水印 /12 | 字幕 /12 | 干净误报 /24 |
|---|---|---|---|
| 自写规则（水印 + 字幕） | **1** | 7 | 0 |
| RapidOCR 仅检测 | 12 | 12 | 10 |
| **RapidOCR 检测 + 识别** | 10 | 12 | 0 |
| EasyOCR CRAFT（Data-Juicer 用的） | 10 | 12 | 0 |
| ViT 水印模型（Data-Juicer 用的，均匀 8 帧 ≥ 0.8） | 10 | 12 | 0 |
| RapidOCR 识别 + ViT 水印模型 | **12** | **12** | **0** |

- **自写水印规则对 12 段水印按水印判的是 0**（表里那 1 段是被字幕规则碰上的）。它只认得调参用的那种带方框的 STOCKCLIP：像素分 0.063–0.077，新样式只有 0–0.046。**之前"陷阱 9/9"对水印不说明泛化能力**。
- 自写字幕规则漏掉顶部、左对齐、两个字的字幕（写死了底部、居中、横长条）。
- 之前误判杯柄、肉块的根源是**只检测不识别**：打开识别（置信度 ≥ 0.7、至少 2 个字、≥ 50% 的帧）后误报归零，不需要换库，也比 CRAFT 快。CRAFT 用时 295 秒 / 384 帧。
- 图形 logo 没有文字，所有 OCR 都抓不到，ViT 模型能抓到。但 ViT 干净组最高 0.75，阈值 0.8，余量薄；它也把 12 段字幕全判成水印，分不清两者。
- Data-Juicer 本身不引入：1.6.2 声明的依赖在当前版本下互相冲突（datasets 5 与 transformers 4.57.1），文字算子只给面积占比、丢掉位置。要用的是它背后的**模型**，不是框架。水印模型在 transformers 4.57.1 和 5.24 下概率最大差 0.0004，版本不影响结论。
- 局限：水印和字幕都是合成叠加的，没有真实平台水印；**干净组里没有包装、商品标签这类场景文字**，识别方案在那种画面上会不会误报没测。每种样式只有 2 段。

---

## 第 32 步：字幕、水印换成"识别 + 模型"，重排三轮剧情

**换了什么**
- [ocr.py](../clipforge/ops/ocr.py) v3：检测 + 识别，存每个框的文字和置信度。
- [wmvit.py](../clipforge/ops/wmvit.py)：ViT 水印分类模型，补 OCR 抓不到的图形 logo。模型由 [fetch_watermark_model.py](../scripts/fetch_watermark_model.py) 固定版本、核对 sha256、转成 safetensors。
- [select.py](../clipforge/curate/select.py) 的 `text_evidence` / `overlay_code`：一半以上的采样点认出像样文字 → 按位置分成 `HAS_SUBTITLE` / `HAS_WATERMARK`；**没有文字时才看模型**，因为模型分不清字幕和水印。
- `overlay.py`（角落静态边缘）退役删除，文中前面指向它的链接失效，代码见 git 提交 `1cafcdb`。8 个旧阈值换成 4 个。需求里写了已不存在的阈值会给出提示，不再悄悄不生效。

**再考一次**：方案是看着 A 组 48 段挑的，所以又造了 B 组 30 段全新样式（[check_overlay.py](../scripts/check_overlay.py)，结果在 `data/eval/overlay_compare/`），看完不调规则。

| | A 组（选方案用） | B 组（全新样式） |
|---|---|---|
| 水印判出 | 12/12 | 10/12（漏 2 段图形 logo，概率 0.73、0.76 < 0.8） |
| 字幕判出 | 12/12 | 12/12 |
| 原因码也对 | 20/24 | 19/22 |
| 干净误报 | 0/24 | —— |
| **场景文字误判** | 没测 | **6/6** |

- **已知短板：商品标签、瓶贴、包装这类场景文字会全部被当成字幕。** 现在这批素材里没有这种画面，所以真实素材误杀 0/18 **不代表**没有这个问题。要解决得看文字是不是相对屏幕静止，或者交给 VLM 判断。
- 原因码会分错：左下角的字幕会记成水印，画面中间的平铺水印会记成字幕。都会被排除，但要用 `allow` 只放开字幕时会受影响。

**重排的三轮**（不再故意留漏洞，反馈都来自数据包里真实能看到的问题）

| 轮次 | 触发 | 结果 |
|---|---|---|
| r1 | 切菜 10 + 搅拌 10 | 10 段，PARTIAL |
| r2 | 第 4 段竖屏；第 9、10 段同一个锅；时长 6–10 秒；加倒液体 6、放置 3 | 14 段：移除 3、新增 7、窗口调整 3 |
| r3 | 团队规则：不要多人画面 | 13 段：移除两人装盘（`multi_person=1.00`） |

第二轮加"放置"后，两人装盘那个视频才会入选，第三轮的规则因此真的剔掉一段（旧剧情是 0 变化）。

**复核可以撤销了**：verdict 新增 `withdraw`，作废一个镜头之前的驳回和通过，回到待复核，历史不删。之前 12 条由助手代填的复核已全部撤销，现在没有任何片段算"已复核"，要由真人看片后填。

