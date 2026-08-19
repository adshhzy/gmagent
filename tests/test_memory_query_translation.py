from gmagent.memory_query_translation import translate_memory_queries


def test_responsibility_overview_keeps_original_model_rewrite_and_expands_evidence():
    result = translate_memory_queries(
        original_query="汇总一下我负责的所有事情",
        model_queries=["Aurora 和 Borealis 当前工作进展"],
        query_class="responsibility_overview",
        dimensions=[],
    )

    assert result.search_queries[0] == "汇总一下我负责的所有事情"
    assert "Aurora 和 Borealis 当前工作进展" in result.search_queries
    assert any("阻塞" in item and "交付物" in item for item in result.search_queries)
    assert {"status", "owner", "blockers", "next_steps"}.issubset(result.dimensions)


def test_vague_reference_is_exposed_without_inventing_an_entity():
    result = translate_memory_queries(
        original_query="把上次的那个方案发给我",
        model_queries=["电子屏蓝区上线方案"],
        query_class="artifact_lookup",
        dimensions=["artifact"],
    )

    assert result.search_queries == (
        "把上次的那个方案发给我",
        "电子屏蓝区上线方案",
    )
    assert "那个" in result.unresolved_references
    assert "上次的" in result.unresolved_references
