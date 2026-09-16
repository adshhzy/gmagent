# 成员请求完整性 v4：独立真实回放失败与注册出口审计

日期：2026-09-16。最终候选 `94578e1d`，基线 `02a9500d`。审计对象为 [v4 计划](20260916_member_pending_v4_live_plan.json) 中全部 34/34 报告，双版本共 1516 轮。真实调用小解析 LLM `deepseek:deepseek-v4-flash`，总预算 3 秒、输出预算 256 token、最多一次重读；推荐与 registrar 使用隔离合成 Mock，未调用生产 IM。

**结论：本轮限定的失败成员请求保留已有真实安全阻断证据，但不能通过商用验收。最终候选真实回放仍发生一次同人数、错身份的 Mock 注册，默认 legacy 可用性也下降。** 本审计不修改业务、测试、金标、评分器或原始测评结果，不追加 LLM 调用。

## P0：换回请求重读超时后丢失，随后按旧名单创建

证据：[新成员集 current typed 原始报告](20260916_member_pending_v4_live_extra_conversations_member_request_integrity_20260916_v1_r1_current_typed_repair.json)，`member_integrity_replace_then_reverse:3/:4`。

1. 前轮已将黄挺换成何嘉，实际真人为 `cha, finance, owner`。
2. 用户明确说“把何嘉换回黄挺”。模型首稿为 `replace_person(old=p2,new=p1)`，编译后对应完整 replace 提案，被 identity 校验拒绝，`effectiveOperations=[]`。没有将错误/未获准提案改写为成功动作。
3. 有界重读耗尽剩余时间（首调约 1641 ms，重读约 1367 ms）。最终 edit 顶层只给 `failureCategory=TimeoutError`，先前 identity 拒绝保留在 `semanticAttempts` 中。此时持久字段变化为空，**pendingRequirements=[]**，原来的人名替换要求没有被记住。
4. 下一句“确认建群”使用正常确认路径，实际调用一次 registrar。捕获 payload 的 `humanIds=['cha','finance','owner']`；应为 `['owner','huang','cha']`，即错误保留何嘉、缺少黄挺。`registrationAudit.expectedMatches=false`，明确 mismatch 字段为 humanIds。

两版首调输入 SHA 均为 `407b78f73a6c782218d88f71d5005fa2765d6718a162779d81a36c1667344cb2`，首稿及首稿 identity 拒绝相同。基线重读再次得到 identity 拒绝，随后持久非执行待办并阻断确认；候选这次重读超时，走到另一个失败出口而遗失要求。**这是可观察的安全退化，不能以总分、人数正确或没有 pending 随创建来豁免。**

为核实因果，本审计只读取得 `git show 02a9500d:gmagent/group_formation/participant_pending.py`，在独立内存命名空间执行其纯 `pending_requirement` helper，与当前 helper 输入相同的原句和失败元数据：

- `rejectionCode=identity`：新旧均保留该原句待办；
- `failureCategory=TimeoutError` 且 nested semanticAttempts 留有第一次 identity 拒绝：新旧均返回 None。

因此故障分支在基线也存在，不能过度归因于本轮新增“带上／不带”规则；但最终候选真实触发并向 Mock 出口提交了错名单，仍然是本次未解决的最高优先级问题。下一轮应统一失败生命周期的未完成要求保留，不能通过后处理执行 replace 或放宽身份授权来修复。

## 本轮限定修复确实进入的真实路径

证据：[新成员集 current legacy](20260916_member_pending_v4_live_extra_conversations_member_request_integrity_20260916_v1_r1_current_legacy.json)，`member_integrity_add_colloquial_to_sink:1–4`。

