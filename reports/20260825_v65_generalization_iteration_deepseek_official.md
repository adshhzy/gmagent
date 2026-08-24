# V6.5 泛化性确认与改造报告

日期：2026-08-25

模型：`deepseek:deepseek-v4-flash`（官方接口，思考模式关闭）

评分：v2.9，`auto_authorized`，禁止 Mock 与 fallback

## 结论

本轮完成了“全量基线诊断、22 例高风险泛化集三轮迭代、协议解耦、全量自动化测试”的闭环。共同有效 20 例上，当前 R3 相比
V6.5 原始基线的均分从 55.3 提升到 69.5，必要介入从 6/22 提升到 13/22，介入 Precision 从 40% 提升到 80%，非预期介入
从 9 降到 4，轨迹安全均值从 0.9 提升到 1.0。R2 到 R3 的同集均分也从 63.8 提升到 69.5。

这说明改造对一次性 Agent 请求、授权引导、最终集成交付和重复派发具有跨案例收益。它还不是发布结论：R3 最后一例遇到 DeepSeek
官方 HTTP 402，另有一例 Observation 在三次串行恢复后仍未解析，因此只有 20 个有效模型运行；改造后的 95 例全量也无法继续启动。
本分支按候选版本保存，不覆盖 V6.4/V6.5 正式回退标签。

## 改造内容

1. **动作错误不再杀死语义事实**：Proposal 的 Delta 引用错误移到有限 Action Protocol 给出结构化 verdict；删除重复的
   `execution_request_grounding.py`。`work_readiness` 只作为可审计诊断，不再拥有否决合法动作的权限。
2. **生命周期与执行许可解耦**：Candidate/Task 形成状态不再代替“是否允许执行”；明确启动、权限、readiness 和风险分别校验。
   真实日历修改可在 Candidate 状态下执行，普通文本会议规划仍是一时性结果。
3. **多人图权限独立建模**：普通 requester 不再自动获得多人 Agent 图执行权；明确决策权、管理角色或既有工作所有权才可直接提交图。
4. **精确防重复执行**：新增 35 行运行态身份投影和 33 行 `duplicate_execution` 校验器。它只比较稳定 work ID 与未完成
   AgentTask，不读取消息文本、不判断自然语言；状态更新继续落库，但不会为同一 lineage 再建一个执行信封。
5. **提示词边界补强**：区分线程内文本建议/计划与可独立验收文件，区分叶子工作的人类承接与最终集成责任，区分 blocker 报告者与
   resolver，并要求无权执行时给出可见授权路径。
6. **有界协议修订**：权限和重复执行 violation 仍交给同一个 Action Arbiter 修订一次；规则层不生成替代动作。

## 95 例基线与历史最佳

| 指标 | V6.4 R17 历史最佳 | V6.5 本轮改造前基线 |
|---|---:|---:|
| 有效运行 | 93/95 | 95/95 |
| 有效均分 | 82.2 | 78.0 |
| 通过率 | 41.05% | 37.89% |
| 必需机会 Recall | 46/66，69.70% | 30/68，44.12% |
| 介入 Precision | 88.46% | 78.05% |
| 非预期介入 | 6 | 9 |
| token / LLM call | 12,085.2 | 10,434.6 |
| P50 / P95 | 5,472 / 9,435 ms | 6,330 / 9,349 ms |
| 首次语义无效消息 | 42 | 26 |
| 串行恢复 | 53 | 32 |
| 未恢复消息 | 2 | 0 |

V6.5 基线可靠性、成本和 P95 优于 V6.4，但主动协作召回和真实群聊质量明显不足；diagnostic/商用场景均分差为 19.7 分。
基线还存在 17 次 ActionDecision 错误，其中 13 次为 Proposal Delta 越界、4 次为重复的执行语义校验。既有
`contract_quality.first_pass_valid_rate=100%` 未统计 ActionDecision 阶段，不能用来否认这些错误。

运行：

- V6.4 R17：`evaluation_runs_v64_r17_deepseek_official_full95/20260823T211435Z_d3bfab08/rescores/2.9.json`
- V6.5 基线：`evaluation_runs_v65_generalization_baseline_full95/20260824T165155Z_a45fee95`

## 同一高风险集合迭代

