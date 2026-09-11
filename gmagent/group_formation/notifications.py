from __future__ import annotations

from .provisioning import GroupProvisioningService
from .schema import GroupProvisioningPlan


class GroupProvisioningOutboxNotifier:
    """Replayable plan updates for the host's existing IM outbox relay."""

    def __init__(self, service: GroupProvisioningService) -> None:
        self.service = service

    def __call__(self, plan: GroupProvisioningPlan) -> None:
        session = self.service.formation_service.get_session(plan.session_id)
        if not session.origin_group_key:
            # API-only clients consume the persisted plan through GET instead.
            return
        store = self.service.store
        group = store.load_group(session.origin_group_key)
        if group is None:
            raise LookupError("group_provisioning_origin_group_not_found")
        context = {
            "planId": plan.id,
            "sessionId": plan.session_id,
            "status": plan.status,
            "revision": plan.revision,
            "externalGroupId": plan.external_group_id,
            "groupKey": plan.group_key,
        }
        store.enqueue_once(
            session.origin_group_key,
            "im",
            "gm.collaboration.requested",
            {
                "schemaVersion": "1.0",
                "group": {
                    "groupKey": session.origin_group_key,
                    "tenantId": plan.tenant_id,
                    "platform": plan.platform,
                    "groupId": group["group_id"],
                },
                "sourceMessageId": plan.source_message_id,
                "mode": "group_message",
                "targetScope": "group",
                "content": self.service.render_plan_message(plan),
                "reason": "group_provisioning_progress",
                "reasonCodes": [f"group_provisioning_{plan.status}"],
                "confidence": 1.0,
                "groupProvisioningPlan": context,
                "specialScenario": {
                    "schemaVersion": "1.0",
                    "scenarioType": "collaboration.group_formation",
                    "moduleKind": "interactive",
                    "moduleVersion": "1.0.0",
                    "instanceId": plan.id,
                    "rootInstanceId": plan.session_id,
                    "phase": "provisioning",
                    "status": plan.status,
                    "revision": plan.revision,
                    "originGroupKey": session.origin_group_key,
                    "uiRenderer": "group_formation",
                },
            },
            dedupe_key=f"group-provisioning:{plan.id}:revision:{plan.revision}",
        )
