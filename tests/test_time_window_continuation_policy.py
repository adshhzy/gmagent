from gmagent.orchestration_evaluation_service import TIME_WINDOW_CONTINUATION_ENABLED


def test_time_window_continuation_is_hard_disabled():
    """A recent Agent reply cannot authorize a new no-mention execution."""

    assert TIME_WINDOW_CONTINUATION_ENABLED is False
