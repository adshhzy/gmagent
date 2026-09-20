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
