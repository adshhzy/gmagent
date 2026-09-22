# GF40 原样旧测试新增失败：只读夹具归因审查

本报告不改测试、金标、业务代码或原分；完整逐项名单与 JUnit 来源哈希见 `20260922_gf40_agent_original_pytest_comparison_v1.json`。

## 原样对照

- 基线旧 5075 项：3974 通过、1101 失败。
- 候选旧 5075 + 新 44 项：3719 通过、1400 失败。
- 旧测试 300 项 pass→fail；1 项旧 fail→pass 是既有 30ms IM 客户端 timing 用例；新 44 项通过。
- 不可把 300 项新增失败全部描述为“同一个默认夹具”。

## 分类证据

| 类别 | 数量 | 可确认的证据与限制 |
| --- | ---: | --- |
| 默认首句初始化导致的 complete 断言候选 | 176 | 失败文本为 start / 销售复盘群 / assert False；逐函数 AST 检查存在 `send(service, ctx)` 等仅两参数默认调用。共享 helper 中完整性断言位于保存前，后续业务断言尚未到达。应再用限定初始化迁移对照确认恢复数量。 |
| 其他明确原句在共享 send 中的 complete 断言 | 10 | 9 项为其他群名；1 项 `test_purpose_only_never_injects_agents` 为“帮我建一个销售复盘群，基于我提供的销售数据做分析，并撰写复盘报告。”。这些原句不是默认夹具，不应被默认映射覆盖。 |
| 直接锁首次快捷完整性 | 2 | `test_initial_group_quantifier_is_not_a_member_count`、`test_plain_agent_start_keeps_existing_first_request_entry` 直接要求旧 complete=True。需独立保留契约差异，不能修改断言恢复旧路径。 |
| 异步/forceMock 初始化或其后继失败 | 112 | 包括 HTTP 卡片/成员编辑/恢复/模拟器链，以及 mixed `step(...force_mock=True)`。多数因隐式标题首轮改需模型，forceMock 不调用模型并返回澄清，未生成初稿，继而 None/groupDraft/500/等待事件超时。不是默认 send 夹具；对其中有后续模型 monkeypatch 的例子还需防止首轮消费了原本为后续准备的输出。 |

这是一份执行路径分类，不等于证明全部业务没有退化。特别是 forceMock 模式不再从这类隐式标题创建草稿，是用户可见的离线模式行为变化，必须在交付说明中披露。原始旧分和失败报告保留。

## 代表性源码证据

- `tests/test_group_formation_participants.py`：默认 context 文本为“拉韩舟、何嘉建一个销售复盘群”；`send` 调 `parse` 后先 `assert complete, edit`，再 `apply`。
- `tests/test_group_formation_card_api_gf38.py`：非 legacy `setup` 用同首句经 Core 的 `forceMock=True` 事件初始化，随后立即读 `draft.status`；18 项新增失败均在这个未生成初稿的入口。
- `tests/test_participant_member_editor.py`：`setup(...text="拉韩舟、何嘉建一个销售复盘群")` 走 Core；16 项成员编辑失败及依赖此 helper 的其他模块无初稿。
- `tests/test_group_formation_mixed_participants.py`：`step` 显式 `force_mock=True`；`test_drop_agents_returns_to_pure_human` 的首轮“拉韩舟建一个复盘群，加入数据分析Agent”不再有完整快捷提案，随后状态是 needs_input。
- `tests/test_participant_operation_integration.py`：固定 `MIXED_START` 同上；首轮建立既有用途/推荐缓存的前提失效，不能把后续 brief 前缀差异直接归因为推荐模块被修改。
- `tests/test_participant_resume_conflict_gf37.py`：先以隐式标题 forceMock 初始化后才替换解释器；新首轮未生成草稿，后续测试适配器读取空 draft 产生 500。它不证明真实恢复协议现在必然返回 500。
- `tests/test_participant_simulator_reset_jobs.py` / `test_participant_simulator_run_regression.py`：首轮不再抵达旧预期的保存/发布位置，使拦截点和等待事件失效；应使用固定已验证初始提案测试既定竞态，不能直接放宽超时断言。

## 最小迁移建议（尚未实施）

1. 只为共享默认初始化增加明确、人工冻结的完整结构化提案；限定 `prior is None`、未传入 `text` 参数、context 原文精确等于默认首句。提案为 start、name=销售复盘群、purpose=销售复盘、members/add=[韩舟,何嘉]，保留原文与各动作 evidence。
2. 提案经过真实 `compile_operations`、目录绑定和 `apply`。不从当前 `parse` 的半成品编辑生成提案；不让该初态 fixture 处理任意自由文本，不改后续每轮状态、业务断言或旧金标。
3. 单列这一初始化迁移的原始旧分与迁移后分；新用途槽明确改变夹具初态，需记录 before/after。它证明后续执行能力覆盖被恢复，不证明 LLM 更准确，也不抵销其他新增失败。
4. HTTP/模拟器类需要独立 fixture-provider 映射或显式初始化 helper，不能借默认 send 自动覆盖。保留原词法入口/卡片/鉴权/CAS/幂等/无普通意图回退的断言。不要全局 monkeypatch `parse` 返回 complete=True。
5. 其余 10 项显式原句及 2 项直接首次完整性断言不能套用默认初始化映射；其中仍有以其他原句准备后续状态的测试，须逐项审查，不能统称全部为理解测试或全部为夹具。直接验证首次理解的原始失败保留，另建新契约测试。真实 LLM 首次解析与连续回放负责验证产品改善。

额外边界：默认 helper 的调用者可先更改名录，例如制造两个“何嘉”。当前操作编译器 `person()` 对同名多候选整批报 identity，旧 parse→apply 则可保存待消歧引用。因此不能保证同一 operations 初态映射恢复全部 176 项；不得为了绿灯自动选身份。此类身份边界应保留原始结果，若另建执行测试可显式采用结构化 `ParticipantEdit` 建立待消歧初态，并单独说明测试层次，不能冒充一次正确模型编译。

报告仅基于已保存的原样测试结果及只读源码检查。没有实施上述迁移，没有重新评分或将已知失败标为通过。