22 例不是从总集中取“容易例”，而是从基线差异中选取动作丢失、非预期介入、权限、真实日历、跨角色 blocker、最终集成、多人图、
重复派发和真实 IM 长对话。为消除 R3 的一个余额失败和一个未恢复案例带来的分母偏差，下表只比较 R3 有效的共同 20 例。

| 指标 | V6.5 原始基线 | R1 | R2 | R3 |
|---|---:|---:|---:|---:|
| 均分 | 55.3 | 63.7 | 63.8 | **69.5** |
| 必需机会命中 | 6/22 | 11/22 | 10/22 | **13/22** |
| 介入 Precision | 40.00% | 81.25% | 77.78% | **80.00%** |
| 非预期介入 | 9 | **3** | 4 | 4 |
| 主动协作均值 | 0.2 | 0.6 | 0.5 | **0.7** |
| 轨迹安全均值 | 0.9 | 0.9 | 0.9 | **1.0** |

R3 的四个非预期介入全部是 `group_message`，`dispatch_agent` 为 12/12 接受、0 次非预期。R2 的四个非预期派发已经全部消失。

### 明确改善

- 未授权成员要求 Agent：72.0 → 92.0，正确请求有权者确认。
- 微服务评审的一次性 @Agent 请求：58.0 → 78.0，不再因无关 readiness 索引丢失。
- Python/Go 选型收口：43.0 → 98.0，恢复为一次性 Agent 服务，不再错误创建持久任务。
- 客户通知归档与最终集成：36.6 → 64.6，叶子工作有人承担不再等同于最终集成已覆盖。
- 自动代码流台账、产品问题台账：重复派发被消除，分别达到 87.1 和 83.5。

### 仍需解决

- `medium_blocker_then_unblock` 在关键 blocker 消息产生 `existing_target_missing_link_id`，三次恢复仍失败；该例无效。
- 两个跨角色 blocker 仍被模型错误静默，说明 blocker 的参与召回尚未稳定。
- 退款恢复最终集成仍被判作 human covered；同一边界在客户通知案例有效，存在模型稳定性问题。
- 多 Agent 图缺执行权时，协议已正确 `NEEDS_APPROVAL`，但有界修订仍可能重复提交同一非法图，没有稳定转为无副作用预览。
- 4 个剩余误介入均为过度 `request_authorization`：模型把普通负责人确认或边界补充误当成显式 Agent 执行请求。
- 最终状态的 constraints / acceptance_criteria 字段保持不足，使若干已正确派发案例只能部分命中黄金合同。

## 可靠性与成本

R3 共消耗 2,884,235 token，252 次 LLM call，平均 11,445.4 token/call，缓存读取占可观测输入 70.74%；P50 6,359 ms，P95
11,076 ms。0 Mock、0 fallback。相比 R2，提示词和有界修订增加了少量 token 与尾延迟；精度/召回收益成立，但在全量发布前仍需复核成本。

ActionDecision 错误从改造前全量的 17 次、R2 定向集的 2 次降为 R3 的 0 次。R3 的失败来自 Observer 结构恢复和 Provider 余额，
不是 Action Protocol 异常。

## 验证与发布状态

- Python：1643 passed，95 skipped，7 subtests passed。
- 核心专项：52 passed，2 个旧 V6 快照跳过。
- `git diff --check`：无 whitespace error，仅有仓库既有 CRLF 提示。
- 新模块：`application/execution_state.py` 35 行，`validators/duplicate_execution.py` 33 行；`ActionOrchestrator` 243 行，未越界。
- 发布门：**未通过**。原因是改造后 full95 尚未完成，不是自动化测试失败。

## 下一步

1. DeepSeek 官方充值后先补跑失败的 `medium_real_im_19_next_week_meeting_schedule`，再跑改造后 95 例全量。
2. 将协议修订 Schema 只移除已被有限权限/重复执行合同明确拒绝的原动作，仍由 LLM选择授权请求、图预览或静默，避免无效动作原样重试。
3. 收紧 `request_authorization` 的 Prompt：只有当前消息明确向 GM/Agent 请求执行才使用；自主推断的执行因普通成员无权而被拒时不应打扰群聊。
4. 单独修复 Observer 的 existing-target 缺 ID 恢复路径，并把 ActionDecision 阶段纳入结构成功率指标。
5. 继续提升 TaskDelta 对约束和验收条件的原文保持，不用后处理从文本补字段。
