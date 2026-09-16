# v4 交付前独立只读核查

核查对象：基线 `02a9500d97a47a04b59dcd92c429017d185f0cb9`，最终业务候选 `94578e1d701a5eab1541bb36d01962d023c6eb6d`。本次仅读取 Git、XML、JSON 与源码，新增本报告；没有改动业务、评分器、金标或运行报告，也没有重跑或代替真实 LLM 评价。

## Pytest 节点核对

逐个解析 [基线 XML](20260916_member_pending_baseline_pytest.xml) 与 [v4 XML](20260916_member_pending_v4_final_pytest.xml) 的 `testcase`，按 `classname::name` 对比，未只比较总体失败数。

| 项目 | 基线 | v4 |
| --- | ---: | ---: |
| 测试节点 | 2651 | 2947 |
| 通过 | 2637 | 2933 |
| 失败 | 14 | 14 |
| errors / skipped | 0 / 0 | 0 / 0 |
| 唯一测试文件/模块 | 78 | 83 |

v4 的 2947 个节点 ID 均唯一。14 个失败节点的完整 ID 集合与基线完全相同，差集为空；没有新增失败节点。

新增五个测试文件共 **296 项，全部通过**：

| 新增文件 | 节点数 |
| --- | ---: |
| `test_participant_member_integrity_corpus.py` | 7 |
| `test_participant_pending_source_boundaries.py` | 178 |
| `test_participant_registration_audit.py` | 17 |
| `test_participant_rejected_membership_safety.py` | 74 |
| `test_participant_rejected_withdrawal_safety.py` | 20 |

细节披露：不加归一化直接比较全部节点字符串时，会出现“新增297、消失1”。多出的这一对来自既有 `test_guard_requires_current_actor_scope_and_live_draft[last_related_at-时间戳]`，参数在收集时使用当前时间，两次运行的时间戳不同；该测试源文件未修改，两次均通过。这不是删除旧测试或额外新增用例。上述“296项”按新增五个文件的实际节点计数，并非抹去差异后计算。

保留的14个失败为：冻结门禁1、手动成员硬上限1、复合语料汇总1、旧数量 clear 作用域4、字段保护4、操作评测汇总2、旧 recommend 冗余期待1。失败仍存在，不标记 xfail、skip 或通过。

## 冻结门禁仍未通过

[v4 门禁](20260916_member_pending_v4_gate.json)与[上一轮门禁](20260916_same_effect_v2_gate.json)已逐字节比较，完全相同；共同 SHA-256 为：

`503c99594210680aafcab5f944e5d9ea51f49ce2db8d5de6cb2e4a366f3c8230`

结果仍为：核心87/99、边界91/93、历史回归27/28；`noRegressions=false`、`allSuitesPassed=false`、`productionReadinessEvidence=false`、`languageAccuracy=null`。边界有两段9轮未支持，未算通过。

字节一致只证明本次未新增该门禁输出差异，**不表示冻结门禁已通过**。门禁中的 `new_or_changed_failure` 相对于其历史冻结基线，不能因本轮输出未变而改写或隐藏。

## 金标与改动范围

新开发语料 `conversations_member_request_integrity_20260916_v1.json` SHA-256：

`07815554fa425401baf4967c32fe0988a240b5e2ae2e41d5bcd7ef0b93ae35fa`

该哈希与 v4 离线报告、总报告登记一致；Git blob 在首次候选 `5da663e8`、最终候选 `94578e1d` 和当前文件三者一致。新集为公开合成开发集，不是盲测。

比较基线与 v4 的完整 `group_formation_eval` Git tree：所有旧条目原样存在，没有旧文件删除、内容修改或重命名；仅新增本轮上述语料。旧冻结金标和基线未改。

`02a9500d..94578e1d` 的已提交差异限定为：建群 `participant_pending.py`、本轮语料、建群对话评测器的出口审计、五个新增测试文件、相关三份文档和 `.gitattributes`。没有通用意图识别或前端改动。当前业务、scripts、tests、group_formation_eval 对最终候选无未提交差异。

结论：本轮源版本、节点数量、失败集合、门禁与金标完整性核对符合证据；可作为候选交付记录。**14项 pytest 失败和冻结门禁不通过仍须披露，不能据此宣称商业验收通过。** 真实 LLM 的逐轮退化、延迟、稳定性由独立 v4 测评报告汇总，本核查不代为背书。
