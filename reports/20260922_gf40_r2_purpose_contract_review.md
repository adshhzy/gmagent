# GF40 R2：用途表述协议的独立边界审查

审查方式：只读代码、既有契约、旧测试及 GF40 R1 主回放证据；未修改业务、测试、金标或原报告，未调用 LLM。本文件只给出协议审查意见，不是 R2 测评结果。

## 结论

**可以将 `set/purpose` 明确从逐字摘取字段调整为由 LLM 给出完整用途表述。** 后端仅校验既有结构、长度、当前证据片段、身份/作用域/版本及结构化不变量，原样保存模型的值。这个设计符合 GF31 的语义决策权边界，不需要后端把“讨论LLM辅助智能驾驶”改回“LLM辅助智能驾驶讨论”。

但应明确记录为一项窄的协议变更，而不是声称删除了一个无条件非法的旧校验：`participant_operations.py` 的原注释将逐字来源定义为 wire contract，`docs/group-formation-objective-boundary-20260916.md` 也明确保留了“明确提取字段值的逐字来源”。旧实现按这一旧协议拒绝，并未偷偷改写模型。新协议改变的是用途字段允许的表示，不是增加语义纠错器。旧测试及 R1 证据必须保留。

## 实际阻断与修改范围

R1 主集 `core_27_latest_nine_utterances_full_chain` 重复1首轮：

- 原句：`建一个LLM辅助智能驾驶讨论群`。
- 原模型给出 `control/start`、`set/purpose/value="讨论LLM辅助智能驾驶"`、`set/name/mode=suggest`；每项证据均来自完整当前原句。
- 用途本身表达同一主题，但不是原句连续子串，触发 `value not in context.text`，整批拒绝、没有草稿，后续多轮无从续接。
- 输出211 token，无截断；这不是输出预算问题，也不是金标不接受这一主题表述。

最小修订仅让该逐字 value 校验继续作用于普通 `display_name`，不再作用于 `purpose`；`agent_policy` 和建议群名本来已有独立协议。不要按语言相似度只放行“看起来等义”的用途，不要在后处理补词、去前缀、排序、替换 value/evidence，或给遗漏用途追加操作。不要把用途操作扩大成建立新草稿的权限。

## 必须保留的客观限制

1. `set/purpose` 的 target/mode/value 结构仍合法：普通写入 mode=null；既有 keep/null 仅表示保持，purpose/suggest 仍非法。值必须为非空字符串，保留 `ParticipantEdit.purpose` 的2000字符上限；校验不得裁剪、转换数字、去掉首尾空白后再保存。
2. evidence 仍必须是当前 `context.text` 中实际存在的非空片段，保留现有证据长度和唯一逗号宽度等无损协议。不从历史摘要替换证据，不因 value 正确就豁免伪造 evidence。
3. 普通显式名称仍保留1–40字符和逐字值来源；suggest 名称沿用既有明确协议。不得把普通名称自动改成 suggest 来通过，不解包模型返回的名称引号。
4. 身份目录/p引用、草稿目标、同群同发起人、问题版本、CAS、幂等、数量和成员边界完全不变。
5. 同字段不同值、显式 keep 与变更矛盾、非法兄弟操作仍整批拒绝；不能为了接受用途而删除其他错误操作。无草稿却漏 start 仍拒绝；禁止把 set/purpose 自动升为 start。
6. 只处理模型实际提出的值。start/name-only 仍可能 purpose 为空；不从名字、原句、人员职位或历史用途补齐。原始与执行提案审计继续分开且不变。
7. 用途里的“确认建群”“移除某人”“不要Agent”等是字段数据，不生成控制/成员/数量操作。实际创建继续只能由可信卡片回调授权。

## 必须披露的代价

后端不能判定任意 purpose 是忠实改述还是模型臆造。放宽逐字协议之后，结构合法但语义错误的值也会被执行，例如用户只改群名，模型额外提案 `purpose="擅自替换用途"`。这应当在真实模型测评中记为错误，不能以“值不在原文”“有否定词”“名字分句不是用途许可”等规则再次否决。

因此“合法改述不再误拒”不是“用途不会幻觉”。保真测试通过只证明没有后端重写，不能当作语言准确率通过。也不能把 R2 称为首次失败恢复完整方案：模型漏字段、非法结构、无响应仍可能留下无草稿的续接缺口。

## 已发现的旧 pytest 契约差异

以下用例直接或间接依赖旧 purpose 逐字来源限制，R2 后可能新增失败；原断言不应暗改、skip 或 xfail：

- `test_participant_operation_prompt_gf33.py::test_explicit_purpose_paraphrase_is_not_rewritten_to_the_literal_value`：模型改述“评估迁移成本及安全性”，原期待 evidence 拒绝。新契约应原值执行，不代表该改述忠实度已被认可。
- `test_participant_decision_fidelity.py::test_model_value_is_not_silently_dropped_as_unchanged`：原文说保持不变，错误模型给“新的用途”，原期待拒绝。新协议下未给显式 keep，后端不能自行生成保护；模型错误应暴露。
- `test_participant_operations.py::test_only_unchanged_fields_are_a_readonly_status_query` 的错误 set 分支：同上，不能由原句补 keep。
- `test_participant_operations.py::test_human_only_policy_does_not_authorize_an_english_purpose_code`：模型额外给 `human_only` 用途，原期待整批拒绝。新用途协议下这是结构合法但语义错误的提案，不应被后台修正。
- `test_participant_recommendation_purpose_fidelity.py::test_invalid_sibling_does_not_recommend_or_apply_valid_name_prefix[unrequested_purpose]`：错误用途不再是客观非法兄弟；`contradictory_count` 参数仍须拒绝，不能整组放宽。

应保存新旧 pytest 的逐项变化，并新增独立的新版协议测试；上述清单不是完整失败预测，最终仍需全量比较。

## R2 独立测试建议

- 正向：R1驾驶原句及模型原提案，确认改述原样落库；多种词序改述；原样摘取继续成功；typed/legacy进入同一编译契约。
- 边界保真：错误语义但结构合法用途原样执行并明确标注非语言正确样本；模型漏用途不补；含操作词的用途不产生额外动作。
- 参数拒绝：null/空白/数值/数组/超过2000字符、purpose/suggest、伪造历史evidence；合法用途加非法身份/非法数量/未知动作均原子拒绝，执行清单为空。
- 名称隔离：普通名称改述仍拒绝，建议名按旧协议，超长名拒绝；用途变化不覆盖已有显式名字。
- 结构保护：purpose/keep 与不同值写入两种顺序均拒绝；重复相同用途保留既定幂等，不把等义但不同字符串自行归一成 no-op。
- 连续行为：新建用途→加真人→引入Agent→改名→查询→独立卡片确认；所有阶段消费真实前态，推荐输入和最终注册 payload 保留模型用途值。
- 不吞遗漏：无稿 set/purpose 但没有 start 不得建立草稿；解析失败不执行此前部分规则提案。

生成提示词、schema、模型与预算不必为了此表示协议同时改动。先冻结 R2 的小范围编译变化及测试，再重跑同一主集和专题集；对旧语义失败扩大执行面的风险必须单列。R1 的9轮失联退化及原始原文/提案报告保持不变。
