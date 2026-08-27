# V6.9.4 输出压缩实验与 DeepSeek 门禁报告

日期：2026-08-28

模型：DeepSeek 官方 `deepseek-v4-flash`，关闭思考模式

基线：V6.9.2 可读稀疏 Semantic + V6.9 可读稀疏 Action
结论：**没有候选通过发布门禁；生产默认保持 V6.9。**

## 1. 目标与硬约束

本轮目标是让平均输出 Token 再出现一次较大下降，同时不降低任务识别、必需协作召回、介入精度、结构化可靠性和长尾时延。
实验只允许修改 Provider Wire；V6.5 领域合同、状态投影、动作校验、任务形成和执行编译器不得改变。Codec 只能解码枚举或补回唯一的
机械默认值，不能理解自然语言或改写 LLM 动作。

真实门禁固定使用以下 4 个高信息密度样本，以便与 V6.9.2 Full95 历史结果逐例对齐：

- `easy_implicit_research_agent_suggestion`
- `generated_extreme_02_deadline_conflict`
- `hard_production_chat_refund_recovery_and_notice`
- `medium_production_chat_two_tasks_one_breath`

四例覆盖隐式 Agent 建议、期限冲突、长群聊退款恢复和同句双任务。任一候选出现无效运行、明显过度介入、请求数膨胀或总成本上升，即停止
扩大到 Full95，避免为已失败方案继续消耗真实 Token。

## 2. 基线

V6.9.2 在同四例的历史固定输出为：4/4 有效、均分 79.25、必需机会 3/4、介入精度 4/5（80%）；60 次 Provider 请求，
输入 473,773、输出 19,696、总计 493,469 Token；缓存命中 86.81%，P50/P95 为 3,666/8,364ms，无 Provider 重试，
有 2 条首轮消息经严格串行恢复。

## 3. 六个真实候选

| 候选 | 有效 | 均分 | 必需机会 | 介入精度 | 意外介入 | 请求 | 输入 Token | 输出 Token | P50 / P95 ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| V6.9.2 基线 | 4/4 | 79.25 | 3/4 | 80.0% | 1 | 60 | 473,773 | 19,696 | 3,666 / 8,364 |
| 不透明枚举短值 | 2/4 | 86.9* | 3/3* | 100%* | 0* | 56 | 445,174 | 19,092 | 3,610 / 15,615 |
| 可读枚举短值 | 4/4 | 73.8 | 3/4 | 100% | 0 | 64 | 522,541 | 21,105 | 4,931 / 15,958 |
| Semantic+Action 默认省略、非 strict | 4/4 | 75.9 | 4/4 | 66.7% | 2 | 67 | 547,079 | 17,075 | 4,327 / 29,159 |
| 仅 Semantic 默认省略、非 strict | 4/4 | 74.4 | 4/4 | 80.0% | 1 | 69 | 575,194 | 19,351 | 4,894 / 11,858 |
| 仅 Action 默认省略、非 strict | 4/4 | 75.0 | 2/4 | 50.0% | 3 | 61 | 477,035 | 18,830 | 6,678 / 25,965 |
| 仅 Action 审计摘要置空、strict | 4/4 | 79.2 | 3/4 | 66.7% | 2 | 63 | 500,853 | 19,800 | 4,130 / 15,774 |

`*` 不透明枚举只有两个有效运行，分数和协作指标不能与完整四例直接比较。另有一次未加载安全分支 `.env` 的配置失败和一次 DeepSeek
拒绝 optional strict Schema 的 HTTP 400 探针；两者均未产生有效模型输出，不计入上表。

### 3.1 枚举值压缩为什么失败

V6.9.2 Full95 中待压缩非结构枚举出现 5,305 次；按 JSON 字符估算，相关值可减少 77.5%。但不透明短值让模型把 `task_kind` 的
`research/calendar_change` 代码写进 `semantic_kind`，造成 unresolved；恢复可读短值后结构有效，却因分类和 Action 调用分布改变，输出反而
增加 7.15%、均分下降 5.43 分。字段值与字段名一样是模型的语义锚点，确定性 Codec 无损并不等于模型行为无损。

### 3.2 默认值省略为什么失败

