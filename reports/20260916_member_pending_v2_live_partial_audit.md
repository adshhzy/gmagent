# 成员请求完整性 v2：中断真实回放的独立审计

日期：2026-09-16。候选业务提交 `5da663e8`，基线 `02a9500d`。本文件只描述 `20260916_member_pending_v2_live` 已保存的中间证据，不是下一候选的验收报告。

## 范围与限制

计划 34 个 job，当前保存序号 1–9 的 9 份报告；事件日志保存序号 1–8。调度中止时正在执行的第 9 个子任务保留了最终报告。候选尚缺 core 第三轮、默认 legacy、其他专项及新增完整性语料的真实结果。**矩阵未完成，不可用部分合计宣称准确率改善或 P0 已通过真实验证。**

调用真实小解析 LLM，配置 `deepseek:deepseek-v4-flash`、3 秒总时限、256 输出 token、至多一次有界重读；人员名录、推荐器及最终 registrar 均为合成/Mock。没有生产 IM 邀请。

本审计未修改业务、金标、评分器或已生成原始报告，未追加 LLM 调用。原始文件名由 [运行计划](20260916_member_pending_v2_live_plan.json) 给出。

## 已保存结果（全部 typed_repair）

| 序号 | 集合 / 重复 | 版本 | 通过轮次 | 完成轨迹 | registrar 调用 |
| --- | --- | --- | --- | --- | --- |
| 1 | core / 1 | baseline | 98/99 | 26/27 | 6 |
| 2 | core / 1 | current | 91/99 | 23/27 | 6 |
| 3 | followup / 1 | current | 38/38 | 8/8 | 3 |
| 4 | followup / 1 | baseline | 35/38 | 6/8 | 3 |
| 5 | core / 2 | current | 94/99 | 23/27 | 6 |
| 6 | core / 2 | baseline | 93/99 | 23/27 | 5 |
| 7 | followup / 2 | baseline | 38/38 | 8/8 | 3 |
| 8 | followup / 2 | current | 38/38 | 8/8 | 3 |
| 9 | core / 3 | baseline | 94/99 | 23/27 | 5 |

只比较已配对的前两轮 core：基线 191/198，候选 185/198。候选并未在这部分语义工作流成绩上改善。followup 前两轮基线 73/76、候选 76/76。集合重叠、重复与源请求的传播失败不能当成独立新样本。

## 首轮 98 → 91 的具体原因

不能用“模型随机”替代逐轮分析：共 7 个 pass→fail，分为三个首败来源、后续状态传播；另有一项新旧共同失败。

1. `core_02_spoken_count_and_roster_changes:1`，“给一些三个Agent的方案”。两版首调输入 SHA 同为 `244cecff309d0d5907d813c9adf2561dc6d21b5ca9bf82fad8503d34bc37e7b3`。基线模型为 exact(3)+more；候选模型额外给出 `agent_policy=requested`，完整批次被拒后重读超时（首调 1906 ms，第二调剩余约 1087 ms）。持久目标仍是 2，未记录这句未完成的数量要求。
2. 随后的 `core_02:2` 在真实前态 2 上执行 delta(+1)，得到 3；金标轨迹原本已设为 3，预期本轮 +1 触碰上限并留下待办。因此 :2 的 `false_mutation` 不是多加了错误人员，而是上轮失败导致数量基数不同。本轮修改对实际前态合法，但整个用户工作流仍失败，不能记作通过。:3、:4 操作正确，但继续缺少金标预期的数量待办，形成另外两次状态失败。这条四轮失败链没有“本轮新增成员待办”参与。
3. `core_13_total_human_agent_limits_are_distinct:2`，“真人保持三位，Agent要两个”。两版首调输入 SHA 同为 `cc633ee87f573bbe67a9a3f8e40882445393bb9a096c1b6d4309246435e745c7`。候选首调约 3020 ms 超时、没有可用提案，目标未设置；下一轮 :3 合法修改总上限，但仍缺目标，产生两轮失败。未知 token 用量仍为未知，不按零计。
4. `core_18_unknown_name_not_silently_invited:2`，“就这样建群吧”。两版输入 SHA 同为 `5f5c14d6e7bcfc3ceacf9745828f18b83056fef70f1378bc98f8622a549113ad`。基线模型提出 create，候选模型给出 ambiguous/evidence。两者实际都没有越过未知人员校验，均保持 needs_input、未创建；候选是语义路由失误，不是错误创建。
5. 共同失败 `core_09_delta_from_selected_team:3`，“别建，我还想比较一下方案”：模型将“别建”表示为 pause，与 compare 成完整批次后被 control 授权校验拒绝；候选重读超时。安全拒绝不能算正确理解了查询，也不能删掉 pause 来执行剩下的 compare。

