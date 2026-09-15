# N1.1 首请求传输失败及同端点直连恢复

冻结候选fc22518f0dd3de8ac962617f34481a5268b385ab；生产未再修改。

旧evaluation_runs_narrow_n11_20260915首个OFF请求sequence6在5014.473ms返回ConnectError，无HTTP响应或usage；后续自动重试被熔断器阻断，没有第二次物理POST。N1未开始。

主任务进行了两个不含凭证、不调用生成模型的GET诊断：

- 默认传输使用Windows已配置代理127.0.0.1:7897，请求官方https://api.deepseek.com/models仍ConnectError，5.125秒。
- 同一官方路径，仅诊断client禁用环境代理，返回HTTP401，0.859秒。该未认证响应证明直连可达，不代表API Key已验证或模型准确率。

已向用户披露：新独立attempt仅评测进程设置NO_PROXY=api.deepseek.com，两臂一致，不改系统代理、模型、端点或生成配置。
新证据目录evaluation_runs_narrow_n11_direct_20260915，继承count6、实报32359、两个未知请求预留78484，总计110843预算占用；不是实际计费总token。
旧失败证据和停机账本保持只读，不混入新配对分母。新时延仅作同直连路径的OFF/N1比较，与先前代理路径时延不可直接归因于代码。
原180次/3M预算、180秒超时、首对后审计及其他门禁不变。
