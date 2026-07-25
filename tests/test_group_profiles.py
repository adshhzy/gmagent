from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from gmagent.core_service import GMAgentCoreService
from gmagent.group_profiles import list_group_profiles, load_group_profile
from gmagent.schema import ChatMessageIn


class GroupProfileCatalogTest(unittest.TestCase):
    def test_catalog_contains_valid_distinct_profiles(self) -> None:
        profiles = list_group_profiles()

        self.assertGreaterEqual(len(profiles), 3)
        self.assertEqual(len({profile.id for profile in profiles}), len(profiles))
        for profile in profiles:
            self.assertTrue(profile.display_name)
            self.assertTrue(profile.members)
            self.assertEqual(
                len({member.id for member in profile.members}),
                len(profile.members),
            )

    def test_invalid_profile_id_is_rejected(self) -> None:
        with self.assertRaises(KeyError):
            load_group_profile("../.env")


class GroupProfileActivationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.core = GMAgentCoreService(
            db_path=Path(self.temp_dir.name) / "gmagent.db",
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_activation_creates_isolated_runtime_with_member_metadata(self) -> None:
        profile = load_group_profile("product_release_squad")
        snapshot = asyncio.run(self.core.activate_group_profile(profile))

        group = snapshot["group"]
        self.assertEqual(group["profileId"], profile.id)
        self.assertEqual(group["displayName"], profile.display_name)
        self.assertEqual(group["memberCount"], len(profile.members))
        decision_maker = next(
            member for member in group["members"] if member["id"] == "user-lin-yue"
        )
        self.assertTrue(decision_maker["decision_authority"])
        self.assertEqual(decision_maker["metadata"]["title"], "产品负责人")
        self.assertNotEqual(group["groupKey"], self.core.default_group_key)

    def test_stable_member_id_and_reset_behavior(self) -> None:
        profile = load_group_profile("incident_war_room")
        snapshot = asyncio.run(self.core.activate_group_profile(profile))
        group_key = snapshot["group"]["groupKey"]

        asyncio.run(self.core.ingest_legacy(
            ChatMessageIn(
                id="sim-message-1",
                author="宋杰（值班）",
                authorId="user-song-jie",
                text="今晚把支付错误率监控补齐。",
            ),
            group_key=group_key,
            force_mock=True,
        ))
        message = self.core.state(group_key)["messages"][0]
        self.assertEqual(message["authorId"], "user-song-jie")
        self.assertEqual(message["author"], "宋杰（值班）")

        retained = asyncio.run(self.core.activate_group_profile(profile, reset=False))
        self.assertEqual(len(retained["messages"]), 1)
        reset = asyncio.run(self.core.activate_group_profile(profile, reset=True))
        self.assertEqual(reset["messages"], [])


if __name__ == "__main__":
    unittest.main()
