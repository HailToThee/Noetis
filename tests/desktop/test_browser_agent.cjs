const assert = require("node:assert/strict");
const http = require("node:http");
const { test } = require("node:test");
const { createBrowserAgent, detectHumanGate } = require("../../electron/browser-agent.cjs");

function postJson(url, headers, body) {
  return new Promise((resolve, reject) => {
    const payload = JSON.stringify(body);
    const req = http.request(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(payload), ...headers },
    }, res => {
      let data = "";
      res.setEncoding("utf8");
      res.on("data", chunk => { data += chunk; });
      res.on("end", () => resolve({ status: res.statusCode, json: JSON.parse(data || "{}") }));
    });
    req.on("error", reject);
    req.end(payload);
  });
}

test("detectHumanGate flags login, payment, and anti-bot challenge pages", () => {
  assert.ok(detectHumanGate("https://accounts.google.com/v3/signin", "Sign in", ""));
  assert.ok(detectHumanGate("https://checkout.stripe.com/c/pay/123", "Checkout", ""));
  assert.ok(detectHumanGate("https://example.com", "Just a moment...", "Verify you are human"));
  assert.equal(detectHumanGate("https://arxiv.org/abs/2601.00001", "arXiv paper", "Abstract text"), "");
});

test("browser agent enforces bearer auth, blocks private URLs, and handles state/screenshot/password guard", async () => {
  const inputEvents = [];
  const contents = {
    isDestroyed: () => false,
    getURL: () => "https://arxiv.org/abs/2601.00001",
    getTitle: () => "Sample Paper",
    navigationHistory: { canGoBack: () => true, canGoForward: () => false, goBack() {} },
    focus() {},
    sendInputEvent(ev) { inputEvents.push(ev); },
    async insertText() {},
    async loadURL() {},
    on(ev, fn) { if (ev === "did-stop-loading") setImmediate(fn); },
    removeListener() {},
    async capturePage() {
      return {
        isEmpty: () => false,
        getSize: () => ({ width: 800, height: 600 }),
        resize: () => this,
        toPNG: () => Buffer.from("png-bytes"),
      };
    },
    async executeJavaScriptInIsolatedWorld(_world, [{ code }]) {
      if (code.includes("__noetisAgentRefs = refs")) {
        return {
          url: "https://arxiv.org/abs/2601.00001",
          title: "Sample Paper",
          viewport: { width: 800, height: 600 },
          scroll: { x: 0, y: 0, height: 1800 },
          elements: [{ ref: "e1", role: "textbox", name: "Password", in_viewport: true }],
          text: "Abstract: test paper.",
          truncated: false,
        };
      }
      return { ok: true, x: 100, y: 200, tag: "input", type: "password" };
    },
  };

  let registered = null;
  const agent = createBrowserAgent({
    getController: () => ({ ensureAgentEntry: async () => ({ contents }) }),
    backendJson: async (endpoint, token, body) => {
      if (endpoint === "/api/library") return { token: "backend-tok" };
      registered = { endpoint, token, body };
      return { ok: true };
    },
    getWindow: () => null,
  });

  try {
    await agent.registerWithBackend();
    assert.equal(registered.endpoint, "/api/agent/browser/register");
    assert.equal(registered.token, "backend-tok");
    const { url, secret } = registered.body;
    assert.match(url, /^http:\/\/127\.0\.0\.1:\d+\/action$/);

    // Reject missing/bad bearer token
    const bad = await postJson(url, {}, { action: "state" });
    assert.equal(bad.status, 403);

    // Read state
    const stateRes = await postJson(url, { Authorization: `Bearer ${secret}` }, { action: "state" });
    assert.equal(stateRes.status, 200);
    assert.equal(stateRes.json.ok, true);
    assert.equal(stateRes.json.result.title, "Sample Paper");
    assert.equal(stateRes.json.result.elements[0].ref, "e1");

    // Capture screenshot
    const shotRes = await postJson(url, { Authorization: `Bearer ${secret}` }, { action: "screenshot" });
    assert.equal(shotRes.status, 200);
    assert.equal(shotRes.json.result.mime_type, "image/png");
    assert.equal(shotRes.json.result.data_base64, Buffer.from("png-bytes").toString("base64"));

    // Reject non-public URL navigation (SSRF protection)
    const ssrfRes = await postJson(url, { Authorization: `Bearer ${secret}` }, {
      action: "navigate", params: { url: "http://127.0.0.1:8080/api/config" },
    });
    assert.equal(ssrfRes.status, 400);
    assert.equal(ssrfRes.json.ok, false);

    // Refuse typing into password inputs and return needs_human
    const pwRes = await postJson(url, { Authorization: `Bearer ${secret}` }, {
      action: "type", params: { ref: "e1", text: "secret" },
    });
    assert.equal(pwRes.status, 200);
    assert.equal(pwRes.json.result.needs_human, true);
    assert.equal(inputEvents.length, 0);
  } finally {
    agent.close();
  }
});
