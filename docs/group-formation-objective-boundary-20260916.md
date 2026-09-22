# GF-31：自然语言决策与客观执行校验

2026-09-22补充：[GF40 R2用途协议](group-formation-initial-topic-gf40.md)将用途value从逐字提取改为模型完整表述，evidence仍校验本轮原文来源；下文“明确提取字段值的逐字来源”对普通显式名字仍适用，但不再要求purpose value也是原文子串。没有语义改写或等义判断，原GF31测评报告和旧测试不回改。当前预算等配置以最新集成说明为准，下文256为GF31当时记录。

状态：开发候选，未通过生产验收。此说明优先于历史“原句保护/删除保护”条款。代码同步不代表运行服务已加载。

## 决策边界

流程：消息与结构化草稿 → LLM 完整提案 → 协议/身份/权限/版本/状态校验 → 原子执行或拒绝。编译器不得用原句判断动作是否“应该发生”；保留 JSON 但用正则否决也属于第二次语义裁决。

移除成员动词白名单、删除否定识别、事实/礼貌问句判断、字段值遮蔽后的授权、数量主体/关系/作用域二次解析、替换方向复判、选择及创建动词识别、原句隐含字段保护。失败待办不再抽取原文中的人名、数量或群名。旧 ParticipantEdit 模型兼容路径也不得重新运行确定性解析并删除或否决字段。

保留 schema、类型/枚举、字符串长度、evidence 是否确实出现于本句、明确提取字段值的逐字来源、当前 ID 绑定与唯一性、同群同发起人、问题与草稿 revision、最新卡片、幂等、硬上限及明确保持约束。replace=[旧,新] 按协议位置执行；delta 按当前可信基数计算；未知基数不得借用上限。同字段矛盾写入整批拒绝，不能利用一个 no-op 吞掉冲突。发起人删除（含旧姓名别名）、已关闭草稿修改及未知引用同时加删仍拒绝。

“不要删除某人”若模型错误地提出合法 remove，编译器不再用语言规则挽救。该轮必须记为模型语义错误，而不是工作流正确。真实 IM 外部动作仍需宿主结构化权限与确认约束；本候选只验证隔离 SQLite 与 Mock 创建，不新增真实 IM 能力。

## 内部协议增量

HTTP 端点与 participant-draft/2 不变，无 SQL 迁移。默认仍 legacy、256 输出 tokens、3 秒、无自动语义重读；不切换通用意图模块，不增加所有消息的额外 LLM 调用。内部操作 schema 同步以下可选枚举，嵌入 Python 的同事需一起升级 parser、compiler、host 和 typed adapter：

| 操作 | 语义 |
| --- | --- |
| set / name、purpose、agentPolicy / keep / null | 显式保持该字段 |
| count / agent、human、total / keep_max / null | 保持该对象上限 |
| count / 对象 / keep_target / null | 保持目标人数 |
| count / 对象 / keep / null | 保持实际/可信基数人数，不从 evidence 猜上限或目标 |
| members / human / keep / null | 保留当前真人，允许另外明确添加；数组 keep 仍为 keep-only |
| members / human / preserve / [人选]或null | 保留所列人或当前全部真人，绝不删除其他人；与数组 keep-only 分开 |
| withdraw_pending / null / null / [当前待办ID] | 撤回精确待办；不得与创建或其他修改混合 |

所有操作仍含 evidence。typed 新增 preserve_field 与 withdraw_pending；quantity 支持 keep_max/keep_target。typed preserve_people 与 keep_only_people 不混用。不能只升级提示词而继续使用旧枚举模型。

兼容说明：count/keep 可带整数断言，但必须等于当前可信基数，不把它写成目标。唯一的全角/半角逗号证据保留无损兼容，不裁剪或语义重写 evidence。Agent 基数未知时 keep（实际人数）会拒绝；若模型要保持配置，须用 keep_max/keep_target，不能依据原句在后端猜测。

示例：

```json
{"route":"related","draft":1,"ask":null,"ops":[
  {"op":"count","target":"agent","mode":"keep_max","value":null,"evidence":"上限不动"},
  {"op":"count","target":"agent","mode":"exact","value":2,"evidence":"目标改为两个"}
]}
```

序列语义按 ops 顺序，不能由后端根据分句重排。支持先改后查；不支持的 query/control 组合、同批选择且重推荐等执行组合仍明确拒绝。count + first/null 按既定共享推荐效果执行一次，两个原始操作都保留审计，不按证据重叠与否决定是否共享。

## 待办与宿主

解析/协议/证据失败保存 `{reason:"unresolved", opaque:true, text, sourceFailureCode}`，不是推断的人选修改。超过输入上限的原句记录 sourceTruncated；不得称已理解全部请求。完整验证但状态冲突的纯数量提案可保存 quantityRequirements，其余复合未知请求保留整句。

pendingAmendments 输入含稳定 id。用户明确撤回时由 LLM 输出 withdraw_pending 或卡片提交当前 ID；confirm/query/新加人不解除 opaque。旧 directionless references 不能根据后续加/删词自动解决。代价是失败后的恢复可能更保守，需要显式撤回后重新提交；不能为了顺滑重建语义规则。

decisionAudit 继续分别保存 proposedOperations、effectiveOperations、noEffectOperationIndices、outcome。编译指标新增 validationPolicy=objective-execution/1、protectedMemberIds、preservedCountValues；保存事务检查明确保持字段与实际前后状态。它们是内部校验元数据，外部调用者不得把其作为越权凭据。

## 非目标与已知限制

- 本轮未取消模型调用前的确定性快速解析、候选草稿筛选和轻量路由；这些不在模型输出后推翻结果。不是“所有消息都调用一次 LLM”的改造。
- 自然语言“必须恰好”的严格推荐人数策略原由规则推断，本轮不再推断；已存 strict 保留，新模型协议尚未完整表达 strict/ordinary 选择，是已知能力缺口。
- Opaque 待办不能自动按相似后续话语消除；需要后续增加模型显式关联/完成提案，而非文本规则。
- 移除错误语义的规则兜底后，模型错误更可能显露为实际草稿错误。必须看真实模型逐轮金标及最终名单，不用离线编译通过率代替语义准确率。
- 不修改冻结金标、旧报告或失败基线来放行；本轮旧断言失败、契约差异、实际回归和未测项需分别披露。最新效果见[真实对照报告](../reports/20260916_semantic_boundary_evaluation.md)。
