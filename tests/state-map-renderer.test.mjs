import test from 'node:test';
import assert from 'node:assert/strict';
import { StateMapRenderer } from '../web/state-map-panel.js';
import { buildWorkstreamCardContent } from '../web/workstream-brief.js';

function payload(group) {
  return {rootId:group,nodes:[{id:group,kind:'group',label:group},{id:group+'-work',kind:'workstream',label:group+' work',canonicalStatus:'confirmed',data:{}}],
    layoutEdges:[{id:group+'-layout',source:group,target:group+'-work',kind:'contains'}],
    relationEdges:[{id:group+'-relation',source:group,target:group+'-work',kind:'depends_on'}]};
}

test('reset discards old group payload before layout switch', async () => {
  globalThis.ResizeObserver = class {observe() {}};
  const container = {replaceChildren() {},clientWidth:800,clientHeight:600};
  const renderer = new StateMapRenderer(container,()=>{});
  renderer.payload = payload('old');
  renderer.reset();
  let calls = 0;
  renderer.render = async () => { calls += 1; };
  await renderer.setLayoutMode('orbit');
  assert.equal(renderer.payload, null);
  assert.equal(calls, 0);
});

test('late old render cannot add old relation edges into a new group graph', async () => {
  globalThis.ResizeObserver = class {observe() {}};
  globalThis.window = {GMAgentG6:{Graph:class {}}};
  const renderer = new StateMapRenderer({replaceChildren(){},clientWidth:800,clientHeight:600},()=>{});
  let release;
  const deferred = new Promise(resolve => {release=resolve;});
  const graphs=[];
  renderer.createGraph=()=>{
    const index=graphs.length;
    const graph={edges:[],setData(){},render:async()=>{if(index===0) await deferred;},addEdgeData(edges){this.edges.push(...edges);},draw:async()=>{},fitView:async()=>{},setElementState:async()=>{},destroy(){}};
    graphs.push(graph); renderer.graph=graph;
  };
  const oldRender=renderer.render(payload('old'));
  renderer.reset();
  await renderer.render(payload('new'));
  release(); await oldRender;
  assert.deepEqual(graphs[1].edges.map(edge=>edge.id),['new-relation']);
  assert.equal(renderer.payload.rootId,'new');
});

function multiWorkstreamPayload() {
  return {
    rootId: 'group',
    nodes: [
      {id: 'group', kind: 'group', label: 'Planning'},
      ...['a', 'b'].flatMap(id => [
        {id: `work-${id}`, kind: 'workstream', label: `Track ${id}`, canonicalStatus: 'confirmed',
          data: {evidenceMessageIds: [`message-${id}`]}},
        {id: `message-${id}`, kind: 'message', label: `Evidence ${id}`, data: {author: id}},
      ]),
    ],
    layoutEdges: ['a', 'b'].map(id => ({
      id: `layout-${id}`, source: 'group', target: `work-${id}`, kind: 'contains',
    })),
    relationEdges: ['a', 'b'].map(id => ({
      id: `evidence-${id}`, source: `message-${id}`, target: `work-${id}`, kind: 'evidence_for',
    })),
  };
}

test('replay paints new unlinked utterances on the outer ring and highlights only this turn', async (t) => {
  const { renderer, graphs } = rendererWithPersistentStyleGraph(t, 'orbit');
  const first = multiWorkstreamPayload();
  first.replay = { turn: 1 };
  first.nodes.find(n => n.id === 'message-a').data.replayCurrent = true;
  await renderer.render(first);
  await renderer.focus('', 'message-a');
  const next = structuredClone(first);
  next.replay.turn = 2;
  next.nodes.find(n => n.id === 'message-a').data.replayCurrent = false;
  next.nodes.push({id:'message-new',kind:'message',label:'尚未接受的新发言',canonicalStatus:'observing',
    data:{id:'new',author:'周宁',text:'先等等',timestamp:'2026-09-11T09:02:00+08:00',replayCurrent:true,replayUnlinked:true,workstreamIds:[]}});
  await renderer.render(next);
  await renderer.focus('', 'message-new');
  const graph = graphs[0];
  const node = graph.elements.get('message-new');
  assert.match(node.style.labelText, /本句/);
  assert.match(node.style.labelText, /尚未关联意图/);
  assert.deepEqual(node.style.lineDash, [3, 3]);
  assert.deepEqual(graph.states.get('message-new'), ['selected']);
  assert.deepEqual(graph.states.get('message-a'), []);
  assert.equal(graph.painted.get('work-a').opacity, 1);
  const work = graph.elements.get('work-a').style;
  assert.ok(Math.hypot(node.style.x, node.style.y) > Math.hypot(work.x, work.y));
  assert.ok(![...graph.elements.values()].some(e => e.elementType === 'edge' && e.target === 'message-new'));
});

