const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

function makeClassList() {
  const set = new Set();
  return {
    add: (...names) => names.forEach((n) => set.add(n)),
    remove: (...names) => names.forEach((n) => set.delete(n)),
    toggle: (name, force) => {
      const on = force == null ? !set.has(name) : !!force;
      if (on) set.add(name);
      else set.delete(name);
      return on;
    },
    contains: (name) => set.has(name),
  };
}

function makeEl(tag = "div") {
  const attrs = new Map();
  return {
    tagName: tag.toUpperCase(),
    classList: makeClassList(),
    style: {},
    dataset: {},
    hidden: false,
    textContent: "",
    innerHTML: "",
    title: "",
    offsetWidth: 360,
    offsetHeight: 120,
    setAttribute(k, v) { attrs.set(k, String(v)); },
    getAttribute(k) { return attrs.get(k) ?? null; },
  };
}

function setupHarness(initialInline = null) {
  const docEvents = new Map();
  const barEvents = new Map();
  const subs = new Map();
  const lsStore = new Map();
  if (initialInline !== null) lsStore.set("noetis-pdf-inline-translate", initialInline);

  const trBox = makeEl("div");
  trBox.hidden = true;
  const trBody = makeEl("div");
  const toggleBtn = makeEl("button");
  toggleBtn.dataset = { pdfSel: "toggle-inline" };

  const bar = makeEl("div");
  bar.querySelector = (sel) => {
    if (sel === ".pdf-sel-tr") return trBox;
    if (sel === ".pdf-sel-tr-body") return trBody;
    if (sel === "[data-pdf-sel='toggle-inline']") return toggleBtn;
    return null;
  };
  bar.contains = (target) => target === bar || target === trBox || target === trBody || target === toggleBtn;
  bar.addEventListener = (type, fn) => { barEvents.set(type, fn); };

  const requests = [];
  const copied = [];
  const toasts = [];
  const sidebarOpens = [];
  let activeText = "In-context learning adapts policies at test time.";

  const layerNode = {
    nodeType: 1,
    closest: (sel) => {
      if (sel === ".pdf-text-layer") return layerNode;
      if (sel === ".om-page") return { dataset: { page: "3" } };
      return null;
    },
  };
  const range = {
    startContainer: layerNode,
    getBoundingClientRect: () => ({ left: 200, top: 260, bottom: 290, width: 180 }),
  };
  const selection = {
    isCollapsed: false,
    rangeCount: 1,
    getRangeAt: () => range,
    toString: () => activeText,
  };

  const PR = {
    pid: "paper1",
    HL_COLORS: [["yellow", "黄"], ["green", "绿"], ["blue", "蓝"], ["pink", "粉"]],
    t: (s, vars) => vars ? s.replace(/\{(\w+)\}/g, (_, k) => vars[k] ?? "") : s,
    esc: (s) => String(s),
    icon: () => "",
    debounce: (fn) => fn,
    cleanSelection: (s) => String(s || "").trim(),
    toast: (m) => toasts.push(m),
    ls: {
      get: (k, def) => (lsStore.has(k) ? lsStore.get(k) : def),
      set: (k, v) => lsStore.set(k, v),
    },
    on: (ev, fn) => {
      if (!subs.has(ev)) subs.set(ev, []);
      subs.get(ev).push(fn);
    },
    emit: (ev, data) => {
      for (const fn of subs.get(ev) || []) fn(data);
    },
    pdfInlineTranslate: {
      get: () => {
        const v = lsStore.get("noetis-pdf-inline-translate");
        return v == null ? true : !!v;
      },
      set: (on) => {
        lsStore.set("noetis-pdf-inline-translate", !!on);
        PR.emit("pdf-inline-translate-changed", !!on);
        return !!on;
      },
    },
    fetchSelectionTranslation: (quote, page, force, onDelta, signal) =>
      new Promise((resolve, reject) => requests.push({ quote, page, force, onDelta, signal, resolve, reject })),
    translateSelection: (payload) => sidebarOpens.push(payload),
  };

  const document = {
    createElement: () => bar,
    body: { append: () => {} },
    addEventListener: (type, fn) => { docEvents.set(type, fn); },
  };

  const code = fs.readFileSync(
    path.join(__dirname, "../../noetis/web/js/reader/pdf-selection.js"),
    "utf8",
  );
  vm.runInNewContext(code, {
    window: { PR },
    document,
    AbortController,
    getSelection: () => selection,
    navigator: { clipboard: { writeText: async (text) => { copied.push(text); } } },
    innerWidth: 1280,
    innerHeight: 800,
    setTimeout: (fn) => fn(),
  });

  const selectText = (text) => {
    activeText = text;
    selection.isCollapsed = false;
    docEvents.get("mouseup")({ target: layerNode });
  };
  const clickAction = (action) =>
    barEvents.get("click")({
      target: { closest: (sel) => (sel === "[data-pdf-sel]" ? { dataset: { pdfSel: action } } : null) },
    });

  return { PR, bar, trBox, trBody, toggleBtn, requests, copied, toasts, sidebarOpens, docEvents, selectText, clickAction, lsStore };
}

