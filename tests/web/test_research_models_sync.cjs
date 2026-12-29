"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const RESEARCH_JS = fs.readFileSync(
  path.join(__dirname, "../../noetis/web/js/research.js"),
  "utf8"
);

function makeElement(id) {
  const listeners = new Map();
  let _html = "";
  let _value = "";
  const el = {
    id,
    value: "",
    textContent: "",
    hidden: false,
    dataset: {},
    style: { setProperty() {} },
    classList: {
      toggle() {},
      add() {},
      remove() {},
      contains() { return false; },
    },
    clientWidth: 1200,
    clientHeight: 720,
    getBoundingClientRect() { return { width: 240, height: 200 }; },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatch(type, ev = {}) {
      for (const fn of listeners.get(type) || []) fn({ target: el, ...ev });
    },
    focus() {},
    close() {},
    showModal() {},
    querySelector() { return null; },
    get innerHTML() { return _html; },
    set innerHTML(v) {
      _html = String(v);
      const sel = _html.match(/<option value="([^"]+)"[^>]*selected/);
      if (sel) _value = sel[1];
      else {
        const first = _html.match(/<option value="([^"]+)"/);
        if (first) _value = first[1];
      }
    },
    get value() { return _value; },
    set value(v) { _value = String(v); },
  };
  return el;
}

function loadResearchHarness(fetchMap) {
  const els = new Map();
  const getEl = (sel) => {
    const key = sel.replace(/^#/, "");
    if (!els.has(key)) els.set(key, makeElement(key));
    return els.get(key);
  };
  const docListeners = new Map();
  const winListeners = new Map();
  const prListeners = new Map();
  const document = {
    hidden: false,
    body: { classList: { add() {}, remove() {}, toggle() {} } },
    querySelector: getEl,
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
    dispatch(type, ev = {}) {
      for (const fn of docListeners.get(type) || []) fn(ev);
    },
  };
  const PR = {
    t: (s) => s,
    on(type, fn) {
      if (!prListeners.has(type)) prListeners.set(type, []);
      prListeners.get(type).push(fn);
    },
    emit(type, payload) {
      for (const fn of prListeners.get(type) || []) fn(payload);
    },
  };
  const window = {
    PR,
    innerWidth: 1200,
    innerHeight: 720,
    addEventListener(type, fn) {
      if (!winListeners.has(type)) winListeners.set(type, []);
      winListeners.get(type).push(fn);
    },
    removeEventListener() {},
    dispatch(type, ev = {}) {
      for (const fn of winListeners.get(type) || []) fn(ev);
    },
  };
  const sandbox = {
    window,
    document,
    PR,
    localStorage: { getItem() { return null; }, setItem() {} },
    getComputedStyle: () => ({ display: "block" }),
    setTimeout,
    clearTimeout,
    AbortController,
    fetch: async (url) => {
      const data = typeof fetchMap[url] === "function" ? fetchMap[url]() : fetchMap[url];
      return { ok: true, status: 200, json: async () => data };
    },
  };
  vm.runInNewContext(RESEARCH_JS, sandbox, { filename: "research.js" });
  return { els, getEl, window, document, PR };
}

test("AutoResearch syncs Ask AI models on storage, focus, and preserves user selection", async () => {
  let currentModels = [
    { id: "m1", label: "Model One", engine: "opencode" },
    { id: "m2", label: "Model Two", engine: "codex" },
  ];
  let currentDefault = "m1";
  let chatModelsCalls = 0;

  const h = loadResearchHarness({
    "/api/research/projects": () => ({
      token: "tok",
      projects: [{ id: "p1", name: "Demo" }],
      models: currentModels,
      default_model: currentDefault,
      playbooks: [],
      browser_available: false,
    }),
    "/api/research/projects/p1": () => ({
      project: { id: "p1", name: "Demo" },
      tree: { roots: [], nodes: [] },
      threads: [],
    }),
    "/api/chat/models": () => {
      chatModelsCalls++;
      return { models: currentModels, default: currentDefault };
    },
  });

  await new Promise((r) => setTimeout(r, 20));
  const sel = h.getEl("#arModel");
  assert.equal(sel.value, "m1");
  assert.match(sel.innerHTML, /Model One/);
  assert.doesNotMatch(sel.innerHTML, /Model Three/);

  // Simulate adding a new Ask AI model in Settings (another tab) and making it default
  currentModels = [
    ...currentModels,
    { id: "m3", label: "Model Three", engine: "openai" },
  ];
  currentDefault = "m3";
  h.window.dispatch("storage", { key: "noetis-chat-models-changed" });
  await new Promise((r) => setTimeout(r, 20));

  assert.equal(chatModelsCalls, 1);
  assert.match(sel.innerHTML, /Model Three/);
  assert.equal(sel.value, "m3");

  // User explicitly picks m2, then a 4th model is imported and window refocuses
  sel.value = "m2";
  sel.dispatch("change");
  currentModels = [
    ...currentModels,
    { id: "m4", label: "Model Four", engine: "claude" },
  ];
  h.window.dispatch("focus");
  await new Promise((r) => setTimeout(r, 20));

  assert.equal(chatModelsCalls, 2);
  assert.match(sel.innerHTML, /Model Four/);
  assert.equal(sel.value, "m2");

  // If user's chosen model m2 is deleted, fallback to current default m3
  currentModels = currentModels.filter((m) => m.id !== "m2");
  await h.PR.refreshModels();
  assert.equal(sel.value, "m3");
  assert.doesNotMatch(sel.innerHTML, /Model Two/);
});
