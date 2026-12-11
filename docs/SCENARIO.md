# 受烧成阶段和窑温带约束的瓷釉缺陷工单短词的操作演示

在工程根目录对新库运行 `python3 -m service --db state/demo.sqlite3 demo`。输出逐步列出结构化响应。使用 `python3 -m service actions` 获取其余操作，`check-firing-clause-overlaps` 是一个可单独调用的业务入口。按下表准备前置状态后，再执行该动作。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `stage-kiln-fault-sheet` | `accepted`、`rejected` |
| 2 | `source-rejections` | `rejected` |
| 3 | `publish-kiln-vocabulary` | `generation`、`applied` |
| 4 | `resolve-kiln-fault` | `outcome`、`scope`、`generation` |
| 5 | `check-firing-clause-overlaps` | `status`、`violations`、`generation` |
| 6 | `record-kiln-rewrite` | `outcome` |
| 7 | `open-repair-case` | `created` |
| 8 | `resolve-repair-case` | HTTP 409 |
| 9 | `stage-kiln-fault-sheet` | `accepted`、`rejected` |
| 10 | `preview-source-correction` | `cleared_locations` |
| 11 | `publish-kiln-vocabulary` | `generation`、`applied` |
| 12 | `check-firing-clause-overlaps` | `status`、`violations`、`generation` |
| 13 | `resolve-kiln-fault` | `outcome`、`scope`、`generation` |
| 14 | `replay-reading-trace` | `changed`、`outcome` |
| 15 | `resolve-repair-case` | `status`、`report` |
| 16 | `review-reading-trace` | `review_sequence` |

## 北窑旧版回退与抽查簿

`fixtures/north-kiln-spot-check.json` 是独立的 20 步端到端场景，覆盖：东册/西册
各两条与抄本原样收词的导入发布、`restore-publication` 后各册份额复原（东 2、
西 2、抄本 0）、`open-spot-check-book` 开四张双词签（每条上两张，取册 4、
重逢 2）、按签回读册次与判读、交卷幂等重试、换版后 `spot-check-progress`
只计三要素相符的判读（一条换出处后另一条仍抵一次）、配不齐返回 409 与
`plan-spot-check-book` 试排、恢复版本均匀抽条。运行：

```sh
python3 -m service --db state/north-spot-check.sqlite3 demo --scenario fixtures/north-kiln-spot-check.json
```

对应回归见 `tests/test_spotcheck.py`。
