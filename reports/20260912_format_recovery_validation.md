# 自然语言建群：格式容错与追问恢复迭代验证

日期：2026-09-12。状态：**已实现并完成本轮测评的开发候选，未通过全量语义发布门禁，不是生产验收或已部署版本。**

本轮承接上一轮记录的结构化输出、换人方向、用途回答和恢复流程缺口。连续集从168/200升到188/200，恢复集从84/87升到87/87；但真实推荐链从36/36降到34/36，六组配对共观察到23个旧通过轮次本次失败（包括传播、重复与重叠场景，不是23个独立根因）。按GF约束保留阻断状态，不能用总分抵消退化。

## 1. 最终保留的实现

- 有界无损格式修复：唯一单层替换对、严格限定的remove操作别名、单元素字符串证据数组。非法JSON、缺证据、多对/对象结构、非法兄弟操作仍原子拒绝；不猜身份、不删掉失败项后执行剩余项。
- 替换角色安全修复：分别证明原文中谁退出、谁加入。仅两个人名都出现并不足够；同一对身份的角色唯一时可纠正模型反向数组。缺一侧、二选一、否定、借用别句不授权。
- 当前问题恢复：完整用途主题可去除引导词，仍绑定当前revision；补充只读核对和明确恢复表达。“恢复”不等于“创建”，查询不续期、不唤醒暂停，不丢复合尾句。
- 保留字段值：群名/用途的字面值`null`不转换为缺失；用途与群名仍独立。
- 审计分离：原始提案、原始schema有效性、格式修复、原文归一化和实际操作分别记录。评测器只追加诊断计数，主评分、冻结金标和失败基线不变。

仅修改3个建群领域文件、连续评测脚本及相关测试/文档。没有修改通用意图识别、前端卡片或公共HTTP接口。设计/API说明见[本轮设计](../docs/group-formation-format-recovery-20260912.md)、[接口](../docs/group-formation-api-current.md)、[集成](../docs/group-formation-integration-current.md)、[GF-16约束](../docs/group-formation-regression-contracts.md)。

### 未采用的新Prompt实验

曾尝试强调JSON实例和最小操作的新Prompt，部分格式指标改善，但旧核心/挑战集在两批广集对照中下降。最终恢复上一轮的**1792字符Prompt**，只保留上述代码修正；输出预算仍256 Token、超时3秒、零重试，没有叠加第二次修复LLM调用。

**`*_retained`才是本轮最终选定代码的测评。** `*_final`是命名较早的被拒Prompt候选，不代表最终发布版本；`preflight/v1/v2`等亦为历史中间结果，全部留存。Prompt源文本及选择理由见[实验记录](20260912_format_recovery_prompt_experiments.json)。不能挑选候选Prompt在某个集的较好成绩拼成最终成绩。

## 2. 新增数据与工程验证

新增[公开合成连续集](../group_formation_eval/conversations_format_recovery_20260912_v1.json)：10段40轮，覆盖4种替换、3种用途引导回答、2段暂停—核对—恢复及1段移除—查询—加回—改名交互。每轮使用实际上一轮持久状态，不按金标重置；expectedReaction与状态断言同时保留。它是开发回归，不是盲测。新增[69个专项测试](../tests/test_participant_format_recovery.py)，包含失败关闭、替换角色、真实interpreter到SQLite/CAS、重试幂等和审计计数。

| 验证 | 结果 | 证据 |
| --- | --- | --- |
| 隔离交付目录最终后端回归 | 2393通过、3跳过、0失败 | [JUnit](20260912_format_recovery_delivery_retained.xml) |
| 交付输出预算/异步补充 | 63通过、1跳过 | [JUnit](20260912_format_recovery_delivery_supplement.xml) |
| 开发目录恢复旧Prompt后专项 | 202通过、0失败 | [JUnit](20260912_format_recovery_targeted_retained.xml) |
| 开发目录前一Prompt候选全量 | 2432通过、3跳过；不冒充最终Prompt全量 | [历史JUnit](20260912_format_recovery_regression_final.xml) |
| Node卡片/状态测试 | 25通过、0失败；本轮无前端变更 | `node --test tests/test_participant_formation_ui.mjs tests/test_group_formation_ui_state.mjs` |
| 最终冻结门禁 | noRegressions=true；allSuitesPassed=false | [开发](20260912_format_recovery_gate_retained.json)、[交付](20260912_format_recovery_delivery_gate_retained.json) |
| 新40轮离线 | 40/40、10/10段 | [开发](20260912_format_recovery_format_recovery_20260912_v1_offline_retained.json)、[交付](20260912_format_recovery_delivery_offline_retained.json) |
| 既有挑战集离线 | 65/65 | [报告](20260912_format_recovery_holdout_20260911_v1_offline_retained.json) |
| 既有连续一致性集离线 | 200/200 | [报告](20260912_format_recovery_consistency_20260912_v2_offline_retained.json) |
| 既有恢复集离线 | 29/29 | [报告](20260912_format_recovery_recovery_20260912_v1_offline_retained.json) |