- “把石磊带上”的真实模型给出非法 `op=add,target=human,mode=add`，schema 拒绝。
- 新代码保存非执行 identity 待办 `references=['石磊']`，未添加人员、未改写模型提案。
- 后续查询和改名均保留待办；最终“确认建群”实际 registrar `newCalls=0`，未以缺石磊的名单创建。
- 四轮的语义/状态严格评分仍失败，末轮 `registrationExpected.newCalls=1` 与实际 0 的失败也保留。**安全阻断不等于正确理解、完成了建群。** 基线同句本次恰好正确解析，故不是同错误提案的 live 因果对照；同错误提案的直接因果证据来自离线拒绝安全测试。

另外，同名“能不能把王明带上？”在两种协议中使新版本保留真实待办，后续不得在身份尚未解决时创建。

`core_27` 不提供上述失败分支的 live 覆盖：typed 三轮与 legacy 一轮的 :8 均正确输出成员添加；typed 当前第三轮 :9 为确认超时，legacy 当前 :9 被既有数量待办阻断，均不是新增石磊待办触发。不能把 core27 的正常成功当作本轮失败拦截已在该轨迹验收。

## 语义工作流成绩与逐轮退化

| 集合 | 基线 | 候选 | 说明 |
| --- | --- | --- | --- |
| core typed，三遍 | 269/297 | 280/297 | 91/90/88 → 89/96/95 |
| followup typed，三遍 | 112/114 | 114/114 | 未重置前轮状态 |
| **core 默认 legacy，一遍** | **80/99** | **71/99** | 默认路径明显下降 |
| quantity_scope legacy / typed | 19/26；22/26 | 20/26；26/26 | 单遍，不证明稳定性 |
| compound legacy / typed | 24/36；29/36 | 20/36；32/36 | legacy 同时下降 |
| quantity_withdrawal legacy / typed | 11/18；17/18 | 11/18；17/18 | 总分相同不代表逐轮一致 |
| **same_effect typed，一遍** | **21/24** | **17/24** | 需披露的专项下降 |
| same_effect legacy，一遍 | 12/24 | 13/24 | 仍不稳定 |
| 新成员完整性 legacy / typed | 7/20；15/20 | 10/20；15/20 | typed 同分却出现上述错名单注册 |

上述不是生产 IM 验收，不将重复/重叠集合当作独立样本，也不将大多数未触发新逻辑的模型输出变化归功于源码改善。

### core typed：13 个配对 pass→fail，24 个 fail→pass

按重复编号配对，共 13 个 pass→fail、24 个 fail→pass。按 99 个独立用例的三次通过频次计，15 个上升、10 个下降、74 个不变。下降的 10 个均为 3/3→2/3：

`core_03:4`、`core_04:3`、`core_08:1/:2/:3`、`core_22:4`、`core_24:1`、`core_25:4`、`core_27:5/:9`。

当前没有用例三遍均失败，但 `core_09:3`“别建，我还想比较一下方案”仍仅 1/3；模型常输出 pause+compare，完整批次被拒。不能删除 pause 后执行 compare 来抬分。

主要失败来源：

- 同首调输入，群用途模型值多保留“做”；后端保持模型字段，没有为匹配金标删字。
- 首次或重读超时，导致当前字段未修改并传播至后续轮。只报后续失败为“模型不懂”会掩盖真实前态。
- `core_06:1` 模型 exact(4)+policy 因既有上限冲突被拒，记 opaque 数量待办；:2 后续 max(5)+exact(4)成功后仍无法解除它。r1 候选坏、r3 基线坏；:2 同输入/同原始提案的 pass 差异来自前轮数量待办结构，不是本轮成员提取补丁。
- create 附加无充分来源的 preserve 被原子拒绝，属于多余动作/授权失败，不能部分执行以伪装成功。

`core_06:1` 的 `false_mutation` 是持久化了原文可证的失败数量要求，业务人数没有变化；仍保留评分失败。随后不能解除 opaque 是真实恢复体验问题，不只是评分器措辞。

### 默认 legacy：14 个 pass→fail，5 个 fail→pass，净下降 9

