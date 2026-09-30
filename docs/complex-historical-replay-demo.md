# 复杂长群聊：四场景完整历史回放

2026-09-14 新增：当前重点、外环证据分层、按议题/变化点回顾及相邻记录对照。默认播放方式已改为“关键记录变化”；需要每句都停留时请选择“完整逐句”。详见 [阅读体验第一阶段说明](visualization-reading-upgrade.md)。以下导出数据与原始验收记录保留。

## 入口与操作

[打开长群聊回放](http://127.0.0.1:3035/visualization-replay)，刷新已有页面后，在顶部“回放场景”选择案例。上一句、下一句、进度条和自动播放共用同一张环图；点击内环意图或外环原话查看详情。需要更大空间可点“单独打开这一刻的脑图”。

链接会随案例和句数同步更新，刷新或收藏后能回到相同位置。回放内嵌画布去掉重复的群组导航和页头，避免窄窗口裁掉环图；单独打开的脑图仍保留完整导航。

| 案例 | 规模 | 重点观察 |
| --- | --- | --- |
| [Orbit CRM 迁移](http://127.0.0.1:3035/visualization-replay?case=crm_historical) | 37 句、7 人、5 线 | 数据迁移、安全验收、UAT、培训、切换；一个税率缺陷如何影响上线放行 |
| [Aurora 新品上市](http://127.0.0.1:3035/visualization-replay?case=aurora_historical) | 37 句、7 人、5 线 | 包材、门店培训、预算、直播、标签合规；追加达人活动但不增加预算总额 |
| [Lumen Home Beta](http://127.0.0.1:3035/visualization-replay?case=lumen_historical) | 37 句、7 人、5 线 | 固件、试产、App 审核、用户招募、履约；仓库准备好了不等于可以发货 |
| [HC Developer Day](http://127.0.0.1:3035/visualization-replay?case=hc_historical) | 40 句、8 人、5 线 | 保留已有活动筹备示例；40 帧图输入与旧回放副本逐项相同 |

共 151 帧，其中本次新增 111 帧。每一帧来自该句当时保存的完整快照，不是从最终脑图删掉后面的原话。四个案例第 1～6 句的轨迹数依次为 0、1、2、3、4、5；后续跟进保持在对应议题中。

## 推荐演示停点

### Orbit CRM：建议 3 分钟

- 1 → 6：分工逐步形成五条轨迹；第 7 句闲聊不新增任务。
- [第 13 句](http://127.0.0.1:3035/visualization-replay?case=crm_historical&turn=13)：迁移范围、去重口径、权限与容量优先级一起明确，实际保存的四条任务记录变化。
- 15 → 17 → 21：权限修复与容量问题逐步推进；核对业务放行和任务生命周期是否被正确区分。
- [第 26～27 句](http://127.0.0.1:3035/visualization-replay?case=crm_historical&turn=26)：合同审批后税率被回写为 13%，UAT 不能签；下一句同时更新 UAT 与切换记录。
- 30 → 37：区分“切换准备就绪”和“获得最终 go/no-go 放行”。第 32、33 句没有任务内容变化，不虚构新增进展。

### Aurora：建议 3 分钟

- 8 → 15：深蓝杯盖断货，改雾银、分批到仓；方案变化不应变成另一个无关任务。
- [第 19～20 句](http://127.0.0.1:3035/visualization-replay?case=aurora_historical&turn=19)：集中确认五条线，预算由申报 148 万到最终批准 145 万。
- 22 → 23：标签等待新批次过敏原声明，直播网络风险解除；不同议题不能共用一个笼统“受阻”。
- 26 → 28：达人追加 4 万，要求从长尾投放调剂；总额仍为 145 万。第 26 句原运行没有修改任务记录，第 27、28 句才有更新。
- 29 → 31 → 37：包材入仓、培训未完、合规文件仍缺，观察并行议题的不同进度。
- [第 32 句](http://127.0.0.1:3035/visualization-replay?case=aurora_historical&turn=32)：原运行把“我准备发周报”转到周报收集专用流程，因缺少项目参数请求补充。完整保留该帧，页面明确说明；不能把它称为普通意图识别成功。

### Lumen：建议 3 分钟

- 8 → 14：待机重启、回退蓝牙库、重启 72 小时长稳测试；问题缓解不等于测试完成。
- 9 → 15 → 20：适配器缺料，备选供应商通过核验，试产继续。
- [第 21 句](http://127.0.0.1:3035/visualization-replay?case=lumen_historical&turn=21)：原话说序列号绑定已解除卡点，但原模型调用存在失败记录，没有任务内容变化。回放保留原话和旧状态并提示失败，不重写成成功帧。
- [第 23～26 句](http://127.0.0.1:3035/visualization-replay?case=lumen_historical&turn=23)：iOS 隐私说明退回，再明确“可打包、不能正式出库”，观察跨议题依赖。
- 27 → 31 → 37：试产和招募收尾、固件长稳尚未完成、履约等 App 审核与产品放行，检查系统实际承接而非只看原话措辞。

## 解释口径与边界

这些是此前运行过真实模型的**合成口语群聊**，不是来自真人的聊天实录。原运行包含批量上下文，此回放展示历史已提交状态，采用当前版本重新投影；不等同于严格逐句因果识别测评，也没有人工裁定的准确率分数。

历史快照完整不代表识别全部正确。Lumen 第 21 句原调用失败、Aurora 第 32 句转入专用澄清流程，均保留并明确展示。左侧“任务记录变化”比较保存记录的业务内容字段，revision 或时间戳单独变化不计数；这不是新版业务事实事件数量。未产生记录变化的发言仍进入外环，但不会补造意图或证据关联。

## 隔离、核验与重建

- 原库仍为 `D:/dev/MAOS/gmagent/data/gmagent.db`（`source-1c3f7739e158c1db`）；四个源群的最终快照指纹在导出后再次核验一致。
- 新集合是独立副本 `outputs/visualization_replay/20260911-complex-long-chats-v1/recording.db`，身份 `source-d7554383ca473148`。
- `3035` 从原 HC 单案例副本切换为此四案例副本；旧 HC 副本仍保留。没有改变 `3030`、`3032`、`3033` 的数据库或重启其服务。
- 选择清单：`visualization_eval/historical_replay_collection_v1.json`；每个来源固定群 ID 和最终快照指纹，发生变化则拒绝导出。
- 审计：新副本同目录 `audit.json`，含每案例来源、每帧原回执/快照指纹、原话数、轨迹数、内容变化数与处理路径统计。
- 151 帧真实 HTTP 检查通过：原话数量等于句数、当前句可用、无截断、群与消息身份相符。40 帧 HC 图输入与旧录制完全相同。
- 本次新模型调用 0、任务派发 0。没有改源数据、`.env`、模型逻辑或历史积压调度。
- 67 项 Python 定向测试、48 项前端定向测试通过，资源构建成功。浏览器验收是实际页面抽查，不是 151 帧逐张视觉验收或帧率测评。

导出器只接受新的输出目录，不覆盖已有录制：

```powershell
.\.venv\Scripts\python.exe scripts/prepare_historical_visualization_replay.py --source-db data/gmagent.db --collection visualization_eval/historical_replay_collection_v1.json --output outputs/visualization_replay/NEW_COLLECTION_NAME
```

启动当前集合沿用既有 profile 名称，以兼容启动入口：

```powershell
& .\scripts\start_visualization_profile.ps1 -Manifest D:\dev\MAOS\gmagent\visualization_eval\preview_profiles.local.json -Profile hc-historical
```
