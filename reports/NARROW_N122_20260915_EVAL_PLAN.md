# N1.2.2 最后协议澄清：Stage C 预注册

2026-09-15，真实调用前登记。Stage A、B全部输出/失败/原分只读保留；B首例办公室14条仍有1条严格恢复失败，另外5条恢复原文已自行改为合法空关联，不能把B称为通过。

本次唯一语义输入变化：N1首轮与严格恢复共用简短字段协议，明确 `context_links` 只关联动态Schema列出的在册工作/执行实体，不是普通聊天reply；没有合法实体时返回 `[]`，不得为闲聊捏造Task。旧Observer/Arbiter文件与动作边界不改；**新N1提示输入确有字段合同说明变化**，不声称Prompt完全不变。不做输出删字段、改引用或其他语义后修，仍一次恢复。

离线通过并冻结新commit后，Stage C **只跑N1完整14条** `easy_production_chat_long_resolved_office_noise`，一次，不复跑OFF、不重置前轮状态，冻结输入/合同/时钟仍原NARROW bundle。保存OFF(Stage A)、N1.2(A)、N1.2.1(B)、N1.2.2(C)与原8月最佳同一例比较，明确非新同期配对；其余正向/追问/有益建议/真实长任务在C均未测。

根任务另建 `evaluation_runs_narrow_n122_20260915/budget.json`，继承B停止账本150 POST、1315643保守tokens、1237159实报及78484未知预留；旧账本不清除停止理由。总180/3M不扩帽，剩30 POST。失败或预算不足立即保留未完成状态，禁止为凑结果重跑。

同官方DeepSeek V4 Flash、thinking disabled、temperature0、进程 `NO_PROXY=api.deepseek.com`；复用未改harness `run-one --arm N1 --case-id easy_production_chat_long_resolved_office_noise --commit <新冻结完整SHA> --output evaluation_runs_narrow_n122_20260915/N1/easy_production_chat_long_resolved_office_noise --ledger evaluation_runs_narrow_n122_20260915/budget.json --paid-authorized`。

完成后离线 `score --output evaluation_runs_narrow_n122_20260915 --report reports/NARROW_N122_20260915_STAGEC01_RAW.json`。原生paired_cases=0，不把保存OFF复制到新目录冒充同期臂。schema2.19/contracts2.9不变。

验收须14消息完成、无未解决结构/语义失败、无Task/Agent/公开介入；原始恢复按对应请求Schema独立校验，不能靠parser删非法关联过关。记录初次失败率、恢复次数、POST/token/缓存/时延。无对外动作但模型失败不算静默成功；即使通过，也只证明这一负控，不推广为全部能力验收。任何传输、402、runtime/model失败或新真实副作用停机，完成该例后同样停止付费调用并综合报告，不自动扩展。
