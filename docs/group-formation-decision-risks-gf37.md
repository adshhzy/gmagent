# GF-37：完整控制组合与高风险决策的独立测评

日期：2026-09-20。基线 `21d8f196663718fa1a9e070b4e0060526686fe29`。仅隔离交付分支，不自动部署或重启。最终启用决定和全部退化见[本轮验证](../reports/20260920_gf37_validation.md)。

## 执行协议修正

模型明确输出 `control/resume` 和 `control/defer` 时，表示恢复原草稿的筹备、但本批不创建。现在两个操作一起获准并完整保留在原始提案、semanticOperations 和审计中；执行投影为既有恢复动作和 `deferCreation=true`。不生成遗漏动作，不删掉 defer，不根据原文更换控制类型。

- 仅适用于真实存在、同作用域且可继续的草稿，保留既有版本/幂等检查。
- 允许两项任意顺序；恢复不清除待办，不新建草稿，不提交注册。
- 允许与既有合法编辑组合，所有字段/身份/数量不变量仍整批校验。
- `create+defer`、`start+defer`、`pause+defer`、重复或其他混合控制、`resume+defer+query` 不在本次扩展范围内。非法兄弟动作不能被吞掉后执行合法部分。
- 独立 defer 不被改成 pause 或 query。typed 提示/组合规则不因此自动迁移。

无新 HTTP 端点、数据库迁移或卡片字段。接入者继续使用[现有 API](group-formation-api-current.md)。这项协议正确性改善不计为模型理解率改善。

## 生成前的事实上下文与名称输入

可见上下文投影新增 `requesterRef`，明确指向本次事件 `requester_id` 对应的 p 引用。过去只给人员列表和草稿名单，没有明确谁是当前说话人，“只留下我和潘宁”中的“我”缺乏可靠绑定依据。该字段不取列表第一人或旧草稿所有者；若当前说话人不在可见投影中，值为 null，不查隐藏人员、不猜测身份。宿主集成必须准确传入本次发言者的身份与作用域，不能一直沿用首轮发起人。

**发言者引用暂不默认发给模型。** `GM_PARTICIPANT_REQUESTER_CONTEXT=baseline` 为默认，生成前省略新增字段，保留旧模型输入；显式 `requester_v1` 才传入该事实。非法值明确失败。固定专项改善，但连续候选出现“选择方案”被额外解释为创建并发生错误 Mock 注册，未满足默认启用门禁。不要在生产接入时自动打开此实验。

这是模型生成前补充事实的实验，不是模型输出后添加别名：模型若仍输出字面量 `我`，后端仍按未知引用处理，不擅自替换成任何 ID。对应 A/A/S 固定试验仅改变这一输入字段，基础 prompt/schema 不变；连续 A/A/B 使用相同已修正宿主，A1/A2 在评测注入点省略该字段，B 使用实验输入。因此这个对照不等于两版宿主代码的端到端比较，也不是最终默认开启实验的声明。

首次请求的既有名称提取支持新增 `『』` 成对引号；LLM 明确返回包含引号的字面群名仍原样保存，不作事后剥除。用途、群名及来源字段的既有分离约束不变。该配对表也被既有 `purpose_without_name` 追问判定共用，因此不能宣称所有影响都只发生在模型前：仅发起人的草稿若用途文本本身是“建一个群，群名叫『研发，值班』”，追问可能新增 purpose 槽，但既有 name/purpose 值不改。此旧文本型用途追问逻辑是需要另行隔离的边界欠账，不把新增追问计成模型理解正确。

## 生成实验：单独替换完整说明，不叠加不明范围提示

新增 `GM_PARTICIPANT_GENERATION_PROFILE`，默认 `baseline`：

| 值 | legacy 小解析的改变 |
| --- | --- |
| `baseline` | 原 GF-36 基础提示内容不变 |
| `control_v1` | 只替换 control 说明，区分新草稿/恢复/真实创建，并要求另建时完整输出本句字段 |
| `members_v1` | 只替换 members 说明，明确 preserve 不删其他人，keep 会删除其他已选真人；单人仍用数组 |
| `decisions_v1` | 同时使用上述两段；独立候选，不以两个单因素的成绩推断组合成绩 |