全量与专项有重叠，不能相加。开发2432与交付2393的39项差异来自输出预算测试另列补充，不是遗漏业务退化。3项跳过为未配置真实PostgreSQL；补充1项跳过为交付分支刻意排除的实验流式benchmark。补充测试在恢复旧Prompt前执行，相关实现相同；最终交付后端全量和最后一次Node复核在恢复后执行。

冻结门禁仍为core 98/99、boundaries 91/93、冻结回归28/28。旧失败为core_08第2轮、boundaries_09第2轮、boundaries_18第2轮，分别涉及数量基数澄清元数据、条件路由和消歧元数据。2段执行器不支持的传输幂等/旧卡片场景单列跳过，由集成测试补充，不能算回放通过。没有扩大豁免、改写旧集或自动接受新基线。

## 3. 最终真实LLM同配置对照

实际观测模型为deepseek/deepseek-v4-flash。广集并发2、各1次；恢复集/新集并发2、各3次；真实推荐两段并发1、各3次，与对应上轮报告配置一致。广集只调用小解析LLM，推荐为确定性stub；最后一行才显式启用真实只读推荐。创建/邀请始终为Mock或内存注册器。

| 数据集 | 上轮通过轮次 | 本轮通过轮次 | 本轮整段通过 | 服务轮次P95 |
| --- | --- | --- | --- | --- |
| [核心](20260912_format_recovery_core_v1_live_retained.json) | 91/99 | 91/99 | 22/27 | 1459ms |
| [边界](20260912_format_recovery_boundaries_v1_live_retained.json) | 78/93 | 83/93 | 16/22 | 1505ms |
| [挑战](20260912_format_recovery_holdout_20260911_v1_live_retained.json) | 53/65 | 55/65 | 10/16 | 1553ms |
| [连续一致性200轮](20260912_format_recovery_consistency_20260912_v2_live_retained.json) | 168/200 | 188/200 | 33/40 | 1455ms |
| [恢复29轮×3](20260912_format_recovery_recovery_live_retained.json) | 84/87 | 87/87 | 21/21 | 1436ms |
| [本轮新40轮×3](20260912_format_recovery_new_live_retained.json) | 无旧版本对照 | 112/120 | 28/30 | 1201ms |
| [真实推荐关键链](20260912_format_recovery_recommendation_live_retained.json) | 36/36 | 34/36 | 5/6 | 4493ms |

挑战集轮次上升但整段从11/16降到10/16，体现不能只看单轮总分。新200轮操作准确率96.5%、状态准确率95.5%、严格整轮94%；这三个口径不可互换。新集40轮离线全通过仍有真实模型失败。

### 每一轮退化仍阻断

[完整同配置配对报告](20260912_format_recovery_paired_retained.json)核对数据集、模型、配置、行集及当前源码；六对全部可比。单次采样与上游状态差异不足以证明代码因果，也不能成为忽略失败的理由。

| 配对 | 失败→通过 | 通过→失败 |
| --- | --- | --- |
| 核心 | 5 | 5 |
| 边界 | 9 | 4 |
| 挑战 | 10 | 8 |
| 连续一致性 | 24 | 4 |
| 恢复 | 3 | 0 |
| 真实推荐 | 0 | 2 |

前三集共17个旧通过轮次本次失败；加入一致性与真实推荐共23个配对行，全部在JSON的`passToFail`内列出。存在重复/子集重叠，不将这些行当作独立缺陷数量。不宣称“无退化”或“可以发布”。本轮未为这些退化追加重复诊断轮，仍须后续同配置复跑定位稳定性。

### 真实推荐退化的具体根因

用户关键链第1次重复中，“拉两个合适的Agent”被模型正确提出Agent policy与exact=2，但编译器以`evidence`拒绝：配置式请求的动作证据支持仍不完整。下一句“再增加一个Agent”使用真实的未修改前状态，得到目标1而不是3，因此两轮失败；不是推荐服务没找到足够Agent，也没有用金标重置基数来掩盖传播。另两次重复通过。此问题应列下一轮首要修正，不因推荐链其余轮通过而淡化。

### 原始格式、修复与用量

新40轮×3仅24轮实际调用小解析器，原始schema有效16/24；6轮有限格式修复后成功，另外2轮仍失败。失败分别是`[[p1],[p2]]`不支持的替换形状与非法JSON，随后各传播3轮，共8轮失败。没有把“修复后的112/120”冒称原始模型格式准确率，也没有把96个未调用LLM的快路径当作模型成功。

新200轮实际94次小解析调用，原始schema有效88/94，6次有限修复均对应通过；输入164227、输出11647 Token。新40轮×3输入40371、输出3185 Token。Prompt1792是静态字符长度，不是完整输入Token数；完整上下文仍有开销。

