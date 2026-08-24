from gmagent.conversation_routing import normalize_redis_url


def test_bare_redis_endpoint_is_normalized() -> None:
    endpoint = "redis.internal:6379/0"
    assert normalize_redis_url(endpoint) == "redis://redis.internal:6379/0"


def test_explicit_redis_scheme_is_preserved() -> None:
    endpoint = "rediss://redis.internal:6380/0"
    assert normalize_redis_url(endpoint) == endpoint
