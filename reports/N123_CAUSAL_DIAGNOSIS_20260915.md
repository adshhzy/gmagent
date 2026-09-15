# N1 普通协作行为变化：受控原因定位

日期：2026-09-15。任务是定位，不是继续修改产品或重新刷新黄金分数。

## 结论先行

不是同一个因素导致所有负向。现有证据定位到三处实际耦合，以及一个原有问题：

| 现象 | 定位到的部分 | 确认强度 |
|---|---|---|
| 负责人说稍后确认，N1仍追加建议 | 新Observer整体输出合同改变普通字段选择；旧覆盖/排他变更门禁把差异放大，随后原Arbiter选择了不合时机的建议 | 固定输入真实复测 + 固定Observation门禁反事实 |
| 普通台账更新反复调用Arbiter | 新增调度/Schema hook，主要为N1.2的`active + compatible_update`分支，另有一次执行请求分支；作用范围不限一句话任务 | 同Observation/同状态下确定性反事实 |
| 多任务会话未能保存前轮候选，后续错误扩大 | 新入口严格原始Schema校验 + 缺少原提案的恢复调用；恢复LLM丢掉了初稿中的建候选语义 | 同原输出/同Schema的双解析器回放 + 实际前后状态 |
| 已有人处理阻塞，N1重复提醒而OFF没有发出 | 旧Arbiter同样有重复介入倾向；OFF三次格式失败屏蔽了拟发消息，不是新hook或新Observer Prompt造成 | 两臂原始提案 + 门禁/Schema等价验证 |

因此，问题不是“新的一句话任务执行器把所有普通消息都接管了”。旧协作8例61句里，只有周报第2句一次选择`new_one_shot`。更主要的是：**给同一个Observer增加分支，仍改变了regular输出的分布；旧门禁又依赖这些容易波动的字段。代码文件隔离并不等于行为隔离。**

## 1. 方法、范围与预算

- 基于冻结的上一轮19例OFF/N1原始请求、模型响应、逐消息实际状态，不改金标、旧评分或旧日志。
- 离线检查授权3轮、台账13句、阻塞8句、多任务关键3句，并扫描旧协作8例的Observer分支及解析差异。
- 同Observation、同真实运行上下文，仅切换OFF/N1，重新计算门禁和动态Schema；已对实际发出的Schema做重建相等断言。字段分离实验只用于诊断，不应用到真实会话，不作为允许后处理改写的方案。
- 对仍需验证的Observer分布变化，追加官方`deepseek-v4-flash`关闭思考、temperature=0的固定输入实验：**24个POST，203,957 tokens**，全部HTTP200，既有预算450,000/24次内完成；无重试、无Arbiter调用、无任务/IM效果。
- 三个唯一输入：授权最后一句每合同6次；多任务第2句、解释API各每合同3次。授权OFF/N1的Observer输入及各合同完整请求实际相同，因此两个来源槽合计6次重复，不冒充两个独立状态实验。
- 每个固定输入保持user消息及所有动态状态逐字相同，仅替换Observer的**完整合同组合（系统提示、Schema、工具声明）**。没有把这称作只改变一句Prompt文字的实验，也未单独测出Prompt与Schema各自贡献。
- 实际使用`PLAN_V2`，哈希`aea27098b98b4f23e6c27e2cd35b8d8c87d22cbad8e0941fc6457eaf4d667fbf`。初版计划在付费前发现授权两来源是同一输入后被替代，未执行；没有覆写它来隐藏预检修正。
- 运行时代码及提示词均未改。诊断起止运行时基于`813e73a1cde7be54dfc19edd2e24a9e0adebcba9`；实验未接入线上服务。固定输入重复只能证明这些输入的合同效应，不能估计全量准确率或推出所有场景都退化。

## 2. 授权案例：具体是哪条链被改变

原话最后一句：

> 先作为正式任务记录，Agent是否执行由我稍后确认。……负责人财务-郑……约束为只读查询，不得写入生产主库……

### 2.1 排除“前轮回复改变了Observer输入”的猜测

三轮Observer的动态user content在OFF/N1分别为817、1558、1777字符，**每轮逐字相同**。前轮N1成功请求授权的群回复未进入第3轮Observer输入。Arbiter的第3轮输入才含有此前请求授权。

原Observer系统提示在两臂均逐字保留，但N1在它外面增加分支说明及引用合同，11237→12415字符，多1178字符，输出Schema也增加`anyOf`分支。不能说实际Observer Prompt没有变。

第1轮原始输出相同；最早语义分歧在第2轮：

| 字段 | OFF | N1 |
|---|---|---|
| requested_service | agent_execution | work_execution |
| delivery_coverage | uncovered | fully_covered |
| execution_commitment | agent_handoff | agent_handoff |

