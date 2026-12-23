const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { test } = require("node:test");
const { webUrl, publicAddress, publicHost, isolateSession } = require("../../electron/interactive-network.cjs");
const interactiveReader = require("../../electron/interactive-reader.cjs");

const ID = "abcdef123456";

class FakeContents extends EventEmitter {
  constructor(options = {}) {
    super();
    this.id = Math.floor(Math.random() * 1e6);
    this.options = options;
    this.ipc = new EventEmitter();
    this.mainFrame = { url: "https://example.com/article" };
    this.url = options.url || "https://example.com/article";
    this.title = options.title || "Article";
    this.loaded = [];
    this.sent = [];
    this.destroyed = false;
    this.canBack = false;
    this.canForward = false;
    this.loading = false;
    this.zoom = 1;
    this.windowOpenHandler = null;
    this.navigationHistory = {
      canGoBack: () => this.canBack,
      canGoForward: () => this.canForward,
      goBack: () => { this.backCalls = (this.backCalls || 0) + 1; },
      goForward: () => { this.forwardCalls = (this.forwardCalls || 0) + 1; },
    };
    this.extractResult = { url: "https://example.com/article", title: "Article", text: "Extracted article text." };
    this.extractCalls = 0;
  }
  isDestroyed() { return this.destroyed; }
  getURL() { return this.url; }
  getTitle() { return this.title; }
  isLoading() { return this.loading; }
  getZoomFactor() { return this.zoom; }
  setZoomFactor(value) { this.zoom = value; }
  setWindowOpenHandler(fn) { this.windowOpenHandler = fn; }
  insertCSS() { return Promise.resolve("css-key"); }
  send(...args) { this.sent.push(args); }
  close() { this.destroyed = true; }
  reload() { this.reloadCalls = (this.reloadCalls || 0) + 1; }
  loadURL(url) { this.loaded.push(url); this.url = url; return Promise.resolve(); }
  executeJavaScriptInIsolatedWorld(_world, scripts) {
    this.extractCalls += 1;
    return Promise.resolve(this.extractResult);
  }
  capturePage() { return Promise.resolve({ isEmpty: () => true }); }
}

function fakeSession(name) {
  const session = {
    name,
    proxy: null,
    resolved: new Map(),
    filters: [],
    responseLinks: [],
    redirectLinks: [],
    preloads: [],
    setProxy(config) { this.proxy = config; return Promise.resolve(); },
    resolveHost(host) {
      if (this.resolved.has(host)) return Promise.resolve(this.resolved.get(host));
      return Promise.resolve({ endpoints: [{ address: "93.184.216.34" }] });
    },
    resolveProxy() { return Promise.resolve("DIRECT"); },
    setPermissionRequestHandler(fn) { this.permissionRequest = fn; },
    setPermissionCheckHandler(fn) { this.permissionCheck = fn; },
    on(event, fn) { if (event === "will-download") this.downloadBlocked = fn; },
    protocol: { unhandle() {} },
    registerPreloadScript(item) { this.preloads.push(item); },
    getPreloadScripts() { return this.preloads; },
    webRequest: {
      onBeforeRequest(fn) { session.filters.push(fn); },
      onResponseStarted(fn) { session.responseLinks.push(fn); },
      onBeforeRedirect(fn) { session.redirectLinks.push(fn); },
    },
  };
  return session;
}