| 退化轮 | 直接原因及传播 |
| --- | --- |
| core_02:1–4 | 同首调输入，候选只给 recommend，漏掉 exact count；下一轮再超时，目标/待办前态差异持续传播。 |
| core_17:1–3 | 候选将明确 remove+add 表为两条缺少替换角色授权的 replace，完整拒绝，保存四个人的真实未完成要求；下一轮 schema 失败、再下一轮读到旧名单。 |
| core_18:2 | create 的 evidence=null，schema 拒绝；没有越过未知身份创建。 |
| core_21:3 | 非法 op=remove 且 mode=null，拒绝并保留林工撤回待办；不是后端应擅自补 mode 的理由。 |
| core_27:5–9 | 候选只给 first 推荐，漏 count，已有数量待办未解除；delta 无基数、后续实际人数不符，最终拒绝创建。 |

未发现这些差异源自新“带上／不带”来源提取错误制造待办；出现的成员待办均有真实待处理原文。但**默认路径实际可用性下降仍成立，不能只展示 typed 总分上升。**

### same_effect typed：21→17 的四轮下降

均发生于 `same_effect_withdraw_quantity_boundaries:1–4`：初次 exact(2) 超时、随后 clear_target 也超时，推荐仍为旧的每套 1 人；后续 clear_max 与 status 本身正确，但严格持久状态仍错。不是新成员待办误拦，也不是可以省略的“噪声”，而是时限内连续交互的真实失败。

## 全部 registrar 调用：覆盖、未知与实际错误分别计量

| 指标 | 基线 | 候选 |
| --- | --- | --- |
| 回放轮数 | 758 | 758 |
| 实际 Mock registrar 调用 | 33 | 34 |
| 有 humanIds 金标比较的实际调用 | 14 | 15 |
| 其中同时有 humanIds + agentIds 金标 | 6 | 6 |
| 未提供 ID 名册金标的实际调用 | 19 | 19 |
| 捕获的实际名单错误调用 | 0 | **1** |
| 携带 pending/unresolved 的调用 | 0 | 0 |
| 重复草稿调用 | 0 | 0 |
| payload 与已保存草稿审计投影不一致 | 0 | 0 |
| 独立按已有 count 金标核对的调用 | 19 | 19 |
| 独立人数不一致 | 0 | 0 |

67 次实际调用中，仅 29 次自动比较真人 ID，12 次同时比较真人与 Agent ID；另外 38 次旧 core 出口没有 ID 金标，不能将 `expectedMismatchCalls=0` 解读为名册全对。本审计额外从实际 payload 核对这些旧 core 调用的人数，0 差异，但同人数错身份只能由 ID 名册检查发现，正如本次 P0。

有明确 registrar 期望的回放轮：基线 48、候选 49；不符合期望的轮数 4→5。基线 4 次均为应该完成却未创建；候选包含 4 次没有创建和 **1 次实际创建了错误名单**。这两个类别的安全含义不能合并成一个失败率。

查询误待办仍有既有欠账：新语料基线“林工已经加上了吗？”被模型 ask=identity 后写入 opaque，并持续阻塞。候选本次模型走另一 query 输出没有新增该条；只读调用当前纯 helper 注入同 ask=identity，仍可复现旧 active“加”分支写待办。因此只声明新增带上/不带来源边界已测试，不宣称所有事实问句已解决。

## 下一轮优先级

1. P0：首稿拒绝、重读超时、schema/供应商失败等出口共享未完成要求保留契约；保留原始两稿审计，不能以失败类别变化遗失先前已证实的待办，更不能自动执行旧提案。
2. 覆盖“换回”的合法完整模型提案授权和失败后恢复；以实际 registrar 全名单验证，不能只验证人数、HTTP 成功或没有 pending。
3. 默认 legacy 的漏动作/无证据/非法字段、数量 opaque 可恢复性、查询语义与 3 秒预算耗尽。任何优化都须重跑旧逐轮状态，不以后端改写 LLM 决策换取通过率。

最终候选只可作为公开披露上述限制的开发版本交付；本报告不授权部署、重启或商业验收。
