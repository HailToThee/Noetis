const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function loadModule() {
  const ctx = { window: { PR: {} } };
  ctx.PR = ctx.window.PR;
  const code = fs.readFileSync(
    path.join(__dirname, "../../noetis/web/js/common/provider-icons.js"),
    "utf8"
  );
  vm.runInNewContext(code, ctx);
  return ctx.window.PR;
}

test("provider-icons resolves CLI tools ahead of underlying model names", () => {
  const PR = loadModule();
  const models = [
    { id: "oc1", engine: "opencode", model: "opencode-go/deepseek-v4.1-flash", label: "DeepSeek via OpenCode" },
    { id: "cc1", engine: "claude", model: "opus", label: "Claude Opus 5.5" },
    { id: "cx1", engine: "codex", model: "", label: "GPT-6-Astra" },
    { id: "ag1", engine: "agy", model: "", label: "Antigravity" },
    { id: "ds1", engine: "openai", preset: "deepseek", model: "deepseek-flash", label: "DeepSeek V4.1 Flash" },
    { id: "ol1", engine: "openai", base_url: "http://127.0.0.1:11434/v1", model: "qwen3.5:9b", label: "Local Qwen" },
  ];

  // Historical OpenCode message without explicit provider or model_id
  assert.equal(PR.resolveProvider({ model: "opencode-go/deepseek-v4.1-flash#default" }, []), "opencode");
  // Lookup by model_id beats model text
  assert.equal(PR.resolveProvider({ model_id: "oc1", model: "DeepSeek V4.1 Flash" }, models), "opencode");
  assert.equal(PR.resolveProvider({ model_id: "cc1", model: "Claude Opus 5.5" }, models), "claude");
  assert.equal(PR.resolveProvider({ model_id: "cx1", model: "GPT-6-Astra" }, models), "codex");
  assert.equal(PR.resolveProvider({ model_id: "ag1", model: "Antigravity" }, models), "agy");
  // Direct API presets & base_url detection
  assert.equal(PR.resolveProvider({ model_id: "ds1", model: "DeepSeek V4.1 Flash" }, models), "deepseek");
  assert.equal(PR.resolveProvider({ model_id: "ol1", model: "Local Qwen" }, models), "ollama");
  // Explicit provider always wins
  assert.equal(PR.resolveProvider({ provider: "cursor", model: "claude-sonnet" }, models), "cursor");
  // Fallback
  assert.equal(PR.resolveProvider({ model: "MysteryModel-9000" }, models), "default");
});

test("providerIcon renders crisp currentColor SVG for all supported engines and presets", () => {
  const PR = loadModule();
  const keys = [
    "opencode", "claude", "codex", "agy", "cursor", "grok", "codebuddy", "qoder", "zcode",
    "openai", "anthropic", "gemini", "deepseek", "zhipu", "dashscope", "moonshot",
    "siliconflow", "modelscope", "openrouter", "groq", "cerebras", "ollama", "lmstudio", "default",
  ];
  for (const key of keys) {
    const svg = PR.providerIcon({ provider: key });
    assert.match(svg, new RegExp(`data-provider="${key}"`));
    assert.match(svg, /^<svg class="provider-icon"[^>]*fill="currentColor"[^>]*>.*<\/svg>$/);
    assert.ok(svg.length > 80, `icon ${key} should contain vector geometry`);
  }
});
