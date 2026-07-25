from __future__ import annotations

from scripts.analyze_batch_comparison import _reliability, _score_group


def test_score_group_reports_repeat_variance_and_valid_quality() -> None:
    metrics = _score_group(
        [
            {"total_score": 80, "case_pass": True, "model_run_valid": True},
            {"total_score": 60, "case_pass": False, "model_run_valid": False},
            {"total_score": 70, "case_pass": False, "model_run_valid": True},
        ]
    )

    assert metrics["average_score"] == 70
    assert metrics["score_stddev"] == 8.16
    assert metrics["min_score"] == 60
    assert metrics["valid_rate"] == 0.6667
    assert metrics["valid_average_score"] == 75


def test_reliability_aggregates_calls_tokens_retries_and_latency() -> None:
    metrics = _reliability(
        [
            {
                "reliability": {
                    "llm_calls": 2,
                    "total_tokens": 300,
                    "fallback_calls": 1,
                    "failed_calls": 1,
                    "retry_count": 2,
                    "latencies_ms": [100, 300],
                }
            },
            {
                "reliability": {
                    "llm_calls": 1,
                    "total_tokens": 300,
                    "fallback_calls": 0,
                    "failed_calls": 0,
                    "retry_count": 1,
                    "latencies_ms": [200],
                }
            },
        ]
    )

    assert metrics == {
        "llm_calls": 3,
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 600,
        "tokens_per_call": 200.0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cache_miss_tokens": 0,
        "cache_observable_input_tokens": 0,
        "cache_metrics_observed_calls": 0,
        "cache_hit_calls": 0,
        "cache_hit_ratio": 0,
        "cache_request_hit_rate": 0,
        "cache_telemetry_coverage": 0.0,
        "fallback_calls": 1,
        "fallback_rate": 0.3333,
        "failed_calls": 1,
        "failed_call_rate": 0.3333,
        "retry_count": 3,
        "latency_p50_ms": 200.0,
        "latency_p95_ms": 290.0,
    }
