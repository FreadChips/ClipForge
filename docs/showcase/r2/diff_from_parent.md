# 与上一版的差异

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
