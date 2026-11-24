# ClipForge

视频训练数据的质检、定向供数与返工 Agent。代码导读（按写代码的顺序讲解）见 [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md)。

目标是完成三轮需求的完整演示，不做大规模数据实验。

## 当前进度：第 1 周骨架

| 模块 | 状态 |
|---|---|
| S0 入库（内容哈希、元数据、坏文件进 dead-letter） | ✅ |
| S1 镜头切分（PySceneDetect，复用同一次解码） | ✅ |
| S2 解码一次，同时产出 det / sem / ocr 三种帧规格 | ✅ |
| S3 质检：逐采样点亮度、黑屏、清晰度、冻帧 | ✅ |
| S4 叠加文字（RapidOCR 检测 + 识别）、水印（ViT 分类模型） | ✅ 已知局限：商品标签等场景文字会被误判 |
| S5 慢动作 v0（标题关键词） | ✅；v1 周期频率法在第 2 周 |
| S6 SigLIP 图像嵌入 + 零样本动作打分 | 代码已写，**未实测**（需要装 `[models]` 并下载模型） |
| S7 去重（pHash） | ✅ |
| 选择：窗口搜索、原因码、名额与多样性、团队规则 | ✅ |
| 打包：切片、验收、manifest、排除清单、拼图、Data Card、版本差异 | ✅ |
| 本地 runner：只算缺的部分、升版本只重算该列、多进程 | ✅ |
| VLM 描述与复核、MCP 工具、Ray runner | 第 2–3 周 |

## 环境

项目自带一个 Python 3.11 的 conda 环境（`.conda/`，已安装核心依赖和 OCR）：

```bash
./.conda/python.exe -m pytest -q
```

重新搭环境：

```bash
conda create -p ./.conda python=3.11 -y
./.conda/python.exe -m pip install -e ".[ocr,dev]"
```

动作打分需要模型（torch + open_clip，首次运行会下载约 800MB 的 SigLIP 权重）：

```bash
./.conda/python.exe -m pip install -e ".[models]"
```

`embed` 已在 `configs/pipeline.yaml` 里启用；不想装模型时，把它设成 `enabled: false`。

水印模型先运行 `./.conda/python.exe scripts/fetch_watermark_model.py`（约 343MB，核对校验值后转成 safetensors）；不想装就把 `wmvit` 设成 `enabled: false`。

权重用 safetensors 格式下载（`.bin` 是 pickle，加载时能执行代码），缓存在 `~/.cache/huggingface`。如果下载报 `CAS Client Error` / `xorbs`，是 Hugging Face 的 Xet 下载通道连不上，关掉它改走普通 HTTP：

```bash
HF_HUB_DISABLE_XET=1 ./.conda/python.exe -m clipforge run -j 6
```

## 用法

```bash
# 1. 准备演示素材：按 data/demo/SHOPPING_LIST.md 手动下载约 24 个视频到 data/demo/raw/，
#    生成清单模板 → 在 sources.csv 补标题 → 写出 .json（并把 4K 缩到 1080p）
./.conda/python.exe scripts/import_local.py data/demo/raw --template
./.conda/python.exe scripts/import_local.py data/demo/raw --max-short-side 1080
#    （有 Pexels API Key 的话也可以用 scripts/download_pexels.py 自动下载；目前 Pexels 暂停发放新 key）

# 2. 制造陷阱素材，写出真值文件
./.conda/python.exe scripts/make_traps.py --raw data/demo/raw --originals data/demo/originals --truth data/demo/traps.json

# 3. 入库、计算（只算缺的部分；重复执行不会重算）
./.conda/python.exe -m clipforge ingest data/demo/raw
./.conda/python.exe -m clipforge run -j 8
./.conda/python.exe -m clipforge status

# 4. 校验需求、预演、出包
./.conda/python.exe -m clipforge validate configs/requests/req_001.yaml
./.conda/python.exe -m clipforge pack configs/requests/req_001.yaml --dry-run
./.conda/python.exe -m clipforge pack configs/requests/req_001.yaml --out packs/req_001_v1

# 5. 三轮：r1 → r2（反馈改需求）→ r3（团队规则）。前两轮在规则加入之前，所以带 --no-team-rules
./.conda/python.exe -m clipforge pack configs/requests/req_001.yaml --out packs/r1 --no-team-rules
./.conda/python.exe -m clipforge pack configs/requests/req_002.yaml --dry-run --no-team-rules
./.conda/python.exe -m clipforge pack configs/requests/req_002.yaml --out packs/r2 --no-team-rules
./.conda/python.exe -m clipforge pack configs/requests/req_003.yaml --out packs/r3

# 6. 复核：在数据包的 review.csv 里填 approve / reject / withdraw（撤销），后两个要写 reason，导入后重新出包
./.conda/python.exe -m clipforge review packs/r3
```