function harness() {
  const ipcHandlers = new Map();
  const ipcMain = new EventEmitter();
  ipcMain.handle = (name, fn) => ipcHandlers.set(name, fn);
  const views = [];
  class WebContentsView {
    constructor(options) {
      this.options = options;
      this.contents = new FakeContents({ url: options.webPreferences?.preload || "" });
      const guest = options.webPreferences?.session;
      this.contents.session = guest;
      views.push(this);
    }
    get webContents() { return this.contents; }
    setVisible(v) { this.visible = v; }
    setBounds(bounds) { this.bounds = bounds; }
    setBackgroundColor() {}
  }
  const window = new EventEmitter();
  window.webContents = new FakeContents({ url: "http://127.0.0.1:9876/web/tabs.html" });
  window.webContents.getURL = () => "http://127.0.0.1:9876/web/tabs.html";
  window.webContents.destroyed = false;
  window.contentView = {
    children: [],
    addChildView(view) { this.children.push(view); },
    removeChildView(view) { this.children = this.children.filter(item => item !== view); },
  };
  window.getContentSize = () => [1200, 800];
  window.isVisible = () => true;
  window.isMinimized = () => false;
  window.isDestroyed = () => false;
  const posts = [];
  const paper = {
    meta: { source_type: "web", title_en: "Article", url: "https://example.com/article",
            live_url: "https://example.com/article" },
    blocks: [], web_visible: {},
  };
  const guestSessions = new Map();
  const session = {
    fromPartition(partition) {
      if (!guestSessions.has(partition)) guestSessions.set(partition, fakeSession(partition));
      return guestSessions.get(partition);
    },
  };
  const app = { getPath: () => "/tmp/noetis-web-browser-test" };
  const external = [];
  const shell = { openExternal: (url) => { external.push(url); return Promise.resolve(); } };
  const backendJson = async (endpoint, token, body) => {
    posts.push({ endpoint, token, body });
    if (endpoint === "/api/library") return { token: "test-token" };
    if (endpoint === `/api/p/${ID}/part/paper`) return { data: JSON.parse(JSON.stringify(paper)), version: "paper-1" };
    if (endpoint === `/api/p/${ID}/versions`) return { paper: "paper-1", job: "job-1" };
    if (endpoint === `/api/p/${ID}/job`) return { data: {}, version: "job-1" };
    if (endpoint === `/api/p/${ID}/web-context` && token === "test-token") {
      const chunks = Math.max(1, Math.ceil((body?.text?.length || 0) / 4500));
      return { ok: true, chunks, chars: body?.text?.length || 0, title: body?.title || "Article",
               url: body?.url || "", synced_at: "2026-01-01T00:00:00.000Z" };
    }
    throw new Error("unexpected backend call " + endpoint);
  };
  interactiveReader.register({ app, ipcMain, WebContentsView, session, trustedWindow() {}, backendJson, getWindow: () => window, shell });
  const invoke = (name, ...args) => ipcHandlers.get(name)({ sender: window.webContents, senderFrame: window.webContents.mainFrame }, ...args);
  return { invoke, ipcHandlers, window, views, posts, backendJson, external, guestSessions };
}

test("webUrl allows public http/https and blocks local, private, and dangerous schemes", () => {
  assert.equal(webUrl("https://example.com/a/b?x=1").href, "https://example.com/a/b?x=1");
  assert.equal(webUrl("http://news.example.org/story").href, "http://news.example.org/story");
  for (const value of ["file:///etc/passwd", "javascript:alert(1)", "data:text/html,hello",
    "http://127.0.0.1:8765/", "http://localhost/", "http://10.0.0.1/", "https://192.168.1.4/",
    "http://[::1]/", "https://user:pass@example.com/", "http://intranet/a", "https://printer.local/"]) {
    assert.equal(webUrl(value), null, value);
  }
  assert.equal(publicAddress("93.184.216.34"), true);
  assert.equal(publicAddress("127.0.0.1"), false);
  assert.equal(publicHost("localhost"), false);
  assert.equal(publicHost("example.com"), true);
});

