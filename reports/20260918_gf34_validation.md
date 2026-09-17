# GF-34：零 Agent 与长用途定点修复

日期：2026-09-18。基线为 `6bef65c50f21d62ec5fb08a3071ebe5823132773`。交付分支 `codex/group-formation-integration-20260911`。结论：**两个专项有可复现改善，整体稳定性与商用验收仍未通过。** 没有部署、重启服务或修改通用意图模块。

## 改动与边界

1. 零 Agent 执行后既有存储表示为 forbidden/target=None，旧待办完成校验把 None 与 0 直接比较，导致正确提案回滚。现在仅对完整 forbidden/空选择/无推荐/无请求组合提供只读零目标视图；不改提案、草稿表示或 max/clear 关系。
2. 关联业务效果未落实的 `pending_resolution_effect_unfulfilled` 进入已有整批回滚、可审计澄清通道，不再直接抛该类未处理异常。无效 ID、版本、来源与绑定错误不笼统吞掉，不执行合法前缀。
3. 仅原句超过 120 字时，生成前追加少于 100 字的短 evidence / 完整 value 指导。基础 prompt、schema、后端证据长度上限均不变；不截证据、不摘要用途、不剥用途前缀、不增加模型重读。

接入详见 [GF-34 说明](../docs/group-formation-zero-and-long-fields-gf34.md)。HTTP 路径/SQL/卡片结构不变，仍是 legacy、1024 输出上限、3 秒、零重试。typed 提示未修改。源码在每批测评中冻结，历史金标/基线文件不改。

## 1. 专项连续回放：同配置真实模型

新增 [v1](../group_formation_eval/conversations_long_fields_zero_20260918_v1.json) 与收紧状态检查的 [v2](../group_formation_eval/conversations_long_fields_zero_20260918_v2.json)。4 段、8 轮，真实调用重复 2 次，共 16 轮；长用途后改名、长用途+群名、用途中的操作词引用、零 Agent 完成后查询。每段只初始化一次 SQLite，后续消费实际前态。

| 口径 | 旧实现 | 当前候选 |
| --- | ---: | ---: |
| v1 离线正确提案回放 | 6/8 | 8/8 |
| v1 真实模型原始评分 | 0/16 | 15/16 |
| v1 同批补核查询继承状态 | 0/16 | 至多 14/16 |
| **v2 真实模型重新测评** | **0/16，0/8 完整场景** | **16/16，8/8 完整场景** |
| v2 当前实现离线回放 | 未另跑 | 8/8 |

旧版六次长用途首轮均 evidence 超 120 字，随后持久用途/名称仍不正确；两次零目标首轮的模型提案正确，却在执行完成校验中异常，后续查询继续错。当前 v2 的六次长用途与两次零目标首轮均正确持久化，后继轮保持完整字段，无意外创建。

**金标补核不是产品收益：** v1 查询轮只查 query/无待办/无创建，漏检错误用途传播。当前 v1 第二次“操作词引用用途”把“群用途改成：”也写入 value：首轮失败，下一轮原评分却通过。因此保留 v1/报告，v2 仅补上查询轮对上轮明确字段的 stateExpected；输入、初态、动作金标、offlineOutput 不变，两端重新测。新一批 16/16 不代表用途前缀错误已被修复，不能据此增设后台剥前缀规则。

v2 模型调用 16→14 次（旧前态失败使后轮需走模型），已知输出 3297→2513 token；单次最大 360→260 token，均无供应商截断。P95 1620.20→1294.44 ms，仅小样本观测，不是独立时延验收。该集是针对性公开开发集，不是盲测。

## 2. 旧集全量真实对照

模型 `deepseek:deepseek-v4-flash`，双方显式相同 1024/legacy/3 秒/零重试，单进程并发 1，4 组共 225 轮/55 次场景运行。推荐为合成 stub、注册为 Mock，没有真实 IM 或生产名录。基线重新运行，不拿上一轮 174/225 混充本轮对照。

| 数据集 | 基线 | 当前 |
| --- | ---: | ---: |
| 语义边界 | 29/50 | 24/50 |
| 运行回归 | 46/54 | 46/54 |
| 待办恢复 | 16/22 | 19/22 |
| 核心连续集 | 79/99 | 83/99 |
| 合计 | **170/225（75.56%）** | **172/225（76.44%）** |
| 完整成功场景 | 31/55 | 32/55 |
| strict 历史口径 | 169/225 | 171/225 |

**18 轮改善、16 轮退化，净增 2 轮，不能称为无退化或稳定提升。** 旧 225 轮全部不超过 120 字，因此没有触发新的长证据提示；这些短句的基础生成提示/schema 不变。模型随机性、不同实际前态和一次供应商错误都参与波动，不能把旧集交换全归因于本轮代码。

16 条退化完整保存在证据中，集中于：

- `boundary_control_interruption:3/:4/:5 R1`：resume 误 start 新草稿；后续查询继承错误，确认又附加非法单元素 replace。
- `boundary_noncommands:1/:3/:4/:5 R1`：查询人数误 count/exact/null、完成链接无索引、partial/错误待办向后传播。
- `boundary_colloquial_members:1/:3 R2`：单人标量、嵌套人员对象数组；整批拒绝，没有后台包装修正。
- `boundary_count_select:3/:4/:5 R2`：真人目标误 Agent 策略，非法格式导致后续状态污染。
- `core_01:5`：数量 delta 之外多出 refresh；`core_05:1/:2`：方案编号字符串、非法策略 mode；`core_06:3`：供应商错误，无原始输出。

