"""Bounded public search with private, short-lived context-scoped reuse.

Search providers receive query strings only. Tavily Extract receives registered public URLs.
"""
from __future__ import annotations

import copy
import ipaddress
import re
import time
from collections import OrderedDict
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx

from .context import digest
from .errors import ReplyError


def public_url(value):
    if not isinstance(value, str) or len(value) > 2048 or re.search(r"[\s\\\x00-\x1f]", value):
        return False
    try:
        url = urlsplit(value)
        host = (url.hostname or "").lower().rstrip(".")
        if url.scheme not in {"https", "http"} or url.username or url.password or url.port not in {None, 80, 443}:
            return False
        if "." not in host or host.endswith((".localhost", ".local", ".internal", ".test", ".invalid")):
            return False
        try:
            return ipaddress.ip_address(host).is_global
        except ValueError:
            return not re.fullmatch(r"[\d.]+", host) and not host.startswith("0x")
    except ValueError:
        return False


def check_query(query, context):
    # Reject, never rewrite, a proposed query containing known personal identifiers.
    names = {str(m.get("author") or "") for m in context["messages"]}
    if any(len(name) >= 2 and name in query for name in names) or re.search(
        r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}|(?<!\d)1[3-9]\d{9}(?!\d)|(?:sk-|tvly-)[\w-]{8,}|https?://|(?:localhost|127\.0\.0\.1)", query
    ):
        raise ReplyError("search_query_private", "检索词可能包含成员或敏感信息，请改用公开的技术或业务问题", 422)


class SearchGateway:
    def __init__(self, settings, *, transport=None):
        self.settings, self.transport = settings, transport

    def ensure_ready(self):
        if self.settings.search_provider not in {"tavily", "bocha"} or not self.settings.search_api_key:
            raise ReplyError("search_unconfigured", "联网检索尚未配置：请设置 REPLY_ASSIST_SEARCH_PROVIDER 和 REPLY_ASSIST_SEARCH_API_KEY，或关闭查资料选项", 503)

    async def fetch_page(self, source):
        """Provider extraction, never arbitrary direct network access from this host."""
        self.ensure_ready()
        if self.settings.search_provider != "tavily":
            raise ReplyError("page_unavailable", "当前搜索提供方未配置正文提取，请使用搜索片段或继续检索", 422)
        if not public_url(source["url"]):
            raise ReplyError("page_url_rejected", "该来源不是可读取的公开 URL", 422)
        try:
            async with httpx.AsyncClient(timeout=self.settings.search_timeout, follow_redirects=False, transport=self.transport) as client:
                async with client.stream("POST", "https://api.tavily.com/extract",
                    json={"urls": [source["url"]], "extract_depth": "basic", "format": "text"},
                    headers={"Authorization": "Bearer " + self.settings.search_api_key}) as response:
                    response.raise_for_status()
                    raw = bytearray()
                    async for chunk in response.aiter_bytes():
                        raw.extend(chunk)
                        if len(raw) > 1_000_000:
                            raise ReplyError("page_response_large", "网页正文超过读取预算", 502)
            import json
            items = json.loads(raw)["results"]
            item = next((x for x in items if x.get("url") == source["url"]), None)
            if not item or not isinstance(item.get("raw_content"), str) or not item["raw_content"].strip():
                raise ReplyError("page_empty", "没有取得该来源的可读正文", 422)
            content = item["raw_content"][:8000]
            return {**source, "id": "web-" + digest([source["url"], content])[:16],
                    "parent_id": source["id"], "content": content, "content_kind": "page_excerpt",
                    "truncated": len(item["raw_content"]) > len(content),
                    "retrieved_at": datetime.now(timezone.utc).isoformat()}
        except ReplyError:
            raise
        except httpx.TimeoutException:
            raise ReplyError("page_timeout", "读取网页正文超时", 504) from None
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            raise ReplyError("page_unavailable", "未能读取网页正文", 502) from None

    async def search(self, query, freshness):
        self.ensure_ready()
        provider = self.settings.search_provider
        if provider == "tavily":
            url = "https://api.tavily.com/search"
            body = {"query": query, "search_depth": "advanced", "max_results": 4,
                    "include_answer": False, "include_raw_content": False, "include_published_date": True}
            if freshness != "any":
                body["time_range"] = freshness
        else:
            url = "https://api.bochaai.com/v1/web-search"
            body = {"query": query, "summary": True, "count": 4,
                    "freshness": {"any": "noLimit", "day": "oneDay", "week": "oneWeek", "month": "oneMonth", "year": "oneYear"}[freshness]}
        try:
            async with httpx.AsyncClient(timeout=self.settings.search_timeout, follow_redirects=False, transport=self.transport) as client:
                # Cap decoded body size too: a provider must not exhaust the worker memory.
                async with client.stream("POST", url, json=body,
                    headers={"Authorization": "Bearer " + self.settings.search_api_key}) as response:
                    response.raise_for_status()
                    raw = bytearray()
                    async for chunk in response.aiter_bytes():
                        raw.extend(chunk)
                        if len(raw) > 1_000_000:
                            raise ReplyError("search_response_large", "检索返回内容过大，请缩小问题范围", 502)
            import json
            data = json.loads(raw)
            if provider == "tavily":
                items = data["results"]
            else:
                if data.get("code") != 200:
                    raise ReplyError("search_unavailable", "检索服务暂不可用，请稍后重试", 502)
                items = data["data"]["webPages"]["value"]
            if not isinstance(items, list):
                raise ValueError("invalid results")
            sources = []
            for item in items[:4]:
                link = item.get("url", "")
                content = item.get("content") if provider == "tavily" else item.get("summary") or item.get("snippet")
                if not public_url(link) or not isinstance(content, str) or not content.strip():
                    continue
                sources.append({"id": "web-" + digest([link, content])[:16], "url": link,
                    "title": str(item.get("title") or item.get("name") or link)[:300], "content": content[:3000],
                    "published_at": str(item.get("published_date") or item.get("datePublished") or "")[:100],
                    "retrieved_at": datetime.now(timezone.utc).isoformat(), "content_kind": "search_excerpt", "provider": provider})
            return sources
        except ReplyError:
            raise
        except httpx.TimeoutException:
            raise ReplyError("search_timeout", "联网检索超时，原稿已保留；可重试或关闭查资料选项", 504) from None
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            raise ReplyError("search_unavailable", "联网检索未成功，原稿已保留；请检查配置或稍后重试", 502) from None


class ResearchCache:
    def __init__(self, ttl=900, clock=time.time):
        self.ttl, self.clock, self.entries = ttl, clock, OrderedDict()

    def key(self, principal, group, stamp):
        return (principal.tenant_id, principal.user_id, principal.scope_version, group, stamp)

    def get(self, key):
        entry = self.entries.get(key)
        if entry and entry["expires_at"] > self.clock():
            self.entries.move_to_end(key)
            return copy.deepcopy(entry)
        self.entries.pop(key, None)
        return None

    def put(self, key, queries, freshness, sources):
        ttl = min(self.ttl, 60 if freshness == "day" else 900)
        entry = {"queries": queries, "freshness": freshness, "sources": sources,
                 "expires_at": self.clock() + ttl}
        self.entries[key] = copy.deepcopy(entry)
        self.entries.move_to_end(key)
        while len(self.entries) > 128:
            self.entries.popitem(last=False)
        return entry

    def clear_user(self, principal):
        for key in list(self.entries):
            if key[:2] == (principal.tenant_id, principal.user_id):
                del self.entries[key]
