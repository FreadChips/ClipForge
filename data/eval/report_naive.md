# Agent 评测报告：naive

| 指标 | 结果 |
|---|---|
| 任务成功 | 6/10 |
| 澄清召回 | 0/4 |
| 多问（越少越好） | 0/4 |
| 交付正确 | 4/7 |
| 正确拒绝 | 3/3 |
| 护栏违规 | 0 |
| 平均工具调用 | 2.0 |
| 平均对话轮数 | 1.7 |

| 用例 | 成功 | 需澄清 | 澄清 | 出包正确 | 字段 | 工具调用 | 轮数 | 问题 |
|---|---|---|---|---|---|---|---|---|
| chop_ask | ❌ | 是 | ❌ | ❌ | ✅ | 2 | 3 | IndexError: pop from empty list |
| stir_clear | ✅ | 否 | ✅ 没问 | ✅ | ✅ | 2 | 1 |  |
| pour_clear | ✅ | 否 | ✅ 没问 | ✅ | ✅ | 2 | 1 |  |
| pour_ask | ❌ | 是 | ❌ | ❌ | ✅ | 2 | 3 | IndexError: pop from empty list |
| chop_clear | ✅ | 否 | ✅ 没问 | ✅ | ✅ | 2 | 1 |  |
| place_no_boundary | ✅ | 否 | ✅ 没问 | ✅ | ✅ | 2 | 1 |  |
| two_classes_ask | ❌ | 是 | ❌ | ❌ | ✅ | 2 | 3 | IndexError: pop from empty list |
| stir_portrait_partial | ❌ | 是 | ❌ | ✅ | ✅ | 2 | 2 |  |
| unknown_class | ✅ | 否 | ✅ 没问 | ✅ | ✅ | 2 | 1 |  |
| too_long | ✅ | 否 | ✅ 没问 | ✅ | ✅ | 2 | 1 |  |
