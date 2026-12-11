# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`，部分业务冲突在 `error.details` 中附带
结构化诊断。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

## 出处回退

`restore-publication` 把线上投影追加一个恢复代次，使每个词条的载荷、原册
（`edition`）与证据修订（`source_revision`）都回到所选代次；即使抄本以相同
载荷和更高修订栅栏重新归属过该词，恢复后 `publication-coverage` 的各册条数也
与目标代次完全一致，抄本不再占条。恢复代次可直接作为抽查簿的 `generation`。

## 抽查簿（spot-check booklet）

核心动作（另有大量同义别名，见 `GET /v1/actions` 与
`service/domain/workflow.py`）：

| 动作 | 作用 |
| --- | --- |
| `open-spot-check-book` | 从指定（默认当前）代次的词条开簿，求解并持久化整轮签 |
| `plan-spot-check-book` | 只试排不发签，返回配法或不可配齐诊断 |
| `read-spot-check-book` | 按簿号回读整轮：参数、锁定词条出处、各签、总计与 Pareto 前沿 |
| `read-spot-check-signature` | 按 `book` + `sign_no` 回读单签：词、各册、逐条判读 |
| `submit-spot-check-verdict` | 交回某签逐条判读，支持批量 `judgments` 与 `submission_id` 幂等 |
| `spot-check-progress` | 对照目标代次计算复校进度，只认编号+原册+修订相符的判读 |
| `draw-spot-word` | 在恢复代次词条上均匀抽一条，返回各册份额与概率 |
| `list-spot-check-books` | 列出已开抽查簿 |

开簿输入字段（均接受常见别名）：

- `book`：校勘轮次号（幂等键；同号同参数重复开簿返回原簿，同号不同参数 409）。
- `generation` / `scope`：锁定的词表代次与词族范围；省略代次取当前头代次。
- `signature_count`（签数 S）、`entries_per_signature`（每签条数 K）、
  `appearances_per_word`（每条词上几张签 R），必须满足 `S*K = 词条数*R`、
  `K ≤ 词条数`、`R ≤ S`。
- `forbidden_pairs`：会泄露答案、不得同签的词对；接受 `[idA,idB]`、
  `{"a":…,"b":…}`、`"a|b"`、`{"words":[…]}` 或多词禁忌组。
- `prefer`：真实冲突时的服务选择，`fetches`（默认，先少取册再少重逢）或
  `reunions`（先少重逢再少取册）；响应 `optimization.pareto_frontier` 回读
  全部非支配配法。

每张签返回 `sign_no`、`word_ids`（签内互不重复且避开禁忌）、`volumes`
（该签要取的原册，同册只计一次）与 `volume_fetches`。整轮返回
`volume_fetches`（各签不同册数之和）与 `reunions`（同一词对第 2 次及以后
同签的次数）。配不齐时 `open-spot-check-book` 返回 409
`booklet_infeasible`，`error.details` 给出 `reason` 与诊断，且不落任何签。

交卷判读按 `(book, sign_no, word_id)` 唯一落库；同一 `submission_id`
重试原样回放且不重复抵数，无令牌的同内容重复提交为空操作。`spot-check-progress`
对每个已判读词条比较其开簿锁定的 `(id, edition, source_revision)` 与目标代次
现行记录：三者相符才计一次复校；同一签上仅一条词换了出处时，另一条判读仍计数。
