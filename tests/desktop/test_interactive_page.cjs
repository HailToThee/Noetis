const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

class FakeNode {
  constructor(nodeType) {
    this.nodeType = nodeType;
    this.parentElement = null;
  }
}

function makeDocument() {
  const document = {
    nodeType: 9,
    adoptedStyleSheets: [],
    listeners: new Map(),
    createElement(tag) { return new FakeElement(tag, document); },
    addEventListener(type, fn) { if (!this.listeners.has(type)) this.listeners.set(type, []); this.listeners.get(type).push(fn); },
    querySelectorAll(selector) {
      const tags = selector.split(",").map(part => part.trim().toLowerCase());
      const found = [];
      const walk = node => {
        for (const child of node.childNodes) {
          if (child.nodeType !== 1) continue;
          const tag = child.tagName.toLowerCase();
          if (tags.some(part => part.split(/[.#\[]/)[0] === tag)) found.push(child);
          walk(child);
        }
      };
      walk(this.body);
      return found;
    },
  };
  document.documentElement = new FakeElement("html", document);
  document.body = new FakeElement("body", document);
  document.documentElement.append(document.body);
  return document;
}

class FakeElement extends FakeNode {
  constructor(tag, document) {
    super(1);
    this.tagName = tag.toUpperCase();
    this.ownerDocument = document;
    this.childNodes = [];
    this.attributes = {};
    this.style = {};
    this.hidden = false;
    this.computed = {};
    this.parentElement = null;
  }
  get children() { return this.childNodes.filter(node => node.nodeType === 1); }
  getAttribute(name) { return Object.hasOwn(this.attributes, name) ? this.attributes[name] : null; }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  hasAttribute(name) { return Object.hasOwn(this.attributes, name); }
  append(...nodes) {
    for (const node of nodes) {
      if (node.parentElement) node.parentElement.childNodes = node.parentElement.childNodes.filter(item => item !== node);
      node.parentElement = this;
      this.childNodes.push(node);
    }
    return this;
  }
  appendChild(node) { return this.append(node); }
  get textContent() {
    return this.childNodes.map(node => node.nodeType === 3 ? node.nodeValue : node.textContent).join("");
  }
  get innerText() {
    return this.childNodes.map(node => node.nodeType === 3 ? node.nodeValue : node.innerText).join("");
  }
  querySelector(selector) {
    const tags = selector.split(",").map(part => part.trim().toLowerCase().split(/[.#\[]/)[0]);
    const walk = node => {
      for (const child of node.childNodes) {
        if (child.nodeType !== 1) continue;
        if (tags.includes(child.tagName.toLowerCase())) return child;
        const found = walk(child);
        if (found) return found;
      }
      return null;
    };
    return walk(this);
  }
  querySelectorAll(selector) {
    const tags = selector.split(",").map(part => part.trim().toLowerCase());
    const result = [];
    const walk = node => {
      for (const child of node.childNodes) {
        if (child.nodeType !== 1) continue;
        if (tags.includes(child.tagName.toLowerCase())) result.push(child);
        walk(child);
      }
    };
    walk(this);
    return result;
  }
  matches(selector) {
    return selector.split(",").some(part => {
      part = part.trim().toLowerCase();
      if (part === "input" || part === "textarea" || part === "select" || part === "option") return this.tagName.toLowerCase() === part;
      if (part === "[contenteditable=\"true\"]") return this.getAttribute("contenteditable") === "true";
      return false;
    });
  }
  closest(selector) {
    for (let node = this; node; node = node.parentElement) {
      if (node.matches && node.matches(selector)) return node;
    }
    return null;
  }
}

class FakeText extends FakeNode {
  constructor(value) { super(3); this.nodeValue = value; }
  get textContent() { return this.nodeValue; }
  get innerText() { return this.nodeValue; }
}

function text(value) { return new FakeText(value); }
function el(document, tag, attrs = {}, ...children) {
  const node = new FakeElement(tag, document);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "hidden") node.hidden = !!value;
    else if (key === "computed") node.computed = value;
    else node.setAttribute(key, value);
  }
  for (const child of children) {
    if (typeof child === "string") node.append(text(child));
    else node.append(child);
  }
  return node;
}

function loadPage() {
  const document = makeDocument();
  const sent = [];
  const windowListeners = new Map();
  let selection = null;
  const sandbox = {
    document,
    window: {
      addEventListener(type, fn) { if (!windowListeners.has(type)) windowListeners.set(type, []); windowListeners.get(type).push(fn); },
      getSelection: () => selection,
      location: { href: "https://example.com/article" },
      innerWidth: 1200,
    },
    location: { href: "https://example.com/article" },
    navigator: { userAgent: "Mozilla/5.0 Electron/45 Chrome/140" },
    require: name => { if (name !== "electron") throw new Error("unexpected require " + name); return { ipcRenderer: sandbox.ipcRenderer }; },
    CSSStyleSheet: class { replaceSync() {} },
    MutationObserver: class { observe() {} disconnect() {} },
    IntersectionObserver: class { observe() {} unobserve() {} disconnect() {} },
    ipcRenderer: { send: (...args) => sent.push(args), on() {} },
    TextEncoder,
    Node: { TEXT_NODE: 3 },
    NodeFilter: { SHOW_TEXT: 4 },
    getComputedStyle: node => ({ display: "block", visibility: "visible", opacity: "1", ...(node.computed || {}) }),
    setTimeout: (fn, ms) => setTimeout(fn, ms),
    clearTimeout: id => clearTimeout(id),
    requestAnimationFrame: fn => fn(),
  };
  sandbox.globalThis = sandbox;
  document.getSelection = () => selection;
  const code = fs.readFileSync(path.join(__dirname, "../../electron/interactive-page.js"), "utf8");
  vm.runInNewContext(code, sandbox, { filename: "interactive-page.js" });
  return { document, sandbox, sent, setSelection(value) { selection = value; }, fire(type, event) { for (const fn of document.listeners.get(type) || []) fn(event); } };
}

test("extractWebPage preserves headings, code, tables, figure captions and TeX source while skipping noise", () => {
  const page = loadPage();
  const { document: d } = page;
  const katex = el(d, "span", { class: "katex" },
    el(d, "span", { class: "katex-mathml" }, el(d, "math", {}, el(d, "annotation", { encoding: "application/x-tex" }, "E = mc^2"))),
    el(d, "span", { class: "katex-html" }, "E=mc2"));
  const displayKatex = el(d, "span", { class: "katex" },
    el(d, "span", { class: "katex-mathml" }, el(d, "math", {}, el(d, "annotation", { encoding: "application/x-tex" }, "E = mc^2"))));
  const display = el(d, "span", { class: "katex-display" }, displayKatex);
  const mjx = el(d, "mjx-container", { display: "true" }, el(d, "math", {}, el(d, "annotation", { encoding: "application/x-tex" }, "\\sum_i x_i")));
  const pre = el(d, "pre", {}, el(d, "code", { class: "language-python" }, "print('hi')\nx = 1"));
  const table = el(d, "table", {},
    el(d, "caption", {}, "Results table"),
    el(d, "tr", {}, el(d, "th", {}, "Method"), el(d, "th", {}, "Score")),
    el(d, "tr", {}, el(d, "td", {}, "Ours"), el(d, "td", {}, "99.1")));
  const figure = el(d, "figure", {}, el(d, "img", { alt: "System overview" }), el(d, "figcaption", {}, "Figure 1: Architecture overview."));
  const hidden = el(d, "div", { hidden: true }, "hidden secret");
  const script = el(d, "script", {}, "window.evil = 1");
  const nav = el(d, "nav", {}, "Site navigation");
  const article = el(d, "article", {},
    el(d, "h1", {}, "Main Title"),
    el(d, "p", {}, "First paragraph with ", el(d, "strong", {}, "bold"), " text and ", katex, "."),
    display,
    mjx,
    pre,
    table,
    figure,
    hidden,
    script,
    nav,
    el(d, "p", {}, "Last paragraph."));
  d.body.append(article);
  const result = page.sandbox.noetisExtractWebPage();
  assert.equal(result.url, "https://example.com/article");
  assert.match(result.text, /^# Main Title/);
  assert.match(result.text, /First paragraph with bold text and \$E = mc\^2\$\./);
  assert.match(result.text, /\$\$E = mc\^2\$\$/);
  assert.match(result.text, /\$\$\\sum_i x_i\$\$/);
  assert.match(result.text, /```python\nprint\('hi'\)\nx = 1\n```/);
  assert.match(result.text, /Results table/);
  assert.match(result.text, /\| Method \| Score \|/);
  assert.match(result.text, /\| Ours \| 99\.1 \|/);
  assert.match(result.text, /!\[System overview\]/);
  assert.match(result.text, /Figure 1: Architecture overview\./);
  assert.match(result.text, /Last paragraph\./);
  assert.doesNotMatch(result.text, /hidden secret|window\.evil|Site navigation/);
});

test("extractWebPage falls back to visible body when article/main is hidden or tiny", () => {
  const page = loadPage();
  const { document: d } = page;
  d.body.append(el(d, "article", { hidden: true }, "Hidden article text ".repeat(20)));
  d.body.append(el(d, "main", {}, el(d, "p", {}, "Visible body content fallback text.")));
  const result = page.sandbox.noetisExtractWebPage();
  assert.match(result.text, /Visible body content fallback text\./);
  assert.doesNotMatch(result.text, /Hidden article text/);
});

test("web selection payload sends quote, context, rect, url and title", async () => {
  const page = loadPage();
  const { document: d } = page;
  const paragraph = el(d, "p", {}, "Before the selected sentence. Selected sentence follows here. After the quote.");
  d.body.append(paragraph);
  const textNode = paragraph.childNodes[0];
  const range = {
    startContainer: textNode, endContainer: textNode, startOffset: 6, endOffset: 42,
    getBoundingClientRect: () => ({ left: 30, top: 80, width: 120, height: 18 }),
    getClientRects: () => [],
  };
  const selection = {
    isCollapsed: false, rangeCount: 1, getRangeAt: () => range,
    toString: () => textNode.nodeValue.slice(6, 42),
  };
  page.setSelection(selection);
  page.fire("selectionchange", {});
  await new Promise(resolve => setTimeout(resolve, 80));
  const sent = page.sent.filter(args => args[0] === "noetis:web-selection").at(-1);
  assert.ok(sent, "selection message was sent");
  const payload = sent[1];
  assert.equal(payload.quote, textNode.nodeValue.slice(6, 42).trim());
  assert.match(payload.context, /Before the selected sentence\./);
  assert.deepEqual({ ...payload.rect }, { x: 30, y: 80, width: 120, height: 18 });
  assert.equal(payload.url, "https://example.com/article");
});