test('orbit frame updates draw once with all edges and never reconstruct the graph', async t => {
  const { renderer, graphs } = rendererWithPersistentStyleGraph(t, 'orbit');
  const first = multiWorkstreamPayload();
  first.replay = { turn: 1 };
  await renderer.render(first);
  const graph = graphs[0];
  let renders = 0, draws = 0;
  const originalDraw = graph.draw.bind(graph);
  graph.render = async () => { renders++; };
  graph.draw = async () => { draws++; await originalDraw(); };
  const next = structuredClone(first);
  next.nodes.push({ id: 'new-message', kind: 'message', label: '新原话', data: { replayUnlinked: true } });
  await renderer.render(next);
  assert.equal(graphs.length, 1);
  assert.equal(renders, 0, 'deterministic orbit updates need no graph.render/layout run');
  assert.equal(draws, 1, 'nodes and relation edges arrive in a single drawing pass');
  assert.ok(graph.elements.has('evidence-a'));
  assert.ok(graph.elements.has('new-message'));
  await renderer.render(first);
  assert.ok(!graph.elements.has('new-message'), 'backward replay removes future utterances');
});

function rendererWithPersistentStyleGraph(t, layoutMode) {
  const previousWindow = globalThis.window;
  const previousResizeObserver = globalThis.ResizeObserver;
  t.after(() => {
    globalThis.window = previousWindow;
    globalThis.ResizeObserver = previousResizeObserver;
  });
  globalThis.ResizeObserver = class {observe() {}};
  const graphs = [];
  class PersistentStyleGraph {
    constructor(options) {
      this.options = options;
      this.elements = new Map();
      this.painted = new Map();
      this.states = new Map();
      this.zoom = 1;
      this.setData(options.data);
      graphs.push(this);
    }
    on() {}
    setData(data) {
      this.elements.clear();
      this.painted.clear();
      this.states.clear();
      this.updateNodeData(data.nodes);
      this.addEdgeData(data.edges);
    }
    updateNodeData(nodes) {
      for (const node of nodes) {
        const previous = this.elements.get(node.id);
        this.elements.set(node.id, {...previous, ...node,
          data: {...previous?.data, ...node.data},
          style: {...previous?.style, ...node.style}, elementType: 'node'});
      }
    }
    getNodeData() { return [...this.elements.values()].filter(element => element.elementType === 'node'); }
    addEdgeData(edges) {
      for (const edge of edges) this.elements.set(edge.id, {...edge, elementType: 'edge'});
    }
    paint(id) {
      const element = this.elements.get(id);
      if (!element) throw new Error(`Unknown graph element ${id}`);
      const stateStyles = this.options[element.elementType].state;
      const nextStyle = Object.assign({}, element.style,
        ...(this.states.get(id) || []).map(state => stateStyles[state]));
      // G6 updates an existing shape with a partial style: omitted properties
      // retain their last painted values, including a previous dimmed opacity.
      this.painted.set(id, Object.assign(
        {opacity: 1, labelOpacity: 1}, this.painted.get(id), nextStyle));
    }
    async draw() {
      for (const id of this.elements.keys()) this.paint(id);
    }
    async render() { await this.draw(); }
    async setElementState(states) {
      for (const [id, state] of Object.entries(states)) {
        this.states.set(id, state);
        this.paint(id);
      }
    }
    async fitView() { this.fitCalls = (this.fitCalls || 0) + 1; }
    getZoom() { return this.zoom; }
    async zoomTo(zoom) { this.zoom = zoom; }
    async focusElement(id) { this.focusedElement = id; }
    destroy() { this.destroyed = true; }
  }
  globalThis.window = {GMAgentG6: {Graph: PersistentStyleGraph, NodeEvent: {CLICK: 'node:click'}}};
  const inputListeners = {};
  const renderer = new StateMapRenderer({replaceChildren() {}, clientWidth: 1000, clientHeight: 800,
    addEventListener(name, fn) { inputListeners[name] = fn; }}, () => {}, layoutMode);
  return {renderer, graphs, inputListeners};
}

