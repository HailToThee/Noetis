const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

function makeBody(classes = []) {
  const set = new Set(classes);
  return {
    classList: {
      add(...names) { names.forEach(name => set.add(name)); },
      remove(...names) { names.forEach(name => set.delete(name)); },
      toggle(name, force) { const on = force == null ? !set.has(name) : !!force; if (on) set.add(name); else set.delete(name); return on; },
      contains(name) { return set.has(name); },
    },
  };
}

function loadViewShell() {
  const listeners = new Map();
  const body = makeBody();
  const PR = {
    state: { paper: null },
    on(name, fn) { if (!listeners.has(name)) listeners.set(name, []); listeners.get(name).push(fn); },
    originalView: { show() { this.calls = (this.calls || 0) + 1; } },
    webShell: { show() { this.calls = (this.calls || 0) + 1; } },
    syncInlineWeb() { this.calls = (this.calls || 0) + 1; return true; },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../../noetis/web/js/reader/view-shell.js"), "utf8"), {
    window: { PR }, document: { body },
  });
  return { PR, body, fire(name) { for (const fn of listeners.get(name) || []) fn(); } };
}

test("view-shell marks only web entries with view-web and never opens the PDF view for them", () => {
  const { PR, body, fire } = loadViewShell();
  assert.equal(body.classList.contains("view-original"), true);
  PR.state.paper = { meta: { source_type: "web" } };
  fire("rendered");
  assert.equal(body.classList.contains("view-web"), true);
  assert.equal(body.classList.contains("view-original"), false);
  assert.equal(PR.mainView(), "web");
  assert.equal(PR.webShell.calls, 1);
  assert.equal(PR.originalView.calls || 0, 0);

  PR.state.paper = { meta: { source_type: "pdf" } };
  fire("rendered");
  assert.equal(body.classList.contains("view-web"), false);
  assert.equal(body.classList.contains("view-original"), true);
  assert.equal(PR.mainView(), "original");
  assert.equal(PR.originalView.calls, 1);
});

function loadInteractiveWeb() {
  const body = makeBody([]);
  const rects = new Map();
  const elements = new Map();
  const mkEl = id => {
    const classes = new Set();
    const el = {
      id,
      hidden: true,
      classList: {
        contains: name => classes.has(name),
        add: name => classes.add(name),
        remove: name => classes.delete(name),
        toggle: (name, force) => { const on = force == null ? !classes.has(name) : !!force; on ? classes.add(name) : classes.delete(name); return on; },
      },
      getBoundingClientRect: () => rects.get(id) || { x: 0, y: 0, left: 0, right: 0, top: 0, bottom: 0, width: 0, height: 0 },
    };
    elements.set(id, el);
    return el;
  };
  const bar = mkEl("#bar"), toolbar = mkEl("#webToolbar"), inspector = mkEl("#pdfInspector");
  rects.set("#bar", { x: 0, y: 0, top: 0, bottom: 50, left: 0, right: 1200, width: 1200, height: 50 });
  rects.set("#webToolbar", { x: 0, y: 50, top: 50, bottom: 94, left: 0, right: 1200, width: 1200, height: 44 });
  rects.set("#pdfInspector", { x: 800, y: 94, top: 94, bottom: 800, left: 800, right: 1200, width: 400, height: 706 });
  let overlay = null;
  const PR = {
    state: { paper: { meta: { source_type: "web", live_url: "https://example.com/a" } } },
    store: { mode: "server" },
    ls: { get: () => null, set() {} },
    $: selector => selector === "#bar" ? bar : selector === "#webToolbar" ? toolbar : selector === "#pdfInspector" ? inspector : null,
    on() {},
  };
  const document = {
    hidden: false,
    body,
    querySelector: selector => overlay && selector.includes("dialog-backdrop.open") ? overlay : null,
    addEventListener() {},
  };
  document.body.getBoundingClientRect = () => ({ x: 0, y: 0 });
  const window = {
    PR,
    innerWidth: 1200,
    innerHeight: 800,
    frameElement: { getBoundingClientRect: () => ({ x: 0, y: 24 }) },
    addEventListener() {},
    parent: {},
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../../noetis/web/js/reader/interactive-web.js"), "utf8"), {
    window, document, URL, ResizeObserver: class { observe() {} disconnect() {} },
    MutationObserver: class { observe() {} disconnect() {} },
    requestAnimationFrame: fn => fn(),
  });
  return { PR, body, bar, toolbar, inspector, setOverlay(value) { overlay = value; } };
}

