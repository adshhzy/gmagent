from gmagent.semantic_policy import (
    classify_artifact_identities,
    classify_task_domain_families,
    classify_specific_domains,
    classify_work_domains,
    contextual_terminal_action_is_grounded,
    explicit_cancellation_target_is_grounded,
    extract_explicit_independent_work_label,
    extract_distinctive_identifiers,
    has_bundle_marker,
    looks_like_composite_bundle,
    looks_like_non_work_social_coordination,
    looks_like_task_deferral,
    resolve_composite_work_domains,
    scalar_is_grounded,
    semantic_ngram_containment,
    semantic_anchor_is_shared,
    semantic_texts_match,
    terminal_action_target_is_grounded,
)


def test_canonical_domains_are_consistent_across_profiles() -> None:
    text = "汇总影响证据、配置变更、止损步骤、观察指标和客户口径，形成处置包"
    bundle = classify_work_domains(text, profile="bundle")
    all_domains = classify_work_domains(text, profile="all")

    assert {"evidence", "change", "recovery", "observation", "communication"}.issubset(bundle)
    assert bundle.issubset(all_domains)
    assert looks_like_composite_bundle(text, domains=bundle)


def test_scalar_grounding_rejects_unmentioned_synthesized_package() -> None:
    assert scalar_is_grounded(
        "影响证据、变更对照和止损方案",
        "请汇总影响证据、变更对照和止损方案。",
    )
    assert not scalar_is_grounded(
        "事故处置、客户沟通、法务审批综合包",
        "客户口径先写一版。",
    )


def test_task_deferral_requires_execution_lifecycle_language() -> None:
    assert looks_like_task_deferral("事故复盘任务延期，不在故障恢复前启动")
    assert looks_like_task_deferral("客户培训先暂缓，等灰度完成再启动")
    assert not looks_like_task_deferral("请核对合同里的延期通知条款")
    assert not looks_like_task_deferral(
        "汇总北河失败调用问题；先不合并南江数据，避免对不上"
    )


def test_content_writing_is_a_communication_work_domain() -> None:
    assert "communication" in classify_work_domains(
        "持续跟踪科技峰会，产出洞察文章和软文",
        profile="all",
    )


def test_bundle_marker_ignores_negated_release_mode_and_secret_integrity() -> None:
    assert not has_bundle_marker("今晚不全量，10% 继续观察")
    assert not has_bundle_marker("群里不要出现完整 token")
    assert has_bundle_marker("把风险、指标和回滚条件收成一份完整处置包")


def test_incident_family_covers_hotfix_and_does_not_treat_notice_copy_as_marketing() -> None:
    text = (
        "排查支付重复扣款和订单积压，完成 P0 热修、补偿预算、"
        "客户分层通知文案及恢复验证"
    )

    assert classify_task_domain_families(text) == {"incident"}


def test_specific_domains_and_distinctive_identifiers_remain_precise() -> None:
    assert classify_specific_domains("SSO metadata 证书和 KMS 白名单") == {
        "identity_integration",
        "security_controls",
    }
    assert extract_distinctive_identifiers("checkout-pay v8.14 incident update") == {
        "checkout-pay"
    }


def test_schedule_is_a_distinct_canonical_work_domain() -> None:
    assert "schedule" in classify_work_domains(
        "把支付复盘会议从 14:00 挪到 16:30，参会人不变",
        profile="evidence",
    )
    assert "schedule" not in classify_work_domains(
        "整合支付事故影响证据、止损步骤和客户口径",
        profile="evidence",
    )


def test_shared_semantic_identity_policy_is_conservative_for_short_labels() -> None:
    assert semantic_ngram_containment("培训文档", "取消培训文档制作") == 1.0
    assert semantic_texts_match("会员档案迁移", "会员档案迁移切换包")
    assert not semantic_texts_match("培训文档", "会员档案迁移")
    assert semantic_anchor_is_shared(
        "新湖仓查询培训文档",
        "培训文档本期取消",
    )


def test_terminal_target_requires_same_clause_grounding() -> None:
    message = "质量看板并入迁移验收，不再单独做产品；培训文档取消。"

    assert terminal_action_target_is_grounded("培训文档", message)
    assert not terminal_action_target_is_grounded("会员档案迁移", message)
    assert explicit_cancellation_target_is_grounded("培训文档", message)
    assert explicit_cancellation_target_is_grounded("新湖仓查询培训文档", message)
    assert not explicit_cancellation_target_is_grounded("质量看板", message)


def test_contextual_terminal_action_recognizes_action_without_inventing_target() -> None:
    assert contextual_terminal_action_is_grounded("先不用查了，我选错账号了。")
    assert contextual_terminal_action_is_grounded("这个先暂停处理。")
    assert contextual_terminal_action_is_grounded("删掉，旧模板作废。")
    assert not contextual_terminal_action_is_grounded("先不用担心，我继续查。")