test('long archived replay fits growing rings until the user takes control of the viewport', async t => {
  const { renderer, graphs, inputListeners } = rendererWithPersistentStyleGraph(t, 'orbit');
  const frame = count => {
    const data = multiWorkstreamPayload();
    data.replay = { turn: count, changeBasis: 'saved_task_records' };
    data.nodes.push(...Array.from({ length: count }, (_, n) => ({ id: `unlinked-${n}`, kind: 'message', label: `Text ${n}`,
      data: { replayUnlinked: true, timestamp: new Date(1_000_000 + n * 1000).toISOString() } })));
    return data;
  };
  await renderer.render(frame(1));
  await renderer.render(frame(40));
  assert.equal(graphs[0].fitCalls, 2, 'expanding evidence must not be clipped by the first tiny frame viewport');
  inputListeners.wheel({});
  await renderer.render(frame(80));
  assert.equal(graphs[0].fitCalls, 2, 'do not override a user zoom/pan');
});

function assertFocusedTrack(renderer, track) {
  const graph = renderer.graph;
  for (const id of ['a', 'b']) {
    const active = id === track;
    for (const kind of ['work', 'message']) {
      const nodeId = `${kind}-${id}`;
      const style = graph.painted.get(nodeId);
      assert.equal(style.opacity, active ? 1 : 0.16, `${nodeId} opacity while focusing ${track}`);
      assert.equal(style.labelOpacity, active ? 1 : 0.2, `${nodeId} label opacity while focusing ${track}`);
      assert.deepEqual(graph.states.get(nodeId), active ? kind === 'work' ? ['selected'] : [] : ['dimmed']);
    }
  }
  for (const edge of renderer.edgeIndex) {
    const active = edge.target === `work-${track}`;
    assert.equal(graph.painted.get(edge.id).opacity, active ? 0.95 : 0.05, `${edge.id} opacity`);
    assert.deepEqual(graph.states.get(edge.id), [active ? 'active' : 'dimmed']);
  }
}

test('actual canvas card consumes specific qualified content, not generic attention titles', async t => {
  const {renderer} = rendererWithPersistentStyleGraph(t, 'orbit');
  const graphPayload = multiWorkstreamPayload();
  const node = graphPayload.nodes.find(node => node.id === 'work-a');
  node.data = {...node.data, progressStatus: {value:'blocked', label:'受阻'},
    dependencies:['等税率补丁，外贸区复验后放行。'],
    latestDiscussion:{id:'message-a',text:'116条用例已过，只剩税率回写P0。'}, latestDiscussionMessageId:'message-a'};
  await renderer.render(graphPayload);
  const content = buildWorkstreamCardContent(node);
  const painted = renderer.graph.elements.get(node.id).style;
  assert.equal(painted.cardAttention, content.attention);
  assert.equal(painted.cardSummary, content.summary);
  assert.equal(painted.cardAttention, '依赖记录｜等税率补丁，外贸区复验后放行。');
  assert.doesNotMatch(painted.cardAttention, /具体原因待确认/);
});

function assertOverview(renderer) {
  const graph = renderer.graph;
  for (const node of renderer.payload.nodes) {
    const style = graph.painted.get(node.id);
    assert.equal(style.opacity, 1, `${node.id} overview opacity`);
    assert.equal(style.labelOpacity, 1, `${node.id} overview label opacity`);
    assert.equal(style.stroke, graph.elements.get(node.id).style.stroke, `${node.id} overview stroke`);
    assert.equal(style.lineWidth, graph.elements.get(node.id).style.lineWidth, `${node.id} overview line width`);
    assert.deepEqual(graph.states.get(node.id), []);
  }
  for (const edge of renderer.edgeIndex) {
    assert.equal(graph.painted.get(edge.id).opacity, edge.style.opacity, `${edge.id} overview opacity`);
    assert.equal(graph.painted.get(edge.id).lineWidth, edge.style.lineWidth, `${edge.id} overview line width`);
    assert.deepEqual(graph.states.get(edge.id), []);
  }
}