test("isolateSession removes the same-origin lock, enables system proxy, and blocks private hosts", async () => {
  const session = fakeSession("test");
  session.resolveHost = async host => ({ endpoints: [{ address: host === "private.example" ? "10.2.3.4" : "93.184.216.34" }] });
  isolateSession(session, "https://example.com/article");
  assert.deepEqual(session.proxy, { mode: "system" });
  const filter = session.filters[0];
  const check = details => new Promise(resolve => filter(details, result => resolve(result.cancel)));
  assert.equal(await check({ url: "https://other.example/data", resourceType: "mainFrame", method: "GET" }), false);
  assert.equal(await check({ url: "http://news.example.org/a", resourceType: "sub_frame", method: "GET" }), false);
  assert.equal(await check({ url: "https://private.example/a", resourceType: "mainFrame", method: "GET" }), true);
  assert.equal(await check({ url: "file:///etc/passwd", resourceType: "mainFrame", method: "GET" }), true);
  assert.equal(await check({ url: "data:text/html,hi", resourceType: "mainFrame", method: "GET" }), true);
  assert.equal(await check({ url: "javascript:alert(1)", resourceType: "mainFrame", method: "GET" }), true);
  assert.equal(await check({ url: "https://example.com/post", resourceType: "mainFrame", method: "POST" }), true);

  // Interactive web browser mode allows POST/PUT/PATCH/DELETE to public hosts while still blocking loopback/private hosts
  const writeSession = fakeSession("write");
  writeSession.resolveHost = async host => ({ endpoints: [{ address: host === "private.example" ? "10.2.3.4" : "93.184.216.34" }] });
  isolateSession(writeSession, "https://www.google.com/", false, { allowWrite: true });
  const writeCheck = details => new Promise(resolve => writeSession.filters[0](details, result => resolve(result.cancel)));
  assert.equal(await writeCheck({ url: "https://accounts.google.com/signin", resourceType: "xhr", method: "POST" }), false);
  assert.equal(await writeCheck({ url: "http://127.0.0.1:8080/api/settings", resourceType: "xhr", method: "POST" }), true);
  assert.equal(await writeCheck({ url: "https://private.example/login", resourceType: "xhr", method: "POST" }), true);
});

test("isolateSession caches host resolution and bypasses slow local DNS when routed via proxy", async () => {
  let resolveCount = 0;
  const directSession = fakeSession("direct");
  directSession.resolveProxy = async () => "DIRECT";
  directSession.resolveHost = async () => {
    resolveCount += 1;
    return { endpoints: [{ address: "93.184.216.34" }] };
  };
  isolateSession(directSession, "https://example.com/article");
  const directCheck = url => new Promise(resolve => directSession.filters[0]({ url, resourceType: "media", method: "GET" }, r => resolve(r.cancel)));
  assert.equal(await directCheck("https://cdn.example.com/seg1.ts"), false);
  assert.equal(await directCheck("https://cdn.example.com/seg2.ts"), false);
  assert.equal(await directCheck("https://cdn.example.com/seg3.ts"), false);
  assert.equal(resolveCount, 1);

  let proxyResolveCount = 0;
  const proxySession = fakeSession("proxied");
  proxySession.resolveProxy = async () => "PROXY 127.0.0.1:7897; DIRECT";
  proxySession.resolveHost = async () => {
    proxyResolveCount += 1;
    throw new Error("local DNS blocked");
  };
  isolateSession(proxySession, "https://example.com/article");
  const proxyCheck = url => new Promise(resolve => proxySession.filters[0]({ url, resourceType: "media", method: "GET" }, r => resolve(r.cancel)));
  assert.equal(await proxyCheck("https://stream.mux.com/video.m3u8"), false);
  assert.equal(proxyResolveCount, 0);
  // Private/localhost URLs are still blocked before proxy check.
  assert.equal(await proxyCheck("http://127.0.0.1:8765/api/library"), true);
});

