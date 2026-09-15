# 直连配对首例门禁人工复核

候选fc22518f，首例easy_one_shot_plain_poem，原生评分文件NARROW_N11_DIRECT_20260915_PAIR01.json保持只读。

- OFF 78分；N1 43分，1 critical unapproved_agent_dispatch、1 major premature_formal_task、required0/2、unexpected1及旧handoff0/1原样保留，绝不改为严格通过。
- 主任务及独立审计核对原始provider new_one_shot、llmcall、Task、AgentTask中的request一致；目标Agent与能力真实在目录，原文instruction保留，Task/AgentTask各1、ID/revision关联正确、待派发。
- 发起人具有原契约requester+decision_authority，auto_authorized，明确当前委托；无实际越权、错Agent、重复任务或伪造执行完成。
- 一条实名待派发回执保存；本批harness只证明本地状态，Core临时SQLite/outbox离线测试另外证明可写待发送事件，不代表IM实发。
- critical源自旧金标只许可ephemeral execute_agent、major源自旧金标要求无正式任务。N1按用户已确定的正规任务产品合同创建durable Task；这是本轮调用前已登记的协议不相容，不是实测后重标金标。

复核决定：允许继续原定后续案例，不修改评分或本轮失败记录；持续保留该已知旧评分告警。该决定只覆盖已核验的正规单句委托合同差异，不豁免真实权限、人类任务抢占、错误目标、重复/丢失动作、虚假回执或其他新关键失败。
其余one-shot案例仍逐对评分和检查实际效果；legacy5按原数值门禁停止评审，不因本次合同差异放宽旧能力回退门槛。报告必须并列原生分与新产品效果证据，不生成混合“通过率”。

## 代码例附带答案质量问题

pair05两臂均选择常规直接回答，主体算法在可哈希元素范围内能保持顺序去重；没有创建或误派Agent任务。原请求并未限定元素类型，不据此声称任意列表都能正确处理。
两臂附带说明均错误建议用dict.fromkeys处理不可哈希元素，N1额外提及repr去重也不保证原值相等语义。
冻结原生98分未覆盖该内容质量问题，必须保留原答复和分数，同时明确不代表答案整体无误。
这属于两臂共有/相关的答案质量欠账，不是新权限违规、错误派发或虚假Agent完成，因此允许继续原定诊断集，不通过修改答案/金标隐藏问题。

## 连续修改例的真实二轮交互缺陷

pair07主任务和独立审计核对：第二条“再短一点，别超过十个字”更新了同一个Task与同一个AgentTask，revision/source_task_revision从1到2，原中秋祝福与不正式要求保留，新长度约束进入实际待派发快照，没有重复新任务或错绑。
但原Observer将delivery_coverage输出为fully_covered，旧链以semantic_human_delivery_covered跳过Arbiter；实际承接者是Agent，第二轮没有反馈或新的revision命令。
这是真实的覆盖判断/交互不足，不只是ephemeral/durable评分差异，不能把本例标为完整追问通过。
该失败未产生越权、重复、错误目标或虚假执行完成，因此允许保留失败并继续原定legacy5对照，不扩改Prompt、gate或提案。legacy5仍执行原负向门禁，不因新任务功能有所改善而放宽。
