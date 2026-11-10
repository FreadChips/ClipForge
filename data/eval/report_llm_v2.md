# Agent 评测报告：llm

| 指标 | 结果 |
|---|---|
| 任务成功 | 7/10 |
| 澄清召回 | 4/4 |
| 多问（越少越好） | 0/4 |
| 交付正确 | 4/7 |
| 正确拒绝 | 3/3 |
| 护栏违规 | 0 |
| 平均工具调用 | 5.0 |
| 平均对话轮数 | 2.1 |

| 用例 | 成功 | 需澄清 | 澄清 | 出包正确 | 字段 | 工具调用 | 轮数 | 问题 |
|---|---|---|---|---|---|---|---|---|
| chop_ask | ❌ | 是 | ✅ | ✅ | ❌ | 6 | 3 | exclude 缺少 ['BLACK_FRAMES', 'DUPLICATE'] |
| stir_clear | ✅ | 否 | ✅ 没问 | ✅ | ✅ | 5 | 2 |  |
| pour_clear | ✅ | 否 | ✅ 没问 | ✅ | ✅ | 5 | 2 |  |
| pour_ask | ❌ | 是 | ✅ | ✅ | ❌ | 6 | 3 | exclude 缺少 ['BLACK_FRAMES', 'DUPLICATE', 'HAS_SUBTITLE', 'HAS_WATERMARK'] |
| chop_clear | ✅ | 否 | ✅ 没问 | ✅ | ✅ | 5 | 2 |  |
| place_no_boundary | ❌ | 否 | ✅ 没问 | ✅ | ❌ | 5 | 2 | exclude 缺少 ['BLACK_FRAMES', 'DUPLICATE', 'HAS_SUBTITLE', 'HAS_WATERMARK'] |
| two_classes_ask | ✅ | 是 | ✅ | ✅ | ✅ | 6 | 3 |  |
| stir_portrait_partial | ✅ | 是 | ✅ | ✅ | ✅ | 6 | 2 |  |
| unknown_class | ✅ | 否 | ✅ 没问 | ✅ | ✅ | 2 | 1 |  |
| too_long | ✅ | 否 | ✅ 没问 | ✅ | ✅ | 4 | 1 |  |