以上能够说明直接差异来源是提案内容/时限/前轮状态，而不是从本轮待办补丁推导出的字段改写；不能反过来据此豁免真实响应失败。

## 第二轮候选的其他失败

- `core_06:1` 的 exact(4)+agent_policy 完整提案触碰旧明确上限，原子拒绝并保存 quantity opaque 待办。评分器记 `false_mutation`，但没有修改业务人数；这是明确未完成请求的阻断元数据。仍保持原评分失败，不修改金标或放宽评分。
- `core_06:2` 随后完整提出 max(5)+exact(4)，目标和上限成功更新，上一条 opaque 却不能被字段范围解除，造成真实的持续阻塞。该机制在基线已存在；这不是新增成员待办本身，但仍是产品欠账。
- `core_24:3` 数量调整超时，真实目标保持旧值。
- `core_25:4`，“按刚才加了何嘉的新名单建群”：模型多输出一次 add(何嘉)+create，名册按既定幂等不重复添加，实际创建名册与金标人数一致；operation/over-edit 失败仍保留，不能将工作流结果安全等同提案准确。

## registrar 实际调用与 P0

9 份报告共 **40 次真实 Mock registrar 调用**。直接检查每次捕获的 payload/projection：

- 0 次携带 `pendingRequirements` 或 `unresolved`；
- 0 次重复调用同一草稿；
- 0 次与对应持久草稿的审计投影不一致、0 次找不到持久草稿；
- 独立按 payload 人数与所在轮显式 `stateExpected.humanCount/agentCount` 比较，0 次人数不一致。

五次完成的 `core_27:9`（基线三轮、候选两轮）实际 sink 真人 ID 均为 `cha, owner, shilei`，Agent 数为 4；石磊实际在传入 registrar 的名单中，不是只从响应文本推断。

**这些 core27 运行均由模型在 :8 正确生成添加石磊的提案。本部分尚未在真实 LLM 中触发“添加失败→必须保存新待办→拒绝缺人创建”的目标分支。**不能把它们当作失败拦截机制的 live 验收，也不能据此保证默认 legacy 不再复现 P0。离线固定错误提案的安全测试与本部分真实成功路径应分别报告。

审计覆盖还有一项重要限制：旧 core 建群轮的金标经常只给 humanCount/agentCount/createdGroups；新的通用 registration 比较字段只含 humanIds/agentIds/name/purpose/pendingCount。因此这些 core 调用的 `expectedComparisonMeasured=false`，`expectedMismatchCalls=0` 不表示每个 ID 已自动逐项符合金标。本审计额外核对了实际人数与 core27 的明确人员要求，但没有假称所有旧用例都已有完整注册名册金标。新语料的显式 `registrationExpected` 仍待后续完整矩阵验证。

## 后续与验收判断

本批作为中间证据保留，不发布商业可用结论。下一候选需完整跑新的配对矩阵，特别覆盖默认 legacy、明确移除失败、后置“不带”请求、拒绝后的确认与最终 registrar 名册。

新增 pending 的安全价值是“失败仍记住且拒绝错误创建”，不是让错误模型变为正确，也不应成为永远无法解除的误阻塞。查询/条件/转述不得造待办；复杂余项不可因处理了一个人而消失；明确撤回只能解除其指定范围。候选的语义准确、拒绝保真、待办可恢复及 sink 实际名单正确必须分别评价。