for (const layout of ['branches', 'orbit']) {
  test(`${layout}: A -> overview -> B -> A restores cards, evidence and edges`, async t => {
    const {renderer} = rendererWithPersistentStyleGraph(t, layout);
    await renderer.render(multiWorkstreamPayload());
    assertOverview(renderer);
    await renderer.focus('work-a');
    assertFocusedTrack(renderer, 'a');
    await renderer.focus('', '');
    assertOverview(renderer);
    await renderer.focus('work-b');
    assertFocusedTrack(renderer, 'b');
    await renderer.focus('work-a');
    assertFocusedTrack(renderer, 'a');
    await renderer.focus('', '');
    assertOverview(renderer);
  });

  test(`${layout}: semantic zoom preserves original content, geometry, selection and evidence`, async t => {
    const {renderer} = rendererWithPersistentStyleGraph(t, layout);
    const input = multiWorkstreamPayload();
    input.nodes.find(node => node.id === 'work-a').data.latestUpdate = '主持人已经确认了，周三再一起过一遍问题。';
    const originalPayload = structuredClone(input);
    await renderer.render(input);
    await renderer.focus('work-a');
    const graph = renderer.graph;
    const withoutZoom = node => {
      const {cardZoom, ...style} = node.style;
      return {...node, style};
    };
    const originalNodes = graph.getNodeData().map(withoutZoom);
    const originalStates = structuredClone([...graph.states]);
    const originalEdges = structuredClone(renderer.edgeIndex);
    for (const [zoom, expectedScale] of [[0.36, 0.36], [0.61, 0.62], [0.62, 1], [0.9, 1], [0.02, 0.1]]) {
      graph.zoom = zoom;
      await renderer.syncCardScale();
      const cards = graph.getNodeData().filter(node => node.type === 'workstream-card');
      assert.equal(cards.length, 2);
      for (const card of cards) assert.equal(card.style.cardZoom, expectedScale);
      assert.deepEqual(graph.getNodeData().map(withoutZoom), originalNodes,
        'only cardZoom may change, never raw text, positions, data, evidence or base styles');
      assert.deepEqual([...graph.states], originalStates);
      assert.deepEqual(renderer.edgeIndex, originalEdges);
      assert.deepEqual(input, originalPayload, 'semantic zoom must not rewrite recognition records');
      assertFocusedTrack(renderer, 'a');
    }
    graph.zoom = 1;
    await renderer.syncCardScale();
    await renderer.focus('', '');
    assertOverview(renderer);
    await renderer.focus('work-b');
    assertFocusedTrack(renderer, 'b');
  });
}

test('semantic zoom quantizes small viewport changes without redundant redraws', async t => {
  const {renderer} = rendererWithPersistentStyleGraph(t, 'orbit');
  await renderer.render(multiWorkstreamPayload());
  const graph = renderer.graph;
  const originalDraw = graph.draw.bind(graph);
  let drawCount = 0;
  graph.draw = async () => { drawCount += 1; await originalDraw(); };
  for (const zoom of [0.339, 0.341, 0.342]) {
    graph.zoom = zoom;
    await renderer.syncCardScale();
  }
  assert.equal(drawCount, 1, 'equivalent 0.02 zoom buckets should redraw once');
  assert.equal(graph.elements.get('work-a').style.cardZoom, 0.34);
  graph.zoom = 0.36;
  await renderer.syncCardScale();
  assert.equal(drawCount, 2);
  assert.equal(graph.elements.get('work-a').style.cardZoom, 0.36);
});

