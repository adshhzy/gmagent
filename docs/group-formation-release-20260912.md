# 自然语言建群：2026-09-12 群名修复补丁

后续连续交互、用途/人选追问与待处理要求逐项撤回见 [同日优化补丁](group-formation-recovery-release-20260912.md)。本文保留群名修复当时的范围与测评，不作为后续版本的全量成绩。

交付分支：`codex/group-formation-integration-20260911`，在初始交付 `5b597046` 上增量更新。本补丁不增加对主干新版意图识别的依赖。

集成入口：[最新集成手册](group-formation-integration-current.md) · [API 参考](group-formation-api-current.md) · [GF-13 回归契约](group-formation-regression-contracts.md)。

## 改动范围

- 名称提取、修改和起名：支持首次“叫某某的群”、名称引号、语气词、英文逗号与换行；不把名字里的成员、Agent、数量或生命周期词当命令，不把新名称当另一草稿的地址。
- 名称与用途独立，新增 `nameSource=legacy/default/explicit/suggested`。同值显式命名仍升级来源；旧草稿不猜测来源、不自动覆盖旧名，不批量修改已创建群名。
- 新写入群名为 1–40 字符，超长整批拒绝、不截断、不顺带执行其他操作；名称待办保存尚未处理的人选或不透明要求，后续改名只解除名称部分。
- 普通起名复用已有用途本地建议；复杂语义可在已有小解析调用内通过受限 `set/name/suggest` 生成建议。只有本轮明确授权时才允许建议值不逐字出现在原文，其他操作的证据规则不放宽。
- 增加 170 项专项测试、3 个合成诊断/冒烟脚本，更新 API、集成说明及回归约束。

业务改动只涉及 `gmagent/group_formation/` 内 5 个文件：`participant_names.py`（新增）、`participants.py`、`participant_operations.py`、`participant_pending.py`、`continuation.py`。未带入开发工作区中无关的通用意图、任务策略、可视化及共享宿主改造。

## 验证证据分层

发布目录复测（本分支，不借用开发工作区未提交的业务代码）：

- 建群相关全量 pytest：2225 通过、3 个 PostgreSQL 环境测试跳过；[JUnit](../reports/group-formation-name-release-regression.xml)。
- 预算与异步宿主补充测试：63 通过、1 个已有实验传输能力跳过；[JUnit](../reports/group-formation-name-release-host-tests.xml)。
- 前端卡片/状态 Node 测试：24/24。
- 冻结门禁：`noRegressions=true`；core 98/99、boundaries 91/93、历史修复集 28/28；[门禁报告](../reports/group-formation-name-release-gate.json)。

开发修复阶段验证：连续交互 27/27、强制真实 LLM 对照 12例×2次=24/24 状态契约通过、已加载模拟器 6/6 步接口验收（含成员编辑及最终 Mock 群名）。详见 [修复验证快照](../reports/20260912_group_name_fix_validation.md)。发布目录中的建群领域文件与该验证版本一致；本次上传未另外调用真实 LLM、创建模拟群或启停服务。

旧语料的 3 个严格失败和 2 个执行器不支持场景继续保留，`allSuitesPassed=false`。PostgreSQL 环境跳过与上述历史语义失败属于不同层，不能当作通过。少量 LLM 对照不等于总体语言准确率 100% 或生产 IM 邀请验收。

## 集成注意

客户端请完整保留 `nameSource` 和名称待办字段，并始终使用返回的最新 `revision`；成员编辑与卡片读取同一份持久草稿。尚未解析的复杂余项需明确撤回后重新提交，不能用“确认建群”绕过。

原分支的生产限制未改变：participant 路径仍为 Mock 创建，真实 IM 创建/邀请、企业通讯录权限、BFF 鉴权和交付幂等仍需宿主专项接入。请勿将演示启动器的 development/Mock 配置用于生产。

不提交 `.env`、数据库、通讯录快照、服务日志、临时工作区或整个历史报告目录。随包证据均为公开合成测试；包含初始 LLM 失败对照，未只挑选成功结果。JUnit 仅将跳过说明中的本机绝对源码路径脱敏为相对路径，测试身份、跳过原因和结果计数保持不变。

## 复跑

环境准备与全量命令见 [初始交付说明](group-formation-release-20260911.md#复现命令)。发布检查使用同一组命令，将报告输出名设为 `group-formation-name-release-*` 即可。诊断脚本说明会明确是否实际调用 LLM、是否在本机模拟器创建合成 Mock 群，不能把脚本成功当作真实邀请成功。
