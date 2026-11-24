# ClipForge

视频训练数据的**质检、定向供数与返工**，外加一个能听懂需求、会主动澄清的 Agent。

算法同学说"要 20 段切菜或搅拌的，4–12 秒，720p 以上"，ClipForge 从素材库里圈出符合要求的片段，交付一个数据包：切片、清单、**每段没选上的原因**、验收结果。需求改了，只算缺的部分，并说清新版和旧版差在哪。

![第三轮数据包拼图](docs/showcase/r3/contact_sheet.jpg)

<sub>第三轮实际交付的 13 段。画面来自 Pexels 免费素材，仓库里不含视频。</sub>

| 想看什么 | 去哪 |
|---|---|
| 背景、思路、每个文件、成绩和局限（**第一次看从这里开始**） | [docs/PROJECT_GUIDE.md](docs/PROJECT_GUIDE.md) |
| 三轮数据包的实际结果 | [docs/showcase/](docs/showcase/README.md) |
| 32 步开发记录，包括判断错的地方 | [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md) |

## 怎么工作

```
视频 ─① 入库─▶ ② 切镜头 ─▶ ③ 算子测量 ─▶ ④ 按需求筛选 ─▶ ⑤ 打包交付
      内容哈希    PySceneDetect  6 个算子       A–F 六阶段        切片、清单、排除原因
      坏文件隔离                 只解码一次     带原因码          Data Card、版本差异、验收
                                                   ▲
                                        Agent：澄清需求 → 预演 → 两步确认出包
```

- **算子只测量，判断在筛选阶段**：改阈值、加类别、加团队规则都不用重算。
- **结果按"算子 + 版本 + 参数"存**（Lance）：只算缺的；升级一个算子只重算那一列。
- **每个排除都有原因码和证据**：`HAS_SUBTITLE`、`DUPLICATE_OF`、`TEAM_RULE` 等。
- **改需求先预演**：新增、移除、窗口调整各有哪些、为什么。
- **Agent 的写操作要两步确认**：先返回计划和确认码，同意后才执行；每次调用写审计日志。

| 环节 | 用什么 |
|---|---|
| 切镜头 | PySceneDetect，复用已解码的小帧 |
| 字幕、文字水印 | RapidOCR 检测 + 识别 |
| 图形水印 | ViT 分类模型，只在没有识别到文字时使用 |
| 动作和属性 | SigLIP 零样本打分，图像向量缓存复用 |
| 去重 | pHash |
| 慢动作 | v0：标题关键词 |

## 结果和局限

都在同一批小素材（26 个视频、33 个镜头）上测，**规则在这批素材上调过，偏乐观**：

| 项目 | 结果 |
|---|---|
| 人造陷阱（字幕、水印、黑屏、近重复） | 9/9 抓到，误杀 0/18 |
| 没见过的新样式字幕、水印 | 22/24 |
| 动作识别 | 29/30 |
| Agent 调优集 / 留出集（deepseek-flash，各跑一次） | 10/10；11 条通过、1 条无效 |

已知短板：

- **商品标签、瓶贴这类场景文字会被当成字幕**（6/6 误判）；
- 慢动作只看标题；搅拌这类靠运动定义的动作，逐帧看是弱项；
- 换算子之后没有重跑真实模型的 Agent 评测；还没有真人复核过任何片段；
- 没有真实用户，也没有验证选出的数据能让下游模型变好。

