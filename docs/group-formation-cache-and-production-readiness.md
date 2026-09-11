# 建群能力摘要缓存与生产接入检查

本轮新增静态能力摘要缓存、真实 PostgreSQL 的可选契约测试，以及只读部署检查脚本。它们不调用真实 IM，不将 Mock 测试通过视为生产平台验收。

## 能力摘要缓存

接入顺序必须是：读取当前目录 → 实时权限与安全过滤 → 本次候选召回 → 静态摘要缓存 → 拼接本次动态状态和对话输入。缓存不保存 LLM 回答、用户消息、权限判定、价格、负载、状态或执行配置，也不会向当前候选集合添加成员。

```python
from gmagent.group_formation.capability_cache import get_capability_summary_cache

summary = get_capability_summary_cache().summarize(
    eligible_candidates,
    directory_version=current_snapshot.version,
    # 仅宿主确知当前租户时提供；不可从自然语言或Agent名称猜测。
    tenant_id=authenticated_tenant_id,
)
```

返回 `agents`、`capability_catalog` 和 `cache_metrics`。`agents` 只含 ID、名称、描述、角色和能力等级；`status` 等动态信息必须每次从当前候选重新拼接。`cache_metrics` 供运行时观测使用，不作为模型理解内容。

缓存键包括目录版本、完整 Agent 内容指纹和租户分区。同一个版本号下修改能力、访问策略或其他目录内容也不会命中旧摘要。缓存值仅保存上述静态投影；原始目录配置只用于计算指纹，不进入缓存值或日志。返回值为独立副本，调用方修改不会污染后续请求。

没有 `tenant_id` 时，仅全局公开、没有指定访问者和权限要求的 Agent 可以缓存，其余条目当场生成摘要。当前解释器没有可信租户参数，采用这一保守模式；自带目录多为 tenant 可见条目，因此不会承诺默认配置下所有请求都能命中缓存。主干显式提供可信租户后，可以使用分区缓存；仍需在每次调用前执行实时访问检查。

| 配置 | 默认值 | 用途 |
| --- | --- | --- |
| `GM_GROUP_FORMATION_CAPABILITY_CACHE_ENABLED` | `true` | 关闭时全部现场投影 |
| `GM_GROUP_FORMATION_CAPABILITY_CACHE_TTL_SECONDS` | `300` | 固定生存期；命中不延长到期时间 |
| `GM_GROUP_FORMATION_CAPABILITY_CACHE_MAX_ENTRIES` | `512` | 每进程 LRU 条目上限 |
| `GM_GROUP_FORMATION_CAPABILITY_CACHE_MAX_BYTES` | `1048576` | 静态投影序列化字节预算，超大单项不缓存 |

这是有界的进程内性能缓存，不是持久状态。重启丢失缓存不影响正确性；多进程分别缓存。`stats()` 提供命中、未命中、旁路、淘汰、条目数和投影字节数，不返回租户或 Agent 标识。

## 真实 PostgreSQL 契约测试

测试文件为 `tests/test_group_provisioning_postgres.py`。默认跳过，必须同时显式启用 `GM_GROUP_PROVISIONING_PG_TESTS=1` 并提供独立的 `GM_GROUP_PROVISIONING_TEST_DATABASE_URL`。测试绝不回退到生产用的 `GM_AGENT_DATABASE_URL`。

通过宿主的安全配置方式设置测试数据库连接后运行：

```powershell
$env:GM_GROUP_PROVISIONING_PG_TESTS = "1"
.venv\Scripts\python.exe -m pytest -q tests/test_group_provisioning_postgres.py
```

数据库账号须有创建 schema 的权限。每个测试创建唯一的 `gm_provisioning_test_<随机值>` schema，连接只使用该 schema，结束后删除本次创建的同名 schema。不会清理 `public` 或用户已有 schema。应用表初始化和测试记录写入仅发生在这个独立命名空间。

覆盖两连接并发领取、`SKIP LOCKED`、租约过期后的旧 owner 写入拒绝、计划/任务/事件事务回滚，以及重复消息不重开已完成任务。这些测试使用本地 Mock 作为计划测试数据，不验证真实 IM 操作。没有运行真实数据库时必须报告 skipped，不能将 SQLite 的通过结果改写为 PostgreSQL 已验收。

## 只读 readiness 检查

```powershell
.venv\Scripts\python.exe scripts/check_group_formation_readiness.py --env-file .env
.venv\Scripts\python.exe scripts/check_group_formation_readiness.py --env-file .env --check-database
```

第一条只检查配置与依赖。第二条另外连接已配置 PostgreSQL，使用只读事务、5 秒连接超时和 5 秒语句超时检查连接及持久任务/outbox 表；它不自动建表、不创建群、不发送消息。输出只包含配置是否存在、依赖是否可用和错误类别，不打印连接串、账号密码或平台令牌。退出码 `2` 表示尚未证明生产就绪。

该命令的检查范围是基础配置和 PostgreSQL 只读探测。它不能仅凭 `GM_GROUP_PROVISIONING_MODE=external` 证明宿主实际注入了适配器，也无法证明 Worker 当前存活或平台调用已经通过实测。因此当前输出保留 `productionReady=false`，直到宿主完成独立的真实平台验收；这不是以配置标签替代外部验证的开关。

接入方仍须提供具体 IM 平台适配器、平台自身 I/O 超时、同键并发幂等或权威结果查询、当前身份授权校验，并在约定的测试租户完成真实建群、成员邀请、欢迎消息、故障恢复及终态通知验收。平台尚未指定时，这些项目明确为未验证。
