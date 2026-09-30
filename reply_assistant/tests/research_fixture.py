"""Fixed, manually paraphrased reference for tests; NOT live search results.

Meaning checked against RFC 9110 section 9.2.2 on 2026-09-16:
https://www.rfc-editor.org/rfc/rfc9110.html#section-9.2.2
"""
import copy
from reply_assistant.errors import ReplyError

SOURCE = {"id": "web-rfc9110", "url": "https://www.rfc-editor.org/rfc/rfc9110.html#section-9.2.2",
          "title": "RFC 9110 §9.2.2（测试固定摘译）",
          "content": "客户端不应自动重试非幂等方法的请求，除非能够确认该请求的实际语义是幂等的，或能够确认原请求从未被应用。幂等请求在读取响应前遇到通信故障时，可以自动重试。",
          "published_at": "2022-06", "retrieved_at": "2026-09-16T00:00:00+00:00",
          "content_kind": "curated_test_excerpt", "provider": "recorded-document-fixture"}


class RecordedSearch:
    def __init__(self):
        self.calls = []

    def ensure_ready(self):
        pass

    async def search(self, query, freshness):
        self.calls.append((query, freshness))
        return [copy.deepcopy(SOURCE)]

    async def fetch_page(self, source):
        raise ReplyError("page_unavailable", "固定资料测试没有网页正文，只提供标注为测试摘译的片段", 422)