第2轮新增hook和Schema例外帮助N1请求授权，是正向修复：固定N1观测，旧门禁会跳过；新门禁放行。固定OFF观测则两者均调用，但只有新Schema允许未结构化@时的`request_authorization`。这是第2轮行为差异，不能直接拿来解释第3轮多余建议。

### 2.2 第3轮：新hook并未触发，是旧门禁放大了普通字段差异

| 原实测字段 | OFF | N1 |
|---|---|---|
| 负责人被放在哪个字段 | execution_owner | accountable_owner |
| constraints操作 | add | set |
| requested_service | none | work_change |
| 旧门禁结果 | covered_human_execution，跳过 | formation_decision，调用 |

把OFF的原Observation分别交给旧/新门禁，两者都跳过；把N1的原Observation分别交给旧/新门禁，两者都调用，**对应动态Schema也相同**。所以第3轮额外进入Arbiter，不是N1.2 hook直接打开。

对负责人字段、服务枚举、约束操作做8格离线分离：

- `execution_owner + constraints:add`：旧/新门禁都跳过。
- 换成`accountable_owner`，或把约束换成`set`：旧/新门禁都调用。
- `none/work_change`单独切换不改变门禁。

原因是既有`is_human_covered_update`依赖“结构化真人执行者”，而`set`还触发`current_exclusive_changes`，阻止把本轮当成已由人覆盖的普通更新。

### 2.3 固定输入真实复测重复了合同差异

| 同一输入，每合同6次 | 旧Observer合同 | N1合同 |
|---|---:|---:|
| requested_service=none | 6 | 0 |
| requested_service=work_change | 0 | 6 |
| execution_owner | 3 | 0 |
| accountable_owner | 3 | 6 |
| constraints:add | 3 | 0 |
| constraints:set | 3 | 6 |
| 原始Schema合规 | 5/6 | 6/6 |
| 合法输出投影后被旧门禁放行 | 2/5 | 6/6 |

旧合同另外1条缺context_links，原样保留为失败，不补字段后计成功。对上述合法输出切换新旧门禁，结果不变。

据此可以定位到：**新Observer合同 → 普通字段输出改变 → 旧覆盖/排他变更门禁改变是否调用 → 原Arbiter决定公开建议。** 6次放行不等于6次真实误介入；新增实验只调用Observer，未运行Arbiter。

最后一步的真实错误仍由原Arbiter承担：它的原始依据已看见“稍后确认”，也知道此前请求过授权，仍建议“是否现在交由它执行”。两臂均没有生成AgentTask，没有发生越权派发。

不能为了恢复旧分数强行把`accountable_owner`改回`execution_owner`：原话“负责人”并不必然等于明确的执行者。OFF可能只是借更强的执行覆盖推断，恰好挡住了一个原Arbiter时机问题。需要稳定处理“暂不决定执行”的语义，而不是恢复这种偶然遮挡。

## 3. 台账：过量调用由新增门禁直接造成

固定每条N1原始Observation和实际状态，只关闭新增hook：第3、4、5、7、8、9、10、11、13句均由调用变为跳过。

- 共9个额外仲裁阶段，因第7句有一次重试，对应**10个真实POST**。
- 已花输入92,882、输出2,169，总计**95,051 tokens**；累计HTTP时间21.276秒。
- 这些额外仲裁最终全部选择静默，没有增加公开反馈。

分支归因须进一步拆开：第3、4、5、7、8、9、10、11句来自`active_agent_compatible_update`，共8阶段、9个POST、85,220 tokens、19.946秒；第13句来自`agent_execution_request`，另1阶段、1个POST、9,831 tokens、1.331秒。因此，仅收窄兼容更新分支，不能声称消除全部10次调用。

明确代码位置：

- `gmagent/oneshot_entry/action_boundary.py:21`：匹配任意活跃执行的`compatible_update`，并未限定为一句话任务或必须反馈的更新。
- `gmagent/oneshot_entry/action_boundary.py:15`：另一个`agent_execution_request`分支解释第13句的放行。
- `gmagent/intent_v65/action_arbitration_gate.py:36`：在旧no-op覆盖门禁前优先放行。
- `gmagent/intent_v65/action_schema_scope.py:101`：跳过原兼容更新的静默范围约束。

这是确定性的调度范围扩大，不是模型波动。95,051是已经发生的调用成本，不是重新跑完整会话一定能精确节约的数额；后续上下文可能不同。它说明更多仲裁并未自动解决用户期待的续改回执问题。

## 4. 多任务：新校验与恢复链改变了前轮状态

最早问题是`ptb_002`，不是后面看到异常的`ptb_003/005`：

1. N1首稿seq101已经提出创建“北河失败调用答复口径”候选，另附一个非法`candidate:null`关联。
2. 严格Schema校验拒绝整份输出。
3. 恢复调用seq102改成confirm/task_update、task_deltas=[]，没有再提出建候选；因此N1没有保存这条候选。
4. OFF的第2轮已保存候选，后续能用update；N1前态为空，后续重新create并不断遇到非法关联。