代表对象离线 JSON 字符可减少约 26%，但 DeepSeek strict named-tool 明确要求每个对象的 `required` 与 `properties` 完全一致，optional
Schema 在请求侧直接返回 400。关闭 Provider strict 后，named tool 仍能给出 JSON，本地完整校验也能最终恢复到 4/4 有效；然而首轮有效率下降、
重试和串行恢复增加，并改变了 Semantic 到 Action 的调用分布。最激进的双端候选输出下降 13.31%，但输入增加 15.47%、请求增加 11.67%、
P95 增至 29.2 秒，且新增两次过度群回复，商业净收益为负。

### 3.3 删除自由审计句为什么失败

`basis_summary` 在 V6.9.2 的 318 次真实 Action 调用中合计约 16,995 字符，运行代码不根据这段文本选动作。因此最后一个候选保持 strict，
让模型固定输出 `null`，再从 `basis/human_coverage/silence_risk/interruption_cost` 生成确定性审计摘要。领域数据仍完整，但真实输出没有下降：
额外 Action/修订调用把节省全部吃掉，最终输出 +0.53%、输入 +5.72%。同时出现未被要求的竞品价格抢答和退款通知同步，介入精度降至 66.7%。
这说明该短句虽不是运行时控制字段，却是有用的模型 deliberation scratchpad；强行移除会降低动作判断质量。

## 4. 架构结果

失败路径已从工作树清理，没有保留不透明枚举、optional Semantic、非 strict Provider 开关或自然语言清洗规则。保留的实验面很小：

- `action_audit_wire_v694.py`：严格 Schema 下把 Action 审计自由文本置空，并做唯一的结构化审计投影；不解析自然语言、不改动作。
- `wire_json.py`：合并 V6.9.3 原有重复 JSON 加载/错误封装逻辑。
- `GM_AGENT_ACTION_WIRE_VERSION=6.9.4`：仅用于重现实验；Semantic 不接受 V6.9.4，未知版本安全回到 V6.9。
- 生产默认仍是 `GM_AGENT_SEMANTIC_WIRE_VERSION=6.9`、`GM_AGENT_ACTION_WIRE_VERSION=6.9`。

最终实验模块分别为 32 行和 34 行；Action Arbiter 为 193 行，仍低于 210 行架构上限，没有新增领域规则或后处理决策权。
完整本地回归为 `1737 passed, 95 skipped, 7 subtests passed`。

## 5. 发布决定与下一步

本轮不跑 Full95：4 例早期门禁已证明所有大压缩候选至少违反一项硬指标，扩大样本只会提高成本而不会改变发布结论。V6.9.4 保留为可复现实验，
不进入默认主线。

下一步若仍要求“大幅”下降，不应继续手工压 JSON：

1. 优先在 Provider 侧寻找同时支持 strict 与 optional property 的能力；没有该能力时，省略默认字段必然要在结构可靠性和输出长度之间交换。
2. 对 `basis_summary` 只做温和长度门禁（例如 P95 截断前先 A/B 32–64 字），不能删除其 deliberation 作用。
3. 若要超过约 5% 的安全输出下降，应训练或蒸馏专用小模型使用紧凑合同，再用 Full95 校准；通用模型零样本短码不是无损传输。
4. 继续以“cache miss 输入 + 10×输出”的实际计费代理、请求数、P95、必需召回和介入精度共同作为发布门禁，不能只看输出 Token。

## 6. 原始运行

- 基线：`evaluation_runs/20260827T064248Z_0c9899c6`
- 不透明枚举：`evaluation_runs_v694_enum_smoke4_real/20260827T162231Z_8853e212`
- 可读枚举：`evaluation_runs_v694_readable_enum_smoke4/20260827T163203Z_e10e7a3a`
- 双端默认省略：`evaluation_runs_v694_defaults_nonstrict_smoke4/20260827T165347Z_f5eccfe7`
- Semantic 默认省略：`evaluation_runs_v694_semantic_defaults_smoke4/20260827T165915Z_f7bdf95f`
- Action 默认省略：`evaluation_runs_v694_action_defaults_smoke4/20260827T170309Z_eef9c83b`
- strict Action 审计：`evaluation_runs_v694_action_audit_strict_smoke4/20260827T171518Z_4fa90321`