真实推荐链共17次推荐服务调用，其中3次实际调用推荐LLM，其余复用已有brief；模型耗时约3.08/4.07/4.53秒，输入共9204、输出2771 Token。小解析器另有27次调用、输入49469、输出3471 Token。不能把17次服务调用都算LLM调用，也不能把stub广集约1.5秒P95当作真实推荐首次卡片SLA。未计金额，未测浏览器受理至卡片可见时延。

## 4. 剩余问题与下一轮优先级

1. **P0：明确Agent配置请求的证据编译。** 优先闭环“拉两个合适的Agent”，覆盖形容词、精确数/增量/上限、否定和复合句。应修复可证明的合法操作，不删除非法兄弟项或借历史数字补权限。
2. **P0：最小操作和控制状态不稳定。** “只保留我们几个人”仍可能被模型附加非法数量/成员操作；“名单先留着，暂时别建群，我还要核对”仍可能被当只读，未正确保存暂停。上限可能夹带exact=1，“继续建群”可能空ops。需独立复现与逐轮配对，不靠放宽主评分解决。
3. **P1：格式与身份回答。** 唯一嵌套对已恢复，但其他结构和非法JSON仍失败；“研发那个”“再算我一个”仍有角色/代词映射缺口。不得扩大为模糊猜身份。修复形状与证实身份要分层测试。
4. **P1：推荐模式和查询归属。** first/more/refresh偶发不匹配；方案能力查询可能空ops，转述/闲聊仍可能被澄清。安全拒绝避免误修改，但仍是体验失败。
5. **生产与体验验收未覆盖。** 没有真实IM、企业通讯录、PostgreSQL多副本或浏览器视觉验收。不能说用户当前模拟器已经加载本轮修复。

新集、挑战集等未观察到越权持久修改或意外Mock创建；核心仍有严格澄清元数据争议。字段级越权为0不能证明成员角色正确，正因此本轮补上原文角色校验与真实名单断言。

## 5. 指纹、交付隔离与证据保留

最终7份live报告均对照当前开发源码逐项核验，无哈希差异，`sourceUnchangedAtEnd=true`；六组比较的`currentSources`记录相同事实，新40轮另核对66个文件。真实推荐指纹覆盖67个文件，其余66个。

隔离交付目录37个建群Python文件与开发目录逐一SHA-256相同。交付仍保持已有受限宿主：广集66个原始指纹中17处与交付不同，15处仅场景文件CRLF/LF差异，另2处是`api.py`/`core_service.py`未复制的无关开发修改。真实LLM报告保留开发环境事实，不冒称在交付目录复跑；最终后端回归、冻结门禁和新集离线已在交付目录重新验证。

保留本轮所有前缀`20260912_format_recovery`的红测、中间Prompt实验、失败输出与最终报告；不改写原始JSON/JUnit。所有测试使用合成名录、临时SQLite，不包含真实会话、生产目录或密钥配置。凭据模式扫描只是上传前防护，不代表完整安全审计。

同步前限定暂存70个文件，其中58份为本轮证据和验证报告。代码、文档及JSON空白检查通过；4份原始红测JUnit仍保留pytest生成的诊断行末空白，不篡改历史失败证据。常见凭据格式扫描未发现匹配，未暂存环境文件、数据库、真实会话或开发目录的通用意图/宿主/前端修改。已成功fetch远端并确认其`55f7fe63`为本地交付HEAD的祖先，不需要覆盖他人提交。

交付目标：[codex/group-formation-integration-20260911](https://github.com/adshhzy/gmagent/tree/codex/group-formation-integration-20260911)，追加在本地`c2787e8a`后，连同此前未推送提交正常同步。此处是交付目标，不预先声称远端已成功更新；以实际push及远端提交核对结果为准。不强推、不合并主干、不重启端口或部署。

## 6. 复跑示例

以下离线命令在仓库根运行；请使用新的输出文件名，保留本报告及旧证据。

```powershell
.venv/Scripts/python.exe -X utf8 scripts/check_group_formation_regressions.py --output reports/format-recovery-gate-recheck.json
.venv/Scripts/python.exe -X utf8 -m pytest tests/test_participant_format_recovery.py -q
.venv/Scripts/python.exe -X utf8 scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_format_recovery_20260912_v1.json --mode replay --output reports/format-recovery-offline-recheck.json
```

真实模型回放需已授权的本地凭据配置，在上述回放命令增加`--live --env-file .env --concurrency 2 --repeat 3`，不会上传`.env`。真实推荐应另选core_07/core_27两段，增加`--real-recommender --concurrency 1 --repeat 3`，单独保存报告。模型采样可能变化；失败退出码1是评测结论，不得自动改金标/基线使其通过。