test("inlineWebBounds uses the inspector width and top bars and hides under overlays", () => {
  const h = loadInteractiveWeb();
  assert.equal(h.PR.inlineWebBounds(), null);
  h.body.classList.add("web-inline");
  assert.deepEqual({ ...h.PR.inlineWebBounds() }, { x: 0, y: 24 + 50, width: 1200, height: 800 - 50 });
  h.toolbar.hidden = false;
  assert.deepEqual({ ...h.PR.inlineWebBounds() }, { x: 0, y: 24 + 94, width: 1200, height: 800 - 94 });
  h.inspector.classList.add("open");
  h.body.classList.add("pdf-inspector-open");
  assert.deepEqual({ ...h.PR.inlineWebBounds() }, { x: 0, y: 24 + 94, width: 800, height: 800 - 94 });
  h.setOverlay({});
  assert.equal(h.PR.inlineWebBounds(), null, "dialogs/modals hide the native web view");
  h.setOverlay(null);
  h.body.classList.add("drawer-open");
  assert.equal(h.PR.inlineWebBounds(), null, "drawer hides the native web view");
  h.body.classList.remove("drawer-open");
  h.PR.state.paper.meta.source_type = "pdf";
  assert.equal(h.PR.inlineWebBounds(), null);
});

function loadWebShell({ inline = true } = {}) {
  const events = new Map();
  const calls = { bar: [], hideBar: 0, translate: [], chat: [], notes: [], toast: [], clipboard: [], fetch: [] };
  const elements = new Map();
  const body = {
    children: [],
    append(el) { this.children.push(el); if (el.id) elements.set("#" + el.id, el); },
  };
  const document = {
    body,
    documentElement: { dataset: { theme: "light" } },
    activeElement: null,
    createElement(tag) {
      const el = {
        tagName: tag.toUpperCase(), style: {}, id: "", className: "", innerHTML: "",
        offsetWidth: 0, offsetHeight: 0,
        get firstElementChild() { return { offsetWidth: 280, offsetHeight: 44 }; },
      };
      return el;
    },
    addEventListener() {},
  };
  const toolbar = { hidden: true, classList: { toggle() {}, setAttribute() {} }, querySelector: () => null, addEventListener() {} };
  const address = { value: "", readOnly: false, addEventListener() {}, focus() {}, blur() {} };
  const status = { textContent: "" };
  const form = { addEventListener() {} };
  const known = new Map([["#webToolbar", toolbar], ["#webAddress", address], ["#webStatus", status], ["#webAddressForm", form]]);
  const PR = {
    pid: "abcdef123456",
    state: { paper: { meta: { source_type: "web", title_en: "Web Article", title_zh: "", url: "https://example.com/a",
      live_url: "https://example.com/a", web_placeholder: false } } },
    store: { mode: "server" },
    t: (text, vars) => vars ? text.replace(/\{(\w+)\}/g, (_, k) => vars[k] ?? "") : text,
    esc: value => String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;"),
    ls: { get: () => null, set() {} },
    $: selector => known.get(selector) || elements.get(selector) || null,
    on(name, fn) { if (!events.has(name)) events.set(name, []); events.get(name).push(fn); },
    uid: prefix => prefix + "1",
    nowIso: () => "2026-01-01T00:00:00.000Z",
    toast: message => calls.toast.push(message),
    inlineBounds: () => ({ x: 0, y: 94, width: 900, height: 700 }),
    inlineWebBounds: () => ({ x: 0, y: 94, width: 900, height: 700 }),
    pdfInlineTranslate: { get: () => inline },
    fetchSelectionTranslation: (quote, page, force) => {
      calls.fetch.push({ quote, page, force });
      return new Promise(resolve => { calls.resolveTranslation = resolve; });
    },
    translateSelection: selection => calls.translate.push(selection),
    chatAsk: opts => calls.chat.push(opts),
    saveNote: note => { calls.notes.push(note); },
    openInspector: tab => { calls.inspector = tab; },
    pdfNotes: {
      renderPanel() { calls.renderPanel = true; },
      openEditor(id) { calls.editor = id; },
      refresh() {},
    },
    refreshInspectorInfo() { calls.refreshed = true; },
    poll() { calls.polled = true; },
    api: async (url, opts) => {
      calls.api = { url, opts };
      return { ok: true, chunks: 2, chars: 100, title: "Web Article", url: "https://example.com/a", synced_at: "2026-01-01T00:00:00.000Z" };
    },
  };
  const webBridge = {
    bar: (id, data) => { calls.bar.push({ id, ...data }); return Promise.resolve(true); },
    hideBar: () => { calls.hideBar += 1; return Promise.resolve(true); },
    extractContent: async (id, force) => {
      calls.extract = { id, force };
      return { ok: true, deduped: true, synced: { chunks: 2, chars: 100, title: "Web Article", url: "https://example.com/a", synced_at: "2026-01-01T00:00:00.000Z" } };
    },
  };
  const window = {
    PR,
    parent: null,
    noetisDesktop: {},
    noetisWeb: webBridge,
    open() {},
  };
  window.parent = window;
  const navigator = { clipboard: { writeText: async text => { calls.clipboard.push(text); } } };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../../noetis/web/js/reader/web-shell.js"), "utf8"), {
    window, document, navigator, URL, Promise, setTimeout, clearTimeout,
  });
  return { PR, calls, events, toolbar, address, status };
}

