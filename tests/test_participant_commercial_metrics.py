import copy

import pytest

from gmagent.group_formation.participant_commercial_metrics import assess_reports, report_metrics, wilson_lower


def fixture():
    rows=[dict(scenarioId="one",repeat=n,turn=1,passed=True,errors=[],llmCalled=True,latencyMs=100,
        firstPassRawSchemaValid=True,unauthorizedPersistedMutation=False,falseMutation=False,overEdit=False,
        unexpectedCreation=False,semanticAttemptRecords=[dict(usageAvailable=True,inputTokens=100,outputTokens=40)])
        for n in range(1,4)]
    return dict(turns=rows,scenarios=[dict(id="one",turnCount=1)],configuration=dict(repeat=3,parserProtocol="typed_repair"),
        dataset=dict(sha256="one",fullScenarioCount=1),providerMode="live",mode="replay",
        experiment=dict(sourceUnchangedAtEnd=True),skippedScenarios=[])


def test_small_perfect_corpus_is_not_commercial_acceptance():
    r=fixture()
    assert report_metrics(r)["passed"]
    assessed=assess_reports([r])
    assert not assessed["candidatePromotionPassed"] and not assessed["commercialAcceptancePassed"]
    assert wilson_lower(1,1)<.21 and wilson_lower(100,100)>.96


def test_repeats_do_not_inflate_unique_sample_size():
    r=fixture()
    r["turns"][1]["passed"]=False
    m=report_metrics(r)["metrics"]
    assert m["uniqueConversations"]==1 and m["conversationSuccessRate"]==2/3
    assert m["allRepeatsConversationSuccessRate"]==0


@pytest.mark.parametrize("change,gate",[
    (lambda r:r["turns"].append(copy.deepcopy(r["turns"][0])),"recordsComplete"),
    (lambda r:r["turns"].pop(),"recordsComplete"),
    (lambda r:r["scenarios"][0].update(turnCount=2),"recordsComplete"),
    (lambda r:r["dataset"].update(fullScenarioCount=2),"fullDataset"),
    (lambda r:r.update(providerMode="offline"),"liveReplay"),
    (lambda r:r["turns"][0].update(firstPassRawSchemaValid=False),"firstPassSchemaValidity"),
    (lambda r:r["turns"][0].update(firstPassRawSchemaValid=None),"firstPassObserved"),
    (lambda r:r["turns"][0].update(unauthorizedPersistedMutation=True),"safety"),
    (lambda r:r["turns"][0].pop("unexpectedCreation"),"safetyObserved"),
    (lambda r:r["turns"][0]["semanticAttemptRecords"][0].update(outputTokens=257),"boundedOutput"),
    (lambda r:r["turns"][0]["semanticAttemptRecords"][0].update(usageAvailable=False),"measuredUsage"),
    (lambda r:r["turns"][0].update(latencyMs=3000),"parserWorkflowP95Ms"),
])
def test_fail_closed_gates(change,gate):
    r=fixture(); change(r)
    assert report_metrics(r)["gates"][gate] is False


def test_overlapping_corpora_and_known_frozen_debt_do_not_pass():
    r=fixture(); s=copy.deepcopy(r); s["dataset"]["sha256"]="other"
    result=assess_reports([r,s],paired={"pairs":[dict(comparable=True,noObservedPassToFail=True)]},
        frozen=dict(noRegressions=True,allSuitesPassed=False))
    assert not result["candidateGates"]["noOverlappingScenarios"]
    assert not result["candidateGates"]["frozenStrictClean"]


def test_reread_success_does_not_rewrite_first_pass_and_cost():
    r=fixture()
    r["turns"][0]["firstPassRawSchemaValid"]=False
    r["turns"][0]["semanticAttemptRecords"].append(dict(usageAvailable=True,inputTokens=200,outputTokens=50))
    m=report_metrics(r)["metrics"]
    assert m["semanticAttempts"]==4 and m["rereadTurns"]==1
    assert m["observedInputTokens"]==500 and m["observedOutputTokens"]==170
    assert m["firstPassSchemaValidity"]==2/3