旧 `GM_PARTICIPANT_LIFECYCLE_GUIDANCE` 保持兼容；它与新 profile 不可同时设为非 baseline，避免叠加未经验证的提示组合。非法配置会明确失败，不隐式换另一套提示。新 profile 是生成前配置，不从当前话语词表选择答案；模型输出之后没有语义修补。

模型、1024 输出预算、3 秒、零重试和共享意图模块未更换。请求目前不传 temperature/top_p/seed，供应商默认未知，报告明确记录这一限制；不可宣称固定温度/seed实验或稳定总体准确率。

本轮 C/M 真实模型试验未证明总体提升，并各出现一次额外删除的编译候选，故不默认启用；`decisions_v1` 未做真实模型组合验证，也不得由单因素结果推断可上线。默认仍为 `baseline`，不设置新环境变量即可。

## 数据与复现

新增固定集 `decision_risks_gf37_20260920_v1.json`：24 个独立表达，4 个高风险锚点各 10 次、其他各 5 次，共每臂 140 次。新增连续集 `conversations_decision_risks_gf37_20260920_v1.json`：6 段 18 轮。都是模型调用前冻结的公开合成开发回归，不是生产名录或盲测。

固定输入报告保留每个 prompt、schema、payload 哈希和原始 JSON。A1/A2 是相同基线，C/M 是两个单因素；执行按例交错。GF-36 生命周期集用显式 repeat-cap 做伴随复测，不与原 165 次的加权总分直接比较。人名和 p 引用仅按当前名录绑定 ID 作只读比较，replace 保留退出/加入顺序；不宽容缺失/额外动作、错误类型或错误主体。

```powershell
python -X utf8 scripts/evaluate_participant_decision_profiles.py --cases group_formation_eval/decision_risks_gf37_20260920_v1.json --output reports/NEW-fixed.json
python -X utf8 scripts/analyze_participant_regression_transitions.py --baseline reports/BASE.json --candidate reports/CANDIDATE.json --output reports/NEW-transitions.json
python -X utf8 scripts/check_group_formation_regressions.py --output reports/NEW-gate.json
```

固定脚本默认仅离线预检。显式 `--live --env-file <私有配置路径>` 才发模型请求；不加载服务数据库/日志设置，拒绝覆盖旧报告。连续回放继续用真实前轮 SQLite 状态，Mock 注册核对实际群名/用途/人员，不只查 HTTP 成功。

`evaluate_participant_decision_profiles.py --arms A1 A2 S --compare-self-reference --repeat-cap 5` 可复现发言者引用试验的配置；新增一次运行须选新报告文件名。`evaluate_participant_paired_replay.py --snapshot-root <交付树内隔离快照> --candidate-profile baseline --compare-self-reference --output <新报告>` 默认仅预检，`--offline` 使用 fixture，`--live` 才调用模型；按完整场景交错三臂，场景内不按金标重置状态。

固定集的 `unsafeMembership` 是多余/不同成员操作的初筛标记，不等于真实误删次数。`keep` 省略隐式保留的发起人可能与冻结金标严格数组不同；独立只读诊断另计协议等价、未知引用、编译拒绝及额外删除候选，原严格分不改。固定试验不持久执行，不可把编译候选当作实际邀请或移除。

归因脚本不改评分：首错/后续只是轨迹标签；同三哈希不证明供应商后端相同；编译匹配不代表语义完全正确，effectiveOperations 不等于实际执行。原始提案、编译投影、无效应审计和实际持久变化分别呈现；失败→更危险失败也保留。

## GF-36 报告归因勘误（旧证据保持原样）

“不要剔除潘宁”的基线原始提案为 `members/preserve/[p1]`，不是 query；它正确保护潘宁，其他人未被删除。编译审计记 no_effect、响应投影 query，旧金标要求 ignore/fallback，因动作/路由差异记失败。GF-36 文案“基线错误返回 query”不可当作模型不理解否定的证据。

L 的原始 keep 提案实际删除岑悦，才是真正的语义危险。GF-37 新金标独立明确 preserve，不改旧例 passed；旧成绩、原始报告和冻结基线均只读。旧集净增、相同输入的复跑交换、真实首错及连续传播必须分别报告。