const flush = () => new Promise(resolve => setImmediate(resolve));

test("web selection bar shows actions, inline translation, and routes to translation/AI/note/clipboard", async () => {
  const h = loadWebShell();
  const selection = {
    quote: "Selected sentence.", context: "Surrounding context.", rect: { x: 40, y: 200, width: 120, height: 18 },
    url: "https://example.com/a", title: "Web Article",
  };
  h.PR.receiveWebSelection({ id: h.PR.pid, token: "tok1", scale: 1, selection });
  await flush();
  assert.equal(h.calls.fetch.length, 1);
  assert.equal(h.calls.fetch[0].quote, "Selected sentence.");
  assert.equal(h.calls.bar.length, 1);
  assert.match(h.calls.bar[0].html, /data-web-action="translate"/);
  assert.match(h.calls.bar[0].html, /data-web-action="ask"/);
  assert.match(h.calls.bar[0].html, /data-web-action="note"/);
  assert.match(h.calls.bar[0].html, /data-web-action="copy"/);
  assert.match(h.calls.bar[0].html, /正在翻译/);
  h.calls.resolveTranslation("已翻译的句子。");
  await flush();
  assert.equal(h.calls.bar.length, 2);
  assert.match(h.calls.bar[1].html, /已翻译的句子。/);
  assert.match(h.calls.bar[1].html, /data-web-action="toggle-inline"/);
  assert.match(h.calls.bar[1].html, /data-web-action="copy-tr"/);
  assert.match(h.calls.bar[1].html, /data-web-action="retry-tr"/);
  assert.match(h.calls.bar[1].html, /data-web-action="open-tr"/);
  // copy translated text (index 5: note, translate, ask, copy, toggle-inline, copy-tr)
  h.PR.receiveWebBarPick({ id: h.PR.pid, token: "tok1", index: 5 });
  await flush();
  assert.deepEqual(h.calls.clipboard, ["已翻译的句子。"]);

  // translation action opens the shared inspector translation pipeline (index 1)
  h.PR.receiveWebSelection({ id: h.PR.pid, token: "tok2", scale: 1, selection });
  await flush();
  h.PR.receiveWebBarPick({ id: h.PR.pid, token: "tok2", index: 1 });
  assert.equal(h.calls.translate.length, 1);
  assert.equal(h.calls.translate[0].quote, "Selected sentence.");
  assert.equal(h.calls.translate[0].context, "Surrounding context.");

  // ask AI carries quote + context + url/title into chat (index 2)
  h.PR.receiveWebSelection({ id: h.PR.pid, token: "tok3", scale: 1, selection });
  await flush();
  h.PR.receiveWebBarPick({ id: h.PR.pid, token: "tok3", index: 2 });
  assert.equal(h.calls.chat.length, 1);
  assert.equal(h.calls.chat[0].quote, "Selected sentence.");
  assert.equal(h.calls.chat[0].context, "Surrounding context.");
  assert.equal(h.calls.chat[0].url, "https://example.com/a");
  assert.equal(h.calls.chat[0].title, "Web Article");

  // note creation persists quote/context/url/title and opens the note editor (index 0)
  h.PR.receiveWebSelection({ id: h.PR.pid, token: "tok4", scale: 1, selection });
  await flush();
  h.PR.receiveWebBarPick({ id: h.PR.pid, token: "tok4", index: 0 });
  assert.equal(h.calls.notes.length, 1);
  assert.equal(h.calls.notes[0].anchor, "head");
  assert.equal(h.calls.notes[0].kind, "note");
  assert.equal(h.calls.notes[0].quote, "Selected sentence.");
  assert.equal(h.calls.notes[0].context, "Surrounding context.");
  assert.equal(h.calls.notes[0].url, "https://example.com/a");
  assert.equal(h.calls.notes[0].title, "Web Article");
  assert.equal(h.calls.inspector, "notes");
  assert.equal(h.calls.editor, "n1");

  // copy quote (index 3)
  h.PR.receiveWebSelection({ id: h.PR.pid, token: "tok5", scale: 1, selection });
  await flush();
  h.PR.receiveWebBarPick({ id: h.PR.pid, token: "tok5", index: 3 });
  await flush();
  assert.equal(h.calls.clipboard.at(-1), "Selected sentence.");

  // clearing selection hides the bar
  h.PR.receiveWebSelection({ id: h.PR.pid, token: null, selection: null });
  assert.ok(h.calls.hideBar > 0);
});