const flush = () => new Promise((r) => setImmediate(r));

test("inline translation auto-runs when enabled and populates the floating popup", async () => {
  const h = setupHarness(null);
  h.selectText("Robot policies scale with context.");
  assert.equal(h.bar.classList.contains("open"), true);
  assert.equal(h.trBox.hidden, false);
  assert.equal(h.trBody.textContent, "正在翻译…");
  assert.equal(h.requests.length, 1);
  assert.equal(h.requests[0].quote, "Robot policies scale with context.");
  assert.equal(h.requests[0].page, 3);
  assert.equal(h.requests[0].force, false);

  h.requests[0].resolve("机器人策略随上下文扩展。");
  await flush();
  assert.equal(h.trBody.textContent, "机器人策略随上下文扩展。");
  assert.equal(h.trBody.getAttribute("aria-busy"), "false");

  await h.clickAction("copy-tr");
  assert.deepEqual(h.copied, ["机器人策略随上下文扩展。"]);
});

test("toggling inline translation off hides the box, persists preference, and stops auto popup translation", async () => {
  const h = setupHarness(true);
  h.selectText("First sentence.");
  assert.equal(h.requests.length, 1);
  h.requests[0].resolve("第一句。");
  await flush();

  // Turn OFF via toolbar toggle
  await h.clickAction("toggle-inline");
  assert.equal(h.lsStore.get("noetis-pdf-inline-translate"), false);
  assert.equal(h.trBox.hidden, true);
  assert.equal(h.toggleBtn.getAttribute("aria-pressed"), "false");

  // New selection should NOT auto-translate inline
  h.selectText("Second sentence.");
  assert.equal(h.bar.classList.contains("open"), true);
  assert.equal(h.trBox.hidden, true);
  assert.equal(h.requests.length, 1);

  // Turning back ON immediately translates the active selection once (no duplicate requests)
  await h.clickAction("toggle-inline");
  assert.equal(h.lsStore.get("noetis-pdf-inline-translate"), true);
  assert.equal(h.trBox.hidden, false);
  assert.equal(h.requests.length, 2);
  assert.equal(h.requests[1].quote, "Second sentence.");
  h.requests[1].resolve("第二句。");
  await flush();
  assert.equal(h.trBody.textContent, "第二句。");
});

test("scrolling inside inline translation body keeps popup open; scrolling outside closes it", () => {
  const h = setupHarness(true);
  h.selectText("Long paragraph.");
  assert.equal(h.bar.classList.contains("open"), true);

  h.docEvents.get("scroll")({ target: h.trBody });
  assert.equal(h.bar.classList.contains("open"), true);

  h.docEvents.get("scroll")({ target: { tagName: "DIV" } });
  assert.equal(h.bar.classList.contains("open"), false);
});

test("newer selection ignores stale inline translation response and retry forces fresh request", async () => {
  const h = setupHarness(true);
  h.selectText("Alpha");
  h.selectText("Beta");
  assert.equal(h.requests.length, 2);

  // Resolve newer first, then stale older response
  h.requests[1].resolve("贝塔");
  await flush();
  assert.equal(h.trBody.textContent, "贝塔");

  h.requests[0].resolve("阿尔法");
  await flush();
  assert.equal(h.trBody.textContent, "贝塔");

  // Retry forces re-translation
  await h.clickAction("retry-tr");
  assert.equal(h.requests.length, 3);
  assert.equal(h.requests[2].force, true);
  h.requests[2].resolve("贝塔（重译）");
  await flush();
  assert.equal(h.trBody.textContent, "贝塔（重译）");
});

test("inline translation streams partial deltas live and aborts stale stream on new selection", async () => {
  const h = setupHarness(true);
  h.selectText("First streaming sentence.");
  assert.equal(h.requests.length, 1);
  assert.equal(typeof h.requests[0].onDelta, "function");

  h.requests[0].onDelta("第一");
  assert.equal(h.trBody.textContent, "第一");
  h.requests[0].onDelta("第一条流式");
  assert.equal(h.trBody.textContent, "第一条流式");

  h.selectText("Second sentence.");
  assert.equal(h.requests[0].signal.aborted, true);
  assert.equal(h.requests.length, 2);
  h.requests[0].onDelta("第一条流式（迟到）");
  assert.equal(h.trBody.textContent, "正在翻译…");

  h.requests[1].onDelta("第二句");
  assert.equal(h.trBody.textContent, "第二句");
  h.requests[1].resolve("第二句。");
  await flush();
  assert.equal(h.trBody.textContent, "第二句。");
});