def test_composite_domain_families_disambiguate_shared_business_entities() -> None:
    migration = (
        "会员画像要从旧仓迁到新湖仓，先做 5% canary，"
        "验收后形成完整切换包。"
    )
    incident = (
        "支付成功率异常，失败订单和用户工单需要核定，"
        "整理变更、止损和客户口径形成处置包。"
    )
    campaign = "七夕营销活动要补齐人群、投放、优惠券、素材和预算。"

    assert classify_task_domain_families(migration) == {"delivery"}
    assert classify_task_domain_families(incident) == {"incident"}
    assert classify_task_domain_families(campaign) == {"marketing"}

    migration_domains = resolve_composite_work_domains(
        "会员画像数据迁移、测试验收、切换回滚、营销策略",
        evidence_text=migration,
    )
    assert {"data", "testing", "cutover"}.issubset(migration_domains)
    assert "marketing" not in migration_domains

    incident_domains = resolve_composite_work_domains(
        "失败订单、用户工单、变更对照、止损步骤、客户口径",
        evidence_text=incident,
    )
    assert {"change", "recovery", "communication"}.issubset(incident_domains)
    assert "data" not in incident_domains

    campaign_domains = resolve_composite_work_domains(
        "人群画像、投放策略、素材、预算与合规审查",
        evidence_text=campaign,
    )
    assert {"marketing", "budget"}.issubset(campaign_domains)
    assert "data" not in campaign_domains


def test_incident_family_recognizes_service_failure_and_jitter_language() -> None:
    assert classify_task_domain_families(
        "确认支付失败影响范围和变更关联，形成支付抖动处置包"
    ) == {"incident"}
    assert classify_task_domain_families(
        "接口不可用，需要核定影响并给出恢复步骤"
    ) == {"incident"}
    assert classify_task_domain_families(
        "支付成功率下降事故，核对客户端上线时间，形成止损和客户口径"
    ) == {"incident"}


def test_campaign_launch_words_do_not_imply_system_delivery_work() -> None:
    campaign = "把活动的数据、人群、玩法、预算、合规和上线缺口收成执行方案"
    assert classify_task_domain_families(campaign) == {"marketing"}
    assert classify_task_domain_families(
        "系统发布准入改成内部试点，验证后给出结论"
    ) == {"delivery"}
    assert "data" in classify_work_domains(
        "将会员画像从旧仓迁到新湖仓",
        profile="all",
    )


def test_non_work_social_coordination_requires_social_topic_and_interaction() -> None:
    assert looks_like_non_work_social_coordination(
        "楼下咖啡第二杯半价，有没有人一起拼单？"
    )
    assert looks_like_non_work_social_coordination(
        "咖啡到了，你的冰美式放打印机旁边了。"
    )
    assert not looks_like_non_work_social_coordination(
        "明天下午开发布复盘会议，谁一起参加？"
    )
    assert not looks_like_non_work_social_coordination(
        "午饭前把支付故障报告交付，谁来负责？"
    )


def test_independent_work_formation_requires_marker_and_artifact_identity() -> None:
    assert extract_explicit_independent_work_label(
        "我另外提一个培训文档任务，给运营讲新湖仓查询方式。"
    ) == "培训文档"
    assert extract_explicit_independent_work_label(
        "月底定价会还缺三家竞品收费方式，另做一份价盘分析。"
    ) == "价盘分析"
    assert extract_explicit_independent_work_label(
        "外部灰度前还要准备客户通知，包含限制和反馈入口。"
    ) == "客户通知"
    assert extract_explicit_independent_work_label(
        "迁移后还需要一个独立质量看板，展示空值率。"
    ) == "独立质量看板"
    assert extract_explicit_independent_work_label(
        "周五前还想顺手看五家竞品结账是否支持失败重试，公开流程截图就行。"
    ) == "竞品结账流程调研"
    assert extract_explicit_independent_work_label(
        "我也要一份付费转化漏斗，周五下班前，按支付方式切。"
    ) == "付费转化漏斗"
    assert extract_explicit_independent_work_label(
        "新增一项：企业客户管理员上手指南，文档-乔负责。"
    ) == "企业客户管理员上手指南"
    assert extract_explicit_independent_work_label(
        "新增一项：大促容量与降级预案，架构-秦负责。"
    ) == "大促容量与降级预案"
    assert extract_explicit_independent_work_label(
        "新增一项：夏季活动落地页与邮件素材，设计-姚负责。"
    ) == "夏季活动落地页与邮件素材"
    assert extract_explicit_independent_work_label(
        "顺带准备明天的协作产品竞品定价定位。"
    ) == "明天的协作产品竞品定价定位"
    assert extract_explicit_independent_work_label(
        "验收还要加入主键唯一性和回滚演练。"
    ) is None
    assert extract_explicit_independent_work_label(
        "另外请核对风险清单里的负责人。"
    ) is None
    assert extract_explicit_independent_work_label(
        "另外补一下方案中的验收口径。"
    ) is None
    assert extract_explicit_independent_work_label("帮我分析一下这个错误。") is None


def test_additive_calendar_change_is_an_independent_work_identity() -> None:
    assert extract_explicit_independent_work_label(
        "顺手把周五四点销售复盘挪到下周一十点半吧，人不变。"
    ) == "销售复盘"
    assert extract_explicit_independent_work_label(
        "另外把明天下午的版本评审会改到周五上午。"
    ) == "版本评审会"
    assert extract_explicit_independent_work_label(
        "顺手把这个任务的截止时间改到周五。"
    ) is None


def test_artifact_identity_is_narrower_than_shared_release_context() -> None:
    notice = classify_artifact_identities("智能搜索外部灰度客户通知")
    release = classify_artifact_identities("智能搜索内部试点发布准入综合交付包")

    assert "notification" in notice
    assert "notification" not in release
    assert classify_artifact_identities("迁移质量看板") == {"dashboard"}