test("web controller allows public navigation, converts new windows, blocks dangerous schemes, and broadcasts state", async t => {
  const h = harness();
  const state = await h.invoke("noetis:web-open", ID);
  assert.equal(state.url, "https://example.com/article");
  const view = h.views.at(-1);
  const contents = view.webContents;
  const prefs = view.options.webPreferences;
  assert.equal(prefs.sandbox, true);
  assert.equal(prefs.contextIsolation, true);
  assert.equal(prefs.nodeIntegration, false);
  assert.match(prefs.preload, /interactive-page\.js$/);
  assert.equal(contents.loaded[0], "https://example.com/article");
  const guest = contents.session;
  assert.deepEqual(guest.proxy, { mode: "system" });
  assert.equal(guest.permissionRequest(contents, "geolocation", () => {}), undefined);
  assert.equal(guest.permissionCheck(), false);
  const downloadEvent = { preventDefault() { this.prevented = true; } };
  guest.downloadBlocked(downloadEvent);
  assert.equal(downloadEvent.prevented, true);

  await h.invoke("noetis:web-display", ID, { x: 0, y: 94, width: 1000, height: 700 });
  contents.emit("dom-ready");
  contents.emit("did-finish-load");
  // New-window requests navigate the same view (public only).
  const denied = contents.windowOpenHandler({ url: "https://next.example/page" });
  assert.equal(denied.action, "deny");
  assert.equal(contents.loaded.at(-1), "https://next.example/page");
  const before = contents.loaded.length;
  contents.windowOpenHandler({ url: "file:///etc/passwd" });
  assert.equal(contents.loaded.length, before);
  // Navigation guards allow public external pages and block file/javascript/data/private.
  for (const [url, prevented] of [["https://another.example/x", false], ["http://example.org/x", false],
    ["file:///etc/passwd", true], ["javascript:alert(1)", true], ["data:text/html,x", true],
    ["http://127.0.0.1/", true], ["http://10.0.0.1/", true], ["http://localhost/", true]]) {
    const details = { url, preventDefault() { this.prevented = true; } };
    contents.emit("will-navigate", details);
    assert.equal(!!details.prevented, prevented, url);
  }
  // State broadcasts include the expected fields.
  contents.loading = true;
  contents.emit("did-start-loading");
  let sent = h.window.webContents.sent.filter(args => args[0] === "noetis:web-state").at(-1)[1];
  assert.equal(sent.loading, true);
  assert.equal(sent.url, contents.url);
  contents.loading = false;
  contents.title = "Next page";
  contents.canBack = true;
  contents.canForward = true;
  contents.emit("page-title-updated");
  sent = h.window.webContents.sent.filter(args => args[0] === "noetis:web-state").at(-1)[1];
  assert.deepEqual(Object.keys(sent).filter(k => k !== "id").sort(), ["canGoBack", "canGoForward", "error", "loading", "ready", "title", "url"]);
  assert.equal(sent.title, "Next page");
  assert.equal(sent.canGoBack, true);
  assert.equal(sent.canGoForward, true);

  // Navigation IPC validates targets and calls back/forward/reload.
  await h.invoke("noetis:web-navigate", ID, "https://target.example/a");
  assert.equal(contents.loaded.at(-1), "https://target.example/a");
  await h.invoke("noetis:web-navigate", ID, "http://target.example/a");
  assert.equal(contents.loaded.at(-1), "http://target.example/a");
  await assert.rejects(h.invoke("noetis:web-navigate", ID, "file:///etc/passwd"));
  await assert.rejects(h.invoke("noetis:web-navigate", ID, "javascript:alert(1)"));
  await assert.rejects(h.invoke("noetis:web-navigate", ID, "http://127.0.0.1/"));
  await h.invoke("noetis:web-back", ID);
  await h.invoke("noetis:web-forward", ID);
  assert.equal(contents.backCalls, 1);
  assert.equal(contents.forwardCalls, 1);
  await h.invoke("noetis:web-reload", ID);
  assert.equal(contents.reloadCalls, 1);
  await h.invoke("noetis:web-open-external", ID);
  assert.deepEqual(h.external, ["http://target.example/a"]);

  // Selections are forwarded with a token and scaling.
  contents.url = "https://example.com/article";
  contents.emit("dom-ready");
  contents.ipc.emit("noetis:web-selection", { senderFrame: contents.mainFrame }, {
    quote: "Selected words", context: "Surrounding sentence.", url: "https://example.com/article",
    title: "Article", rect: { x: 10, y: 20, width: 80, height: 16 },
  });
  const selection = h.window.webContents.sent.filter(args => args[0] === "noetis:web-selection").at(-1)[1];
  assert.ok(selection.token);
  assert.equal(selection.selection.quote, "Selected words");
  assert.equal(selection.selection.context, "Surrounding sentence.");
  // Stale bar tokens are rejected.
  assert.equal(await h.invoke("noetis:web-bar", ID, { token: "bad", rect: {x:1,y:1,width:10,height:10}, html: "<div></div>" }), false);
  contents.ipc.emit("noetis:web-selection", { senderFrame: contents.mainFrame }, null);
  assert.equal(h.window.webContents.sent.filter(args => args[0] === "noetis:web-selection").at(-1)[1].selection, null);

  await h.invoke("noetis:web-close", ID);
  assert.equal(contents.destroyed, true);
  t.after(() => {});
});