双方意外创建计数为 0，不意味着不存在错误新草稿、未处理成员或误修改。仍是发布阻断项。

| 小解析调用指标 | 基线 | 当前 |
| --- | ---: | ---: |
| 调用 / 有 usage | 172 / 172 | 171 / 170 |
| 已知输入 / 输出 token | 298495 / 21790 | 295867 / 21799 |
| 最大实际输出 token | 250 | 238 |
| 已观测截断 / 截断未知 | 0 / 0 | 0 / 1 |
| 平均 / P95 | 893.98 / 1139.92 ms | 942.68 / 1225.81 ms |

当前存在 1 次 provider_error，费用与截断状态未知，不填成零。未测得旧集时延改善。主回放和部分独立专项短时并行；数字是观测值，不是隔离负载下的 SLA。

## 3. 原复合压力集配对

复用未修改的 10 个冻结压力输入，每例双方各 2 次，按重复轮交换调用顺序，40 次真实调用；1024、10 秒、零重试、只解析编译不保存业务。唯一变化的输入是 216 字用途的局部指令，其余 9 个输入的 prompt/schema 相同。

必要字段评分 **14/20→15/20**，3 改善/2 退化。长用途 **0/2→2/2**，原 210 字 value 两次完整保留，evidence 变为短连续片段；这是本轮直接目标。其他交换为同提示的 pending8 两个重复各一得失、FIRST 首次 start 一次漏报，不能归因于长提示。

人工复核当前 15 个必要字段通过提案，未见上一轮额外“推荐一套”的问题；但这仍非独立语义金标。当前其余失败：pending8 的 set.target/mode 放错，两次 FIRST 漏 start，两次 COMPLEX 改写用途/遗漏正确 start 或草稿。无已观测截断，不能用提高 token 预算替代这些语义/协议问题。

## 4. 离线测试和冻结门禁

- 新增 36 项，全部通过。其中最初 12 项在旧实现 **12 失败**，修正后通过；覆盖 exact0/delta至0、typed/opaque、complete/partial、同值记账、关系隔离、缺失目标不当零、失败整批回滚、HTTP 回执/outbox/幂等，以及长提示长度边界与不修补非法输出。
- 全量同范围：旧 **3545 通过 / 1057 失败**；当前 **3582 通过 / 1056 失败**。无旧通过→失败、无删测试。差 1 是未修改的 30ms 定时测试 `test_wait_retains_receipt_without_reposting_on_timeout` 在基线负载下失败，旧代码孤立复跑通过；不算本轮修复收益。
- GF-32 两个测试修改异常传输期待，仍验证实际业务回滚、不注册、原待办保留，新增空执行审计。篡改 ID/摘要/作用域/revision 的原测试不改。不隐藏 1056 项既有失败，也不把它们全部归因于废弃契约。
- 冻结门禁两端完整 JSON 相同：**201/220**，原有 2 个跳过；`noRegressions=false`、`allSuitesPassed=false`，仍未过门禁。
- 仅对既有导入时动态 epoch 的 pytest 节点名做比较归一，未修改状态或断言。快照导出的 LF 与工作区 CRLF 导致初次 shared-harness 预检拒绝，零真实调用；复制相同语义的精确公共评测器字节后再跑，不修改金标。

## 5. 证据、复现和下一步

[完整脱敏证据](20260918_gf34_evidence_v2.json) 收录双方所有旧集轮次、改善/退化、专项 v1/v2 原始提案与持久状态、实际调用/usage、压力集固定输入/输出、源码 hash、pytest 失败 ID 和门禁。汇总把离线注入的 semantic attempts 与真实 calls 分开，不把离线调用计为模型请求；所有旧报告保持不变。

在隔离 checkout 运行（live 需已授权并私下配置凭据）：

```powershell
python scripts/check_group_formation_regressions.py --output reports/gf34_gate_recheck.json
python -m pytest tests/test_participant_zero_completion_gf34.py tests/test_participant_long_evidence_gf34.py tests/test_participant_pending_quantity_completion_gf33.py tests/test_participant_pending_lifecycle_gf32.py -q
python scripts/run_participant_reviewed_snapshot.py --snapshot-root . --harness-root . --cases group_formation_eval/conversations_long_fields_zero_20260918_v2.json --output reports/gf34_live_recheck.json --snapshot-commit YOUR_COMMIT --live --model deepseek:deepseek-v4-flash --max-output-tokens 1024 --timeout 3 --concurrency 1 --repeat 2
```

下一步优先：首次 start/恢复 resume 的稳定生成、成员/方案 value 类型、完整/部分待办关联、数量与推荐的多余动作。应以固定模型输入重复对照分离随机性，按首错与继承错误分别评测；不再大范围改 prompt 或用后处理改写来抬分。没有独立原始语义金标，rawSemanticAccuracy 仍留空。

本轮仅交付建群三个业务文件、相关测试/新开发集、说明和脱敏证据。未改私有配置、通用意图或其他 checkout，未重启端口服务，未合并主干。GitHub 同步状态以最终提交/远端核验为准，报告本身不声明已部署。
