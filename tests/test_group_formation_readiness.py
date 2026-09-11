from __future__ import annotations

from scripts.check_group_formation_readiness import check_readiness


def test_missing_configuration_and_mock_never_report_production_ready():
    report = check_readiness({})
    assert report["status"] == "not_ready"
    assert report["productionReady"] is False
    assert report["checks"]["postgresReadOnlyProbe"] == "not_checked"
    assert report["checks"]["externalIMAdapter"] == "mock_only"


def test_configured_external_label_is_not_evidence_and_credentials_are_not_printed():
    report = check_readiness({
        "GM_AGENT_DATABASE_URL": "postgresql://user:credential-secret@private-host/app",
        "GM_GROUP_PROVISIONING_MODE": "external",
    })
    assert report["productionReady"] is False
    assert report["checks"]["externalIMAdapter"] == "host_injection_unverified"
    assert "credential-secret" not in str(report)
    assert "private-host" not in str(report)