test("inline translation disabled keeps the compact bar without calling translation", async () => {
  const h = loadWebShell({ inline: false });
  h.PR.receiveWebSelection({ id: h.PR.pid, token: "tok", scale: 1,
    selection: { quote: "Words", context: "", rect: { x: 10, y: 20, width: 40, height: 12 }, url: "https://example.com/a", title: "A" } });
  await flush();
  assert.equal(h.calls.fetch.length, 0);
  assert.equal(h.calls.bar.length, 1);
  assert.doesNotMatch(h.calls.bar[0].html, /正在翻译/);
  h.PR.receiveWebBarPick({ id: h.PR.pid, token: "tok", index: 1 });
  assert.equal(h.calls.translate.length, 1);
});

test("manual sync uses native extraction and updates synced metadata", async () => {
  const h = loadWebShell();
  const result = await h.PR.syncWebContext({ force: true });
  assert.equal(h.calls.extract.force, true);
  assert.equal(result.chunks, 2);
  const meta = h.PR.state.paper.meta;
  assert.equal(meta.web_chunk_count, 2);
  assert.equal(meta.web_char_count, 100);
  assert.equal(meta.page_count, 2);
  assert.equal(meta.web_synced_url, "https://example.com/a");
  assert.equal(h.calls.refreshed, true);
});

test("web selection payload includes the requested fields and ignores invalid picks", async () => {
  const h = loadWebShell();
  const autoSeen = [];
  h.PR.inspectorTranslationAuto = (quote, page) => { autoSeen.push({ quote, page }); return true; };
  h.PR.receiveWebSelection({ id: h.PR.pid, token: "tok", scale: 1,
    selection: { quote: "Quote", context: "Context", rect: { x: 1, y: 2, width: 3, height: 4 }, url: "https://example.com/a", title: "T" } });
  await flush();
  assert.deepEqual(autoSeen, [{ quote: "Quote", page: null }]);
  h.PR.receiveWebBarPick({ id: h.PR.pid, token: "wrong", index: 0 });
  assert.equal(h.calls.translate.length, 0);
});

test("syncInlineWeb activates native web view from view-web even without legacy web-native", () => {
  const body = makeBody(["view-web"]);
  const inlineCalls = [];
  const PR = {
    pid: "a1b2c3d4e5f6",
    state: { paper: { meta: { source_type: "web", live_url: "https://example.com/demo" } } },
    store: { mode: "server" },
    ls: { get: () => null, set() {} },
    readingView: () => "original",
    $: () => null,
    on() {},
  };
  const document = {
    hidden: false,
    body,
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener() {},
  };
  const window = {
    PR,
    noetisDesktop: { isElectron: true },
    innerWidth: 1200,
    innerHeight: 800,
    frameElement: { getBoundingClientRect: () => ({ x: 0, y: 24 }) },
    addEventListener() {},
    parent: {
      noetisWeb: {},
      noetisLiveTabs: {
        webInline(id, wanted) { inlineCalls.push({ id, wanted }); return true; },
        reposition() {},
      },
    },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../../noetis/web/js/reader/interactive-web.js"), "utf8"), {
    window, document, URL, ResizeObserver: class { observe() {} disconnect() {} },
    MutationObserver: class { observe() {} disconnect() {} },
    requestAnimationFrame: fn => fn(),
  });
  assert.equal(PR.syncInlineWeb(), true);
  assert.equal(body.classList.contains("web-inline"), true);
  assert.deepEqual(inlineCalls, [{ id: "a1b2c3d4e5f6", wanted: true }]);
});
