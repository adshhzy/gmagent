// Cache only pages from the same source, group, snapshot and workstream.
export function createHistoryLoader(fetcher = (...args) => fetch(...args)) {
  const entries = new Map();
  const key = (context) => JSON.stringify([context.sourceId, context.groupKey, context.stateToken, context.workstreamId]);
  function entry(context) {
    const id = key(context);
    if (!entries.has(id)) {
      if (entries.size >= 32) entries.delete(entries.keys().next().value);
      entries.set(id, { versions: [], loaded: false, loading: false, error: "", nextCursor: null });
    }
    return entries.get(id);
  }
  async function load(context) {
    const item = entry(context);
    if (item.loading || (item.loaded && !item.nextCursor)) return item;
    item.loading = true;
    item.error = "";
    try {
      const params = new URLSearchParams({ workstreamId: context.workstreamId, expectedSourceId: context.sourceId,
        expectedStateToken: context.stateToken, limit: "20" });
      if (item.nextCursor) params.set("cursor", item.nextCursor);
      const response = await fetcher(`/api/v1/groups/${encodeURIComponent(context.groupKey)}/business-history?${params}`, { headers: { Accept: "application/json" } });
      if (!response.ok) throw new Error(response.status === 409 ? "群聊状态已更新，请刷新脑图后查看历史。" : "历史加载失败，请重试。");
      const page = await response.json();
      if (page.sourceId !== context.sourceId || page.stateToken !== context.stateToken || page.workstreamId !== context.workstreamId) {
        throw new Error("历史版本不匹配，请刷新脑图。");
      }
      const unique = new Map([...item.versions, ...page.versions].map((version) => [version.id, version]));
      Object.assign(item, page, { versions: [...unique.values()].sort((a, b) => a.revision - b.revision), loaded: true });
    } catch (error) {
      item.error = error.message;
    } finally {
      item.loading = false;
    }
    return item;
  }
  return { entry, load, key };
}
