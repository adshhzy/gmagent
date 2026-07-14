from __future__ import annotations

import unittest

from gmagent.pre_filter import prefilter_message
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


if __name__ == "__main__":
    unittest.main()
