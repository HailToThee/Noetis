const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

test("selection toolbar preload applies dynamic reader fonts, language, target and theme", () => {
  let paint, domReady;
  const sent = [];
  const styles = new Map();
  const bar = { innerHTML: "", addEventListener() {} };
  const documentElement = {
    lang: "zh",
    dataset: { theme: "light" },
    style: {
      setProperty(name, value) { styles.set(name, value); },
      removeProperty(name) { styles.delete(name); },
    },
  };
  const sandbox = {
    window: {
      addEventListener(type, fn) { if (type === "DOMContentLoaded") domReady = fn; },
    },
    document: {
      documentElement,
      getElementById(id) { return id === "selbar" ? bar : null; },
    },
    require(name) {
      if (name !== "electron") throw new Error("unexpected require " + name);
      return {
        ipcRenderer: {
          on(channel, fn) { if (channel === "noetis:toolbar-paint") paint = fn; },
          send(...args) { sent.push(args); },
        },
      };
    },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../../electron/selection-toolbar-preload.cjs"), "utf8"), sandbox);
  domReady();
  paint(null, {
    token: "token-1",
    theme: "dark",
    html: '<div class="web-sel">bar</div>',
    lang: "en",
    target: "zh-Hant",
    fonts: { zh: '"Reader ZH", serif', en: '"Reader EN", serif', ui: '"Reader UI", sans-serif' },
  });
  assert.equal(documentElement.lang, "en");
  assert.equal(documentElement.dataset.target, "zh-Hant");
  assert.equal(documentElement.dataset.theme, "dark");
  assert.equal(styles.get("--reader-zh"), '"Reader ZH", serif');
  assert.equal(styles.get("--reader-en"), '"Reader EN", serif');
  assert.equal(styles.get("--ui"), '"Reader UI", sans-serif');
  assert.equal(bar.innerHTML, '<div class="web-sel">bar</div>');

  paint(null, {
    token: "token-2",
    theme: "warm",
    html: "next",
    lang: "",
    target: "",
    fonts: { zh: "z".repeat(500), en: 7 },
  });
  assert.equal(documentElement.lang, "zh-CN");
  assert.equal(documentElement.dataset.target, "");
  assert.equal(styles.get("--reader-zh").length, 300);
  assert.equal(styles.has("--reader-en"), false);
  assert.equal(bar.innerHTML, "next");
});