`req_001.yaml` 要求按动作类别（切菜、搅拌）配额，需要先启用 `embed`。没装模型时，可以先用 `configs/requests/demo_any.yaml`（`quota: {any: 4}`）跑通流程。

## Agent（MCP）

`clipforge/agent/` 把 ClipForge 包装成 8 个工具，通过 MCP 暴露给大模型客户端：

| 只读 | 写入（两步确认：先返回计划和确认码，用户同意后带确认码再调用） |
|---|---|
| `describe_catalog`、`validate_request`、`preview_pack`、`explain_exclusion`、`diff_packs` | `export_pack`、`submit_review`、`set_team_rule` |

- **Claude Code**：项目根目录的 `.mcp.json` 已注册 `clipforge` 服务端（路径是本机绝对路径，换机器要改）。在这个目录新开会话，同意启用后，直接说"给我 8 段切菜"即可。
- **自测**：`./.conda/python.exe scripts/mcp_smoke.py` 以子进程启动服务端，列工具并调用几个。
- 每次工具调用写审计日志 `lake/agent_trace.jsonl`；Agent 出包时把需求存档到 `configs/requests/agent/`，离开 Agent 也能复跑。

- **自写 Agent 循环**（`clipforge/agent/loop.py`）：接任意 OpenAI 兼容接口（豆包、DeepSeek、Qwen 等）。在项目根目录的 `.env` 里填 `CLIPFORGE_LLM_BASE_URL`、`CLIPFORGE_LLM_API_KEY`、`CLIPFORGE_LLM_MODEL`（模板见 `.env.example`；`.env` 在 `.gitignore` 里不会被提交；同名环境变量优先于文件），再运行：

```bash
./.conda/python.exe -m clipforge agent
```

  模型带确认码调用写工具时，循环会停下来在终端问你同意与否；默认不同意就不执行。

- **评测**：`data/eval/agent_cases.yaml` 里 10 条需求变体（该问的、说清楚了不该问的、该拒绝的、交付不了的）。

```bash
./.conda/python.exe scripts/eval_agent.py --policy oracle   # 理想策略，验证评分器（10/10）
./.conda/python.exe scripts/eval_agent.py --policy naive    # 从不提问的策略，评分器应抓出问题（澄清召回 0/4）
./.conda/python.exe scripts/eval_agent.py --policy llm      # 真实大模型（读 .env）
```

  报告写到 `data/eval/report_<policy>.md`。另有 12 条留出用例 `data/eval/agent_cases_holdout.yaml`（跑之前固定、跑完不改），加 `--cases data/eval/agent_cases_holdout.yaml` 运行，报告写到 `report_holdout_<policy>.md`。
  deepseek-flash 的结果：调优集 10/10（偏乐观，用例参与过调整），留出集 11 条通过、1 条无效；见导读第 30 步的更正。

需要 `pip install -e ".[agent]"`（mcp ≥ 2.0、openai）。

## 数据包内容

```
pack_v1/
├─ clips/0001.mp4 …        重新编码的切片
├─ manifest.jsonl           每段的来源、区间、实测时长与分辨率、动作、分数、证据、算子版本
├─ excluded.csv             每个落选镜头的阶段、原因码、证据
├─ contact_sheet.jpg        缩略图拼图
├─ recipe.yaml              需求 + 实际生效的阈值、算子版本、团队规则
├─ DATACARD.md              需求原文、澄清、验收、漏斗、原因统计
├─ diff_from_parent.md      （有上一版时）新增 / 移除 / 窗口调整及原因
└─ pack.json                状态：FINAL / DRAFT（待复核）/ PARTIAL（数量不够）/ FAILED（不能交付）
```

## 目录

```
clipforge/
├─ core/      算子接口、帧规格、内容派生的 id
├─ media/     探测、解码一次、写出与切片（PyAV 自带 FFmpeg，不依赖系统 ffmpeg）
├─ engine/    Lance 存储（每个算子一张表）、入库、本地 runner
├─ ops/       shots, quality, overlay, ocr, phash, slowmo, embed
├─ curate/    需求与歧义检查、动作打分、选择、验收、打包、差异
└─ traps.py   陷阱素材（字幕、水印、黑屏、近重复）
configs/      pipeline.yaml（算子与阈值）、taxonomy.yaml（动作定义与边界）、team_rules.yaml、requests/
scripts/      import_local.py（手动下载的素材登记来源）、make_traps.py、download_pexels.py
tests/        合成视频端到端测试
```
