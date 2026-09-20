# I15：修复目录可用性与恢复可归因对照

父版本 `915fcb5f`，安全快照 `safety/pre-i15-directory-isolation-20260920`。
分支 `codex/v696-i15-directory-isolation-20260920`。不部署、不重启、不修改其他 checkout。

## 本轮范围

I14r9 的 11 个目录失败不是模型不理解任务，而是 I1.1 在调用前因为目录重复 ID 抛错。保留全部原始目录行，不合并角色、不猜同名是否同人、不发明 ID。只在独立入口暴露可信可用性：目录存在歧义时不提供新建派发分支，让模型完整输出 handoff。旧链收到原始消息/目录，不混入入口诊断；拒绝的模型提案绝不改写成 handoff。正常目录的入口 Prompt/Schema 不变。

这不是修复 IM 身份源：生产仍应提供租户内稳定唯一 ID。旧链沿用原有权限和身份校验，不因 handoff 获取新权限。这个补丁只让新增快速入口的输入条件不再吞掉原有理解链。

## 三个隔离配置

| 配置 | 独立入口 | 生命周期 | 受理回执 | 执行控制 |
|---|---|---|---|---|
| GUARDED_OFF | off | legacy | 0 | legacy |
| ENTRY_ONLY | i11 | legacy | 0 | legacy |
| ENTRY_LIFECYCLE | i11 | i14 | 2 | i14r9 |

分别对应 `GM_AGENT_INDEPENDENT_ENTRY_VERSION`、`GM_AGENT_LIFECYCLE_CONTRACT_VERSION`、`GM_AGENT_RECEIPT_CONTRACT`、`GM_AGENT_EXECUTION_CONTROL_VERSION`。
三者均保留 PC1 无损协议兼容、已有权限/持久状态安全修复，`GM_AGENT_ONESHOT_ENTRY_VERSION=legacy`。因此 GUARDED_OFF 是当前受保护旧链，不冒称字节级原版 V6.9.6。ENTRY_ONLY 不加载续聊/回执/执行控制 Prompt，也不扩大旧链生命周期回复范围；会重新暴露旧版续聊缺少 ACK 的已知限制，不能据旧分更高宣称交互全面更好。

原样 V6.9.6 的历史最佳 `fb1451c1` 和 9月12日校准结果只读比较，不覆盖旧报告，不修改金标。本轮不是重做历史 checkout，也不恢复已知越权漏洞。

## 注册测评

DeepSeek 官方 deepseek-v4-flash、关闭思考、temperature 0。冻结35例：原 main19 + heldout5 + 全部11目录失败例。各臂每例一次，共105个首轮尝试；顺序按案例轮转，串行、隔离状态，不执行真实IM/Agent/Dispatcher。不是全119例，不是从结果中挑选通过的子集。

每臂上限1100 POST / 6M token，总上限3300 POST / 18M。完成全部计划中的模型负例；网络/费用/不明错误/来源变化立即停止，不重置账本、不择优重跑。每轮对话消费自己的真实前轮状态。所有输入、金标、源码和实际配置校验哈希。目录修复、入口影响、续聊合同影响分别比较；历史最佳只按相同用例交集。

运行：`python -B -X utf8 -m scripts.i15_eval prepare`，冻结后 `run-all --paid-authorized`。
本轮仅做确定性输入合同修复，不调普通协作 Prompt，不新增自然语言分类规则，不删除模型回复来提高分数。

## 已完成的验证（2026-09-20）

冻结运行代码提交 `eef972f1dd21b1df1bdc365722c93e40bc45c2c5`。105/105 首轮尝试完成，447/447 消息处理，官方真实 POST 共939次、6,343,032 token。离线回归3028通过、95跳过、7个子测试通过。详见 [I15 实测与隔离报告](../reports/I15_DIRECTORY_ISOLATION_20260920.md)。

两个启用入口的配置各有61次目录歧义入口调用，模型均输出handoff；11个原目录失败例的模型有效性均恢复为11/11。严格通过为ENTRY_ONLY 11/11、ENTRY_LIFECYCLE 10/11，不能把“不再抛错”当成全部语义正确。

配置说明补充：`legacy` 禁用的是新 lifecycle_contract、receipt/control 合同，不删除V6.9.6原有的执行后续观察能力。入口创建真实任务后，即使是ENTRY_ONLY，旧观察器也可能按既有结构化状态启用执行后续观察。相同源码不保证后续请求完全相同。

本轮保留目录修复，不修改服务环境或部署默认值，不把ENTRY_ONLY直接作为完整产品替代：它保住更多旧指标，但“再短一点”等补充仍可能只更新状态而没有可见回执。完整续聊配置仍有协议负例和不必要追问，未达到“全部恢复历史最佳”的验收结论。

原冻结计划和原始证据仅保存在本工作区的 `eval_i15_20260920/`，不随Git提交；已提交的结果/审计JSON保存分组、来源路径及哈希。重现实时冻结校验需检出上述运行提交；源码或本说明变更后应新建测评目录，不覆盖旧账本或把归档验证当成当前源码等价验证。
