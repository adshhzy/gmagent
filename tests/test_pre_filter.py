from __future__ import annotations

import unittest

from gmagent.pre_filter import has_explicit_agent_handoff, prefilter_message
from gmagent.schema import ChatMessage


class ChinesePrefilterTest(unittest.TestCase):
    def message(self, text: str) -> ChatMessage:
        return ChatMessage(
            id="m1",
            groupId="prefilter-test",
            author="Alice",
            text=text,
            timestamp="2026-07-13T00:00:00Z",
        )

    def test_security_allowlist_blocker_is_analyzed(self) -> None:
        result = prefilter_message(
            self.message("现在还卡在安全组白名单，没有它不能连新副本；另外要观察报表延迟。")
        )

        self.assertTrue(result.should_analyze)
        self.assertIn("risk", result.matched_signals)
        self.assertEqual("high", result.priority)

    def test_pending_approval_is_analyzed(self) -> None:
        result = prefilter_message(self.message("当前还在等待法务审批，批准前不能上线。"))

        self.assertTrue(result.should_analyze)
        self.assertIn("approval", result.matched_signals)

    def test_short_acknowledgement_is_still_skipped(self) -> None:
        result = prefilter_message(self.message("收到"))

        self.assertFalse(result.should_analyze)

    def test_explicit_safety_threat_is_always_analyzed(self) -> None:
        result = prefilter_message(self.message("你再拖我就弄死你"))

        self.assertTrue(result.should_analyze)
        self.assertEqual("high", result.priority)
        self.assertIn("safety_threat", result.matched_signals)

    def test_named_agent_owner_assignment_is_a_handoff_signal(self) -> None:
        result = prefilter_message(self.message("由ReleaseAgent负责"))

        self.assertTrue(result.should_analyze)
        self.assertIn("owner", result.matched_signals)
        self.assertIn("agent_handoff", result.matched_signals)

    def test_capacity_statement_is_not_an_agent_handoff(self) -> None:
        text = "今天仓库额外只能处理 900 单，冷链订单不能转仓，普通件可以转到苏州仓。"
        result = prefilter_message(self.message(text))

        self.assertTrue(result.should_analyze)
        self.assertNotIn("agent_handoff", result.matched_signals)
        self.assertFalse(has_explicit_agent_handoff(text))

    def test_generic_capability_statements_are_not_agent_handoffs(self) -> None:
        for text in (
            "系统能处理每秒 1000 个请求。",
            "苏州仓可以接收普通件。",
        ):
            with self.subTest(text=text):
                self.assertFalse(has_explicit_agent_handoff(text))

    def test_explicit_agent_execution_is_a_handoff(self) -> None:
        text = "RecoveryAgent 可以开始执行恢复任务。"

        self.assertTrue(has_explicit_agent_handoff(text))
        self.assertIn(
            "agent_handoff",
            prefilter_message(self.message(text)).matched_signals,
        )


if __name__ == "__main__":
    unittest.main()
