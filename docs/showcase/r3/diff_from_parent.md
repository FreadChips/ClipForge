# 与上一版的差异

上一版：`packs/r2`

## 需求变化

- 新增团队规则 no_multi_person：排除多人同时操作的画面（{"attr": "multi_person", "cmp": "<", "value": 0.8}）

## 片段变化

- 保留 13 段，新增 0 段，移除 1 段，窗口调整 0 段


## 移除

| 上一版编号 | 来源 | 原因 |
|---|---|---|
| clips/0013.mp4 | two people serving pasta from a pot onto plates | TEAM_RULE:no_multi_person（multi_person=1.00，规则要求 < 0.8） |