test("extractContent uploads web-context, dedupes unchanged URL+text, and auto-extracts after debounce", async () => {
  const h = harness();
  await h.invoke("noetis:web-open", ID);
  const contents = h.views.at(-1).webContents;
  contents.emit("dom-ready");
  contents.emit("did-finish-load");
  await new Promise(resolve => setTimeout(resolve, 850));
  const posts = h.posts.filter(item => item.endpoint === `/api/p/${ID}/web-context`);
  assert.equal(posts.length, 1);
  assert.equal(posts[0].token, "test-token");
  assert.equal(posts[0].body.text, "Extracted article text.");

  // Trigger another load with unchanged URL+text: automatic upload is deduped.
  contents.emit("did-finish-load");
  await new Promise(resolve => setTimeout(resolve, 850));
  assert.equal(h.posts.filter(item => item.endpoint === `/api/p/${ID}/web-context`).length, 1);

  // Manual extractContent returns extracted data, dedupes by default, forces when requested.
  const manual = await h.invoke("noetis:web-extract-content", ID, false);
  assert.equal(manual.deduped, true);
  assert.equal(manual.text, "Extracted article text.");
  assert.equal(h.posts.filter(item => item.endpoint === `/api/p/${ID}/web-context`).length, 1);
  await h.invoke("noetis:web-extract-content", ID, true);
  assert.equal(h.posts.filter(item => item.endpoint === `/api/p/${ID}/web-context`).length, 2);

  // A changed text or URL uploads again.
  contents.extractResult = { url: "https://example.com/article", title: "Article", text: "New article text." };
  await h.invoke("noetis:web-extract-content", ID, false);
  assert.equal(h.posts.filter(item => item.endpoint === `/api/p/${ID}/web-context`).length, 3);
  await h.invoke("noetis:web-close", ID);
});

test("web selection bar forwards computed fonts, language, and target to the overlay", async () => {
  const h = harness();
  await h.invoke("noetis:web-open", ID);
  await h.invoke("noetis:web-display", ID, { x: 0, y: 94, width: 1000, height: 700 });
  const contents = h.views.at(-1).webContents;
  contents.url = "https://example.com/article";
  contents.emit("dom-ready");
  contents.ipc.emit("noetis:web-selection", { senderFrame: contents.mainFrame }, {
    quote: "Selected words", context: "Surrounding sentence.", url: "https://example.com/article",
    title: "Article", rect: { x: 10, y: 20, width: 80, height: 16 },
  });
  const token = h.window.webContents.sent.filter(args => args[0] === "noetis:web-selection").at(-1)[1].token;
  const before = h.views.length;
  const ok = await h.invoke("noetis:web-bar", ID, {
    token, rect: { x: 10, y: 20, width: 320, height: 72 }, html: "<div>bar</div>",
    theme: "warm", lang: "zh-Hant", target: "zh",
    fonts: { zh: '"Custom", serif', en: '"Custom En", serif', ui: '"Custom UI", sans-serif', bad: 123 },
  });
  assert.equal(ok, true);
  assert.equal(h.views.length, before + 1);
  const overlay = h.views.at(-1);
  const paint = overlay.webContents.sent.filter(args => args[0] === "noetis:toolbar-paint").at(-1)[1];
  assert.deepEqual({ ...paint.fonts }, { zh: '"Custom", serif', en: '"Custom En", serif', ui: '"Custom UI", sans-serif' });
  assert.equal(paint.lang, "zh-Hant");
  assert.equal(paint.target, "zh");
  assert.equal(paint.theme, "warm");
  assert.equal(paint.html, "<div>bar</div>");

  const long = "x".repeat(400);
  await h.invoke("noetis:web-bar", ID, {
    token, rect: { x: 10, y: 20, width: 320, height: 72 }, html: "<div>bar2</div>", theme: "dark",
    lang: "en", target: "en", fonts: { zh: long, en: 5, ui: '"UI", sans-serif' },
  });
  const paint2 = overlay.webContents.sent.filter(args => args[0] === "noetis:toolbar-paint").at(-1)[1];
  assert.equal(paint2.fonts.zh.length, 300);
  assert.equal("en" in paint2.fonts, false);
  assert.equal(paint2.fonts.ui, '"UI", sans-serif');
  assert.equal(paint2.theme, "dark");
});