对**同一原始提案、同一捕获Schema**回放：

- seq101与seq103，旧parser先删除无ID的context_links后接受；新严格parser拒绝。
- 恢复中伪造candidate ID、把普通消息ID当候选ID等，旧/新parser均拒绝，不是所有失败都由新严格度引起。
- 固定输入追加3次/合同，两者都3/3生成带建候选语义、但含null关联的不合规输出。并非只有新合同不会理解建候选；一个共同的输出问题被不同接受策略放大成不同状态。

恢复Prompt说明要保留`rejected_observation`里未违反契约的事实，但实际请求没有原提案本体，仅有诊断字符串和原输入。它实质上要求模型重新理解，丢失前次已识别出的工作是可能的。这里是**恢复LLM改变提案**，不是后端删了Delta。

定位到的修复方向是：让现有有限恢复拿到原完整提案和精确校验错误，由LLM重新给出完整有效决策；继续原子校验。不能为了回到旧分数，恢复“悄悄删除非法关联后接受”的后处理。

## 5. 阻塞重复提醒：这项不是新入口导致

这个场景没有可用Agent，N1的Observer直接回到原v692路径，没有新增分支Prompt。两臂Observer和Arbiter的系统提示相同，所有实际调用对应的门禁/Schema在OFF/N1切换后均相同，新增hook调用数为0。

第4句证据尤其明确：

- Arbiter系统提示与Schema完全相同；N1最终seq215的notify_coordination提案在旧Schema下同样合法。
- OFF seq199、200、201也全部选择act_now/cross_role_blocker/notify_coordination；前两次漏execution，最后还错误拆出第二个工具调用，才没有出现公开提醒。
- 两臂都携带第2句的既有提醒，不是提醒历史丢失。历史提醒措辞和部分事实字段有差异，但并未改变上述共同的再次介入倾向。

因此，这一项的“OFF零额外动作”属于**失败屏蔽**，不是证明旧模型判断更克制。N1发出的重复提醒仍不符合冻结黄金时机要求，但不能归因于新Observer合同或N1.2调度hook。应单独改善原Arbiter对“已有协调 + 真人继续处理 + 新阻塞细节”的判断。

## 6. 解释API对照：新分支边界误判可以重复

同一输入“用大白话解释一下什么是API，控制在两句话”，每合同3次：

- 旧合同3/3：information、immediate、无任务Delta。
- N1合同3/3：new_one_shot，交文案Agent，能力summarization。

这确实属于新增Observer合同的边界问题，在进入Arbiter之前就发生；不是正规任务持久化模块自行把普通回答变成任务。N1提示词已有“知识问答走regular”，但实测该句仍3/3越界。说明仅写排除条款没有在这类输入上形成可靠区分。

## 7. 下一步应按原因分开修，不重新混成一个大Prompt迭代

1. **首先处理新Observer合同对regular输出的干扰，以及原门禁对负责人角色/add-set的过度敏感。** 不把字段强制改回旧值，不以恢复表面静默为目标；保持“负责人未决定Agent执行”信息对原Arbiter可见且有效。
2. **单独收窄兼容更新调度hook的必要条件。** 以结构化的反馈/生命周期需求为依据，不能让所有普通运行中更新都无条件多调用一次；同时保留明确追问与续改的回归测试。
3. **补齐恢复输入，而不是放宽后处理。** 用原提案+错误进行模型自身修订，验证候选状态保留、后续关联及失败原子性，重试次数不增加。
4. **单独修复原Arbiter的重复提醒/等待确认边界。** 不能因为旧路径被错误或覆盖门禁静默就视为问题已经解决。
5. 一句话初始受理、续改回执、普通协作召回/准确率、结构失败、费用分别验收。此次诊断没有新版本黄金分数，不将旧8例75%准确率改写为新成绩，也不以固定输入3/6次的结果宣称全量泛化通过。

## 证据与复核

- [授权逐轮、8格门禁及新增Probe投影](N123_CAUSAL_AUTHORITY.json)
- [调度/Schema反事实及成本](N123_CAUSAL_BOUNDARY_V2.json)：V2补全原始Arbiter提案与成本，V1保留未覆盖内容，不改原日志。
- [双解析器同输出回放与旧8例扫描](N123_CAUSAL_OBSERVER.json)
- [实际执行的固定输入计划V2](N123_CAUSAL_OBSERVER_PROBE_PLAN_V2.json)
- [24次真实调用的逐条统计及原提案](N123_CAUSAL_OBSERVER_PROBE_RESULT.json)
- [上一轮未改写的分层测评](NARROW_N123_PROTOCOL_20260915_RESULT.md)

新调用原始证据：`evaluation_runs_n123_causal_probe_20260915/`，独立账本以`planned_24_controlled_posts_completed`闭账。旧19例目录、黄金合同、评分、运行时代码与服务均未修改。该诊断没有执行Agent任务，也没有真实IM投递。
