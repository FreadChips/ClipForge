# Data Card：req_002

状态：**PARTIAL**

## 需求原文

> 第 4 段是竖屏，统一成横屏；第 9、10 段是同一个锅的两个机位，同一个原视频只留一段； 时长改成 6–10 秒；另外加 6 段倒液体、3 段放置。

## 澄清记录

- 打蛋、翻炒算不算搅拌？ → 算
- 削皮、剁肉算不算切菜？ → 剁肉算，削皮不算
- 两种动作要不要各 10 段？ → 各 10 段
- 同一个原视频最多出几段？ → 2 段（第二轮改为 1 段）
- 要不要统一画面方向？ → 统一横屏
- 同一个原视频的不同机位算重复吗？ → 算，同一个原视频最多出 1 段
- 酱汁、蜂蜜、面糊算不算倒液体？ → 都算

## 生效的团队规则

- 无

## 验收

| 检查项 | 结果 | 说明 |
|---|---|---|
| 可解码 | 通过 |  |
| 时长 6–10s | 通过 |  |
| 短边 ≥ 720 | 通过 |  |
| 成品之间无近重复 | 通过 |  |
| 数量满足需求 | 未通过 | chop 缺 7 段, stir 缺 6 段, pour_liquid 缺 2 段 |
| 动作描述已复核 | 未通过 | 第 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14 段待复核（填写数据包里的 review.csv，再运行 clipforge review <数据包目录>） |

## 数量

| 类别 | 需求 | 交付 |
|---|---|---|
| chop | 10 | 3 |
| stir | 10 | 4 |
| pour_liquid | 6 | 4 |
| place | 3 | 3 |

## 漏斗

| 阶段 | 剩余 |
|---|---|
| 全部镜头 | 33 |
| A 镜头级质检 | 27 |
| B 时长/黑屏 | 23 |
| C 动作匹配 | 20 |
| D 去重 | 17 |
| E 团队规则 | 17 |
| F 名额 | 14 |

## 排除原因统计

| 原因码 | 数量 |
|---|---|
| HAS_SUBTITLE | 3 |
| DUPLICATE_OF | 3 |
| SOURCE_CAP | 3 |
| ACTION_MISMATCH | 3 |
| BLACK_FRAMES | 2 |
| HAS_WATERMARK | 2 |
| TOO_SHORT | 2 |
| WRONG_ORIENTATION | 1 |

## 成品统计

- 时长：6.9–10.0s，平均 9.3s
- 来源视频数：14

## 可复现信息

- 算子版本：{"quality": "v1", "phash": "v1", "slowmo": "v0", "ocr": "v3", "wmvit": "v1", "embed": "v1+3f40de"}
- 阈值：{"ocr_min_score": 0.7, "ocr_min_chars": 2, "text_frame_frac": 0.5, "watermark_prob": 0.8, "dup_hamming": 12, "action_min_prob": 0.35}

## 与上一版的差异

上一版：`packs/r1`

## 需求变化

- 数量.place：无 → 3
- 数量.pour_liquid：无 → 6
- 约束.duration_s：[4, 12] → [6, 10]
- 约束.orientation：无 → "landscape"
- 多样性.max_per_source_video：2 → 1
- 类别边界.pour_liquid：无 → {"include": ["sauce", "honey", "batter"]}
- 新增澄清：要不要统一画面方向？ → 统一横屏
- 新增澄清：同一个原视频的不同机位算重复吗？ → 算，同一个原视频最多出 1 段
- 新增澄清：酱汁、蜂蜜、面糊算不算倒液体？ → 都算

## 片段变化

- 保留 4 段，新增 7 段，移除 3 段，窗口调整 3 段


## 移除

| 上一版编号 | 来源 | 原因 |
|---|---|---|
| clips/0004.mp4 | slicing bread vertical video | WRONG_ORIENTATION（1080x2048，需要 landscape） |
| clips/0009.mp4 | stir frying noodles in a wok then plating | SOURCE_CAP（同一原视频已有 1 段） |
| clips/0010.mp4 | stir frying noodles in a wok then plating | SOURCE_CAP（同一原视频已有 1 段） |

## 新增

| 编号 | 动作 | 来源 | 区间 |
|---|---|---|---|
| clips/0001.mp4 | pour_liquid | pouring oil into a frying pan | 12.00–22.00s |
| clips/0004.mp4 | pour_liquid | pouring batter from a bowl | 0.00–8.00s |
| clips/0006.mp4 | pour_liquid | adding oil to a frying pan | 1.00–11.00s |
| clips/0007.mp4 | pour_liquid | pouring coffee from a pot into a cup | 2.50–12.50s |
| clips/0012.mp4 | place | stir frying noodles in a wok then plating | 17.28–24.16s |
| clips/0013.mp4 | place | two people serving pasta from a pot onto plates | 13.50–23.50s |
| clips/0014.mp4 | place | plating steak and grilled vegetables top view | 1.00–11.00s |

## 窗口调整

| 编号 | 来源 | 旧区间 | 新区间 |
|---|---|---|---|
| clips/0002.mp4 | stirring coffee with a spoon | 3.00–15.00s | 3.00–13.00s |
| clips/0008.mp4 | stirring tomato sauce in a pan | 12.50–24.50s | 14.00–24.00s |
| clips/0011.mp4 | stirring milk in a pot on the stove | 5.50–17.50s | 5.50–15.50s |

