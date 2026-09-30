# 卡片内容独立反例集

`card_content_cases.json` 是四个合成场景、四个检查点的补充集，AI 草拟标注待人工复核。它独立于既有 `cases.json`，不修改既有黄金答案。本次运行真实投影器和前端共享卡片读取/布局函数，不新增上游 LLM 状态提取，不连接或回放原数据库，不代表真实群聊准确率或用户实验结论。

## 覆盖范围

- 缺少结构化阻塞原因，但依赖记录中存在具体等待条件：呈现原话近况和带来源限定的依赖。
- 缺少结构化原因，只有近期原话：呈现标为“最近关联原话”的近况，重复关注带主动省略，不能升级为已确认原因。
- 旧风险已解除：不继续展示旧风险或通用关注带，保留最近进展原话。
- 没有任何相关证据：保留安全缺省提示，不编造原因，但仍计入空泛提示。

## 新指标

`card_generic_attention_rate` 的分母是实际观察到的未终结卡片数；已完成、已取消、已替代卡片不计入。分子为精确匹配注册通用模板的关注提示，或关注带为空且摘要也为空/已知缺省内容。具体摘要配空关注带不算空泛；带来源限定的原话不按模板内容误判。无卡片观测或母集为空时为 N/A。它检测已知缺省模板，不是所有低信息密度文本的语义评分。

`card_key_fact_coverage` 的分母是独立标注的 `gold.workstreams[].cardFacts` 数；分子是在指定 `summary` 或 `attention` 表面完整匹配允许文本别名、且满足可选来源标签的事实数。缺失预测仍保留分母；无标注或无卡片观测为 N/A。字段示例：

```json
{"id":"current","surface":"summary","values":["审批已通过，接下来按计划布场。"],"summaryLabels":["最近关联原话"]}
```

该指标只评估传给卡片的完整内容，不是“屏幕上完整可见”指标，也不把引用当成已确认业务状态。`blocker_reason_coverage` 独立评估已结构化的原因展示：需要 `blockingReason` 字段，不将原话、依赖或风险线索算作原因提取成功。卡片更有用不等于上游原因识别覆盖率提高。

## 观测与复现

在项目根目录执行（输出目录不可与已有报告重复）：

```powershell
.\.venv\Scripts\python.exe scripts/evaluate_visualization.py --dataset visualization_eval/card_content_cases.json --output-dir outputs/visualization_eval/card-content-20260909
```

生成 `report.json`、`report.md` 和 `observations.json`。观察器保留旧 `briefs`，新增 `cards[].cardContent` 完整前端输入；`cards[].textLayout` 单独记录生产折行函数的 headless 估算行和截断标记：摘要宽 296 / 14px / 2 行（无关注带时 4 行），关注宽 268 / 13px / 2 行。它不启动浏览器、不使用真实浏览器字体测量，因此明确标为 `headless_card_text_layout_proxy`，不能声称测量了屏幕像素、视觉阅读效果或真实性能。报告保留相关源码指纹。

预期产品契约：卡片关键事实 4/4，通用空泛提示 1/4（无证据场景），结构化阻塞原因 0/2（有用线索未被结构化）。这些是本合成集的确定性结果，不是发布质量门槛。