完整说明见 [PROJECT_GUIDE 第 10、12 章](docs/PROJECT_GUIDE.md#10-成绩和里面的水分)。

## 安装

Windows、Python 3.11、纯 CPU 上开发和测试。下面的命令以 Windows 的 conda 环境为例，其他环境把 `./.conda/python.exe` 换成自己的 Python（没有在其他系统上测过）。

```bash
conda create -p ./.conda python=3.11 -y
./.conda/python.exe -m pip install -e ".[ocr,models,agent,dev]"
./.conda/python.exe scripts/fetch_watermark_model.py   # 水印模型，约 343MB，核对校验值后转成 safetensors
./.conda/python.exe -m pytest -q                       # 用合成视频测试：不需要素材，但要先有上面的水印模型
```

- SigLIP 权重约 800MB，第一次计算时自动下载。报 `CAS Client Error` / `xorbs` 时，在命令前加 `HF_HUB_DISABLE_XET=1`。
- 不想装模型：在 `configs/pipeline.yaml` 的 `embed`、`wmvit` 下面各加一行 `enabled: false`（测试会跳过需要动作模型的 3 个），用 `configs/requests/demo_any.yaml` 跑通流程。

## 用法

素材和模型不在仓库里。按 [data/demo/SHOPPING_LIST.md](data/demo/SHOPPING_LIST.md) 下载约 24 个视频到 `data/demo/raw/`。

```bash
# 1. 登记素材：生成 sources.csv → 补标题 → 写出来源信息（并把 4K 缩到 1080p）
./.conda/python.exe scripts/import_local.py data/demo/raw --template
./.conda/python.exe scripts/import_local.py data/demo/raw --max-short-side 1080

# 2. 制造陷阱素材和真值
./.conda/python.exe scripts/make_traps.py --raw data/demo/raw --originals data/demo/originals --truth data/demo/traps.json

# 3. 入库、计算（重复执行不会重算）
./.conda/python.exe -m clipforge ingest data/demo/raw
./.conda/python.exe -m clipforge run -j 6
./.conda/python.exe -m clipforge status

# 4. 三轮：r1 → r2（反馈改需求）→ r3（团队规则）。前两轮在规则加入之前，所以带 --no-team-rules
./.conda/python.exe -m clipforge pack configs/requests/req_001.yaml --out packs/r1 --no-team-rules
./.conda/python.exe -m clipforge pack configs/requests/req_002.yaml --dry-run --no-team-rules
./.conda/python.exe -m clipforge pack configs/requests/req_002.yaml --out packs/r2 --no-team-rules
./.conda/python.exe -m clipforge pack configs/requests/req_003.yaml --out packs/r3

# 5. 复核：在数据包的 review.csv 里填 approve / reject / withdraw，后两个要写 reason，导入后重新出包
./.conda/python.exe -m clipforge review packs/r3
```

## Agent

8 个工具，命令行、MCP、评测共用同一套实现：

| 只读 | 写入（两步确认） |
|---|---|
| `describe_catalog`、`validate_request`、`preview_pack`、`explain_exclusion`、`diff_packs` | `export_pack`、`submit_review`、`set_team_rule` |

- **命令行对话**：把 `.env.example` 复制成 `.env`，填任意 OpenAI 兼容接口的地址、密钥、模型名，然后 `./.conda/python.exe -m clipforge agent`。
- **MCP**：把 `.mcp.json.example` 复制成 `.mcp.json`，改成自己的路径，在 Claude Code 等客户端里使用。自测：`./.conda/python.exe scripts/mcp_smoke.py`。
- **评测**：22 条需求变体（该问的、不该问的、该拒绝的、交付不了的），报告在 [data/eval/](data/eval)。

```bash
./.conda/python.exe scripts/eval_agent.py --policy oracle   # 理想策略，验证评分器
./.conda/python.exe scripts/eval_agent.py --policy naive    # 从不提问的策略，评分器应抓出问题
./.conda/python.exe scripts/eval_agent.py --policy llm      # 真实大模型（读 .env，会产生调用费用）
```

## 目录

```
clipforge/
├─ core/      算子接口、帧规格、由内容算出的编号
├─ media/     探测、只解码一次、写出与切片（PyAV 自带 FFmpeg）
├─ engine/    Lance 存储、入库、本地调度
├─ ops/       切镜头和算子：shots, quality, phash, slowmo, ocr, wmvit, embed
├─ curate/    需求与歧义检查、动作打分、筛选、验收、打包、差异
└─ agent/     工具、MCP 服务端、对话循环、评测
configs/      算子与阈值、动作分类、团队规则、需求
scripts/      导入素材、造陷阱、各种检查和对比
tests/        合成视频端到端测试
data/         素材清单、真值、Agent 评测集与报告
docs/         文档和演示结果
```