test('focus survives same-topology refresh and layout replacement without stale dimming', async t => {
  const {renderer, graphs} = rendererWithPersistentStyleGraph(t, 'orbit');
  await renderer.render(multiWorkstreamPayload());
  await renderer.focus('work-a');
  const firstGraph = renderer.graph;
  await renderer.render(multiWorkstreamPayload());
  assert.equal(renderer.graph, firstGraph, 'same topology updates the existing graph');
  assertFocusedTrack(renderer, 'a');
  await renderer.focus('work-b');
  assertFocusedTrack(renderer, 'b');
  await renderer.setLayoutMode('branches');
  assert.equal(graphs.length, 2);
  assert.equal(firstGraph.destroyed, true);
  assertFocusedTrack(renderer, 'b');
  await renderer.focus('', '');
  assertOverview(renderer);
  await renderer.render(multiWorkstreamPayload());
  assertOverview(renderer);
});

for (const nextTrack of ['', 'work-b']) {
  test(`late viewport focus cannot override ${nextTrack || 'overview'}`, async t => {
    const {renderer} = rendererWithPersistentStyleGraph(t, 'orbit');
    await renderer.render(multiWorkstreamPayload());
    const graph = renderer.graph;
    let releaseZoom;
    let enteredZoom;
    const deferredZoom = new Promise(resolve => { releaseZoom = resolve; });
    const zoomStarted = new Promise(resolve => { enteredZoom = resolve; });
    let zoomCalls = 0;
    const focusedElements = [];
    graph.zoomTo = async () => {
      if (++zoomCalls === 1) {
        enteredZoom();
        await deferredZoom;
      }
    };
    graph.focusElement = async id => { focusedElements.push(id); };
    const oldFocus = renderer.focus('work-a', 'work-a', true);
    await zoomStarted;
    assert.equal(await renderer.focus(nextTrack, nextTrack, Boolean(nextTrack)), true);
    releaseZoom();
    assert.equal(await oldFocus, false, 'superseded focus reports cancellation');
    assert.deepEqual(focusedElements, nextTrack ? [nextTrack] : []);
    assert.equal(renderer.focusId, nextTrack);
    assert.equal(renderer.selectedId, nextTrack);
    if (nextTrack) assertFocusedTrack(renderer, 'b');
    else assertOverview(renderer);
  });
}

for (const nextLayout of ['branches', 'orbit']) {
  test(`${nextLayout}: focus waits for relation edges during a delayed layout render`, async t => {
    const initialLayout = nextLayout === 'orbit' ? 'branches' : 'orbit';
    const {renderer} = rendererWithPersistentStyleGraph(t, initialLayout);
    await renderer.render(multiWorkstreamPayload());
    await renderer.focus('work-a');
    const oldGraph = renderer.graph;
    const Graph = globalThis.window.GMAgentG6.Graph;
    const originalRender = Graph.prototype.render;
    let releaseRender;
    let enteredRender;
    const renderGate = new Promise(resolve => { releaseRender = resolve; });
    const renderStarted = new Promise(resolve => { enteredRender = resolve; });
    Graph.prototype.render = async function () {
      enteredRender();
      await renderGate;
      await originalRender.call(this);
    };
    const layoutChange = renderer.setLayoutMode(nextLayout);
    await renderStarted;
    assert.notEqual(renderer.graph, oldGraph);
    assert.equal(renderer.graph.elements.has('evidence-a'), nextLayout === 'orbit',
      'orbit sends all edges in one pass; branches add relations after layout');
    const settle = promise => promise.then(value => ({value}), error => ({error}));
    // A user may click a track, return to the overview, then choose a new
    // track while G6 is still laying out the replacement graph.
    const firstFocus = settle(renderer.focus('work-a', 'work-a', true));
    const overviewFocus = settle(renderer.focus('', ''));
    const latestFocus = settle(renderer.focus('work-b', 'work-b', true));
    releaseRender();
    await layoutChange;
    const results = await Promise.all([firstFocus, overviewFocus, latestFocus]);
    for (const result of results) assert.equal(result.error, undefined,
      `focusing an incompletely rendered graph must not access missing edges: ${result.error}`);
    assert.deepEqual(results.map(result => result.value), [false, false, true]);
    assert.equal(renderer.graph.elements.has('evidence-a'), true);
    assert.equal(renderer.graph.focusedElement, 'work-b');
    assert.equal(renderer.focusId, 'work-b');
    assert.equal(renderer.selectedId, 'work-b');
    assertFocusedTrack(renderer, 'b');
  });
}
