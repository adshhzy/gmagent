# GF40 R2 独立测试结果复核（只读）

范围：读取 R1/R2 JUnit、两个逐项比较报告、R2 差异及对应测试源码。未运行 LLM、未修改业务、旧测试、金标或 R1 报告。本报告不把协议保真测试当成模型理解正确率。

## 一、数量与逐项差异已核对

来源：`20260922_gf40_r2_full_pytest.xml`、`20260922_gf40_r1_r2_pytest_comparison.json`、`20260922_gf40_baseline_r2_pytest_comparison.json`，并与原 R1 `20260922_gf40_agent_original_pytest_comparison_v1.json` 交叉核对。

| 检查 | 结果 |
| --- | --- |
| R2 全量 | 5176 项 = 5075 项旧测试 + 101 项本轮新测试；3770 通过、1406 失败 |
| 本轮 101 项 | 全部通过，无 skip/error：initial_topic 27、initial_topic_host 17、initial_topic_corpus 29、purpose_value_contract 28 |
| R1→R2 | 5148 项共同测试，6 项 pass→fail，无其他状态翻转；另新增28项通过 |
| 基线→R2 | 5075 项共同测试，305 项 pass→fail，无 fail→pass；另新增101项通过 |
| R1 原有 300 项新增失败 | 300 项全部仍失败，未通过迁移或豁免隐藏；其中299条比较报告失败文本完全相同，剩1条仅 Python 对象内存地址不同，仍为初稿未生成的 `assert None is not None` |

R1 全量中的 timing 用例曾通过，基线与 R2 都失败，所以 R1→R2 为“5个协议差异 + 1个计时失败”，而基线→R2 只比原300多5项。不得把计时重新失败说成用途代码造成，也不得重跑后覆盖这次原始失败。

## 二、6 项变化与预先审查吻合

5 个用途协议差异正是 `20260922_gf40_r2_purpose_contract_review.md` 在修改前指出的项目：

| 旧用例 | 注入提案与原断言 | R2 中应如何解释 |
| --- | --- | --- |
| `test_participant_decision_fidelity::test_model_value_is_not_silently_dropped_as_unchanged` | 用户“用途保持不变”，错误模型给新的用途；旧期待 clarify | 未给结构化 keep，R2 原样接受错误用途，是暴露的模型错误，不是正确理解 |
| `test_participant_operation_prompt_gf33::test_explicit_purpose_paraphrase_is_not_rewritten_to_the_literal_value` | 给“评估迁移成本及安全性”改述，旧期待 evidence 拒绝 | 用途允许模型表述后返回 edit；保留值而非改为原文，不以本例证明改述语义一定无损 |
| `test_participant_operations::test_human_only_policy_does_not_authorize_an_english_purpose_code` | 只要真人，却附加 purpose=`human_only`；旧期待整批拒绝 | 不再把用途非逐字当协议非法，错误附加用途可写入，须记语义风险 |
| `test_participant_operations::test_only_unchanged_fields_are_a_readonly_status_query` | 保持用途的原句配错误 set/purpose；旧期待 clarify | 与第一项相同，不能从原句自动生成 keep 或静默丢掉用途操作 |
| `test_participant_recommendation_purpose_fidelity::test_invalid_sibling_does_not_recommend_or_apply_valid_name_prefix[unrequested_purpose]` | 改名/Agent数量时，额外给“擅自替换用途”；旧期待整批拒绝 | 新协议下这一用途不再是客观非法兄弟，可能连同合法名称/数量写入并影响推荐；不是原子性检查失效 |

第6项是 `test_group_formation_im_client::test_wait_retains_receipt_without_reposting_on_timeout`，实际 `[]`、期待 `['GET']` 的既有短时限失败。

已检查上述5项所在的四个旧测试文件，`git diff --name-only` 为空；原断言没有被更改、skip 或 xfail。`contradictory_count` 等仍客观非法的兄弟参数不在新增失败名单里。

## 三、新测试验证了什么，未验证什么

28项新增用途协议测试覆盖改述原样落库与卡片 payload、错误但结构合法用途保真、首尾空白及字符串 `null` 不被改写、漏用途不补、冲突写入、非法类型/空白/超过2000字符、伪造 evidence、非法身份/显式名字兄弟、名称1–40字符边界等。原44项首次/host与29项数据集测试仍通过。

业务 diff 仅将逐字 value 检查限制为非 suggest 的显式名称：purpose 的当前轮 evidence 校验仍在前面执行，值结构/长度、身份绑定、同字段冲突、原子性和卡片实际创建门禁未被改动；没有 prompt 或模型输出字段替换。

但是新测试中的“筹备舞蹈训练”面对驾驶讨论原句仍成功保存，正是在有意证明**模型决定不被后端重判**。它不能作为产品语义成功样本。原300项夹具/离线路径差异仍遮蔽部分下游覆盖；101项绿不能推出全部旧业务无退化。冻结门禁报告仍 `noRegressions=false`、`allSuitesPassed=false`。

## 四、R2 主真实回放完成后必须单列的用途风险

1. **首次错误主题落库**：不只看用途非空/包含某关键词；核对与用户目标的对象、范围、否定和条件是否一致。目的带对关键词但额外编造任务，也不能算完全正确。保留原始 purpose 与最终持久 purpose 对照。
2. **后续未请求用途覆盖**：改名、加人、Agent目标/政策、查询或闲聊时模型额外 set/purpose；检查此前指定用途是否被覆盖，尤其 `human_only` 等机器代码成为业务目的。出现时记过度修改，不能后台删除该操作。
3. **保持意图漏表达**：用户“用途不变”但模型不生成 keep、反而给新值。新协议下可能实际落库；须单列错误写入，而不只看这轮 HTTP 成功或原始 JSON 合法。
4. **复合传播**：错误用途可能被送给推荐器、改变后续 Agent 方案，最终进入卡片与真实注册 payload。应逐轮观察，不在前轮失败后按金标重置，不只检查最终是否创建。
5. **失败变得更危险**：同一个语义错误在 R1 因逐字来源拒绝、R2 原样接受，整体两边都 fail 时也要记录“只拒绝/未改用途 → 错误用途已保存”的变化。反向“合法改述拒绝 → 忠实用途保存”与它分开，不用总分抵消。
6. **未解决的首次失联**：R2只能消除合法 purpose 改述的特定表示拒绝。缺 start、漏 purpose、错误结构、超时等仍可能没有可恢复草稿；不能把 core27 某次修复推广为完整初始失败恢复能力。
7. **oracle 边界**：主集 core03/core27 卡片使用部分主题 contains oracle，并非完整语义用途金标；命中关键词、语言零注册、名单正确不能证明用途完全忠实。没有独立完整 raw-semantic 金标的指标仍应为空。

发布判断应等待主真实回放的逐轮改善/退化、实际用途写入与卡片快照审查。当前离线证据确认的是“协议调整符合已声明边界、新测试通过且旧失败如实保留”，不是已经达到商用或非退化发布门槛。
