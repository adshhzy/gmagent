# 最小修复后首对：OFF 连接失败，N1 未测

冻结 commit 为 `fc22518f0dd3de8ac962617f34481a5268b385ab`，runtime SHA `0aadf7259c71b2d6c3de83587e0eefe38fc37526444b98b8501270848a4db733`，bundle 仍为 `eb7387ec88499dd3a69b884800782e6fb8e822765a381ba665fba9079469a313`。主任务报告离线 617 passed / 95 skipped，harness 8 项通过；它们不是本次真实模型或端到端验收结果。

获准只跑原 12 对的首对 OFF→N1。实际 OFF `easy_one_shot_plain_poem` 的一次网络发送尝试（累计 sequence 6）于 2026-09-15 12:22:21+08:00 发起，5,014.473 ms 后得到 `ConnectError`，没有 HTTP 状态或模型响应。官方 balance 预检此前成功。原始异常消息为空，不能仅据此断定是代理、网络还是供应商故障。

实际请求端点仍为 `https://api.deepseek.com/beta/chat/completions`；官方 `deepseek-v4-flash`、thinking disabled、temperature 0，read/connect timeout 90 秒、绝对 POST deadline 180 秒。请求 body 在 await 前已保存且不含 headers；SHA 为 `e0c7aa33c90824b76be2f4211f88fc29941b863126be499b27419070dfcb3b54`，与上一恢复轮 OFF 同输入的 Observer 请求一致。

连接错误后共享 circuit 停止。运行时尝试的第 2 次本地调用被 circuit 拒绝，未发出第二次物理请求：日志中 `provider_call_count=2` 包含被阻止的逻辑重试，不代表两次网络调用。N1 未启动，后 11 对也未测；0 个完整配对。未修改任何源码、金标、模型参数、端点或代理，未新增探测。已确认无残留 `narrow_entry_eval.py run-one` Python 进程。

失败 snapshot 及独立 2.19/contracts 2.9 原生评分保存于 `NARROW_N11_20260915_ATTEMPT01_SCORE.json`：OFF failed、model_run_valid=false，原生空状态分为 78、strict 不通过、required 0/2；这里的 2 是同一消息的执行和 handoff 机会。没有收到语义提案，不能把空状态分当模型质量；N1 没有评分或效果可比较。没有公开发言、新 Task、新 AgentTask，也不能验证本次授权兼容修复是否解决真实执行问题。

本次新增 1 次网络发送尝试、0 响应、0 已报告 usage，实际用量/供应商费用未知，并非实耗 0。累计计数为 6；已知实报仍为 32,359 tokens，旧 sequence1 与本次 sequence6 各保留 39,242 预算预留。因此 ledger charged_tokens 为 **110,843 = 32,359 已知 + 78,484 未知用量预留**，不是实际 token 总耗费。账本 `stop_reason=transport_exception_ConnectError`，`blocked_attempts=1`；旧记录全部保留。

完整 request、null response、network audit、失败 snapshot、preflight、source manifests 和 ledger 位于 `evaluation_runs_narrow_n11_20260915`。当前保持停止，不自动重试 N1、不清除停止状态；等待主任务决定后续诊断路线。
