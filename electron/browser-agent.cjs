/* Built-in Electron browser agent controller: isolated-world accessibility snapshot,
   trusted input dispatch, viewport screenshot capture, and loopback-only HTTP bridge
   for the Python backend MCP / AutoResearch runtime. */
const crypto = require('node:crypto');
const http = require('node:http');
const { webUrl } = require('./interactive-network.cjs');

const AGENT_WORLD = 998;
const MAX_ELEMENTS = 160;
const MAX_TEXT_CHARS = 8000;
const NAV_TIMEOUT_MS = 15000;

const HUMAN_GATE_HOSTS = /(^|\.)(accounts\.google\.com|challenges\.cloudflare\.com|hcaptcha\.com|recaptcha\.net|checkout\.stripe\.com|pay\.google\.com|paypal\.com)$/i;
const HUMAN_GATE_TEXT = /(verify you are human|just a moment\.\.\.|checking your browser|enable javascript and cookies to continue|i'm not a robot|cloudflare turnstile|captcha)/i;

function detectHumanGate(url, title, text) {
  try {
    const parsed = new URL(url || '');
    if (HUMAN_GATE_HOSTS.test(parsed.hostname)) {
      return `Protected authentication, payment, or anti-bot host (${parsed.hostname}). Please complete this step directly in the browser pane.`;
    }
  } catch { /* ignore */ }
  const sample = `${title || ''}\n${String(text || '').slice(0, 1200)}`;
  if (HUMAN_GATE_TEXT.test(sample)) {
    return 'Anti-bot or CAPTCHA verification detected. Please complete it directly in the browser pane.';
  }
  return '';
}

function sleep(ms) {
  return new Promise(resolve => setTimeout(resolve, ms));
}

function waitForLoad(contents, timeoutMs = NAV_TIMEOUT_MS) {
  return new Promise(resolve => {
    if (!contents || contents.isDestroyed()) return resolve();
    let done = false;
    const finish = () => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      contents.removeListener('did-stop-loading', finish);
      contents.removeListener('did-fail-load', finish);
      contents.removeListener('destroyed', finish);
      resolve();
    };
    const timer = setTimeout(finish, timeoutMs);
    contents.on('did-stop-loading', finish);
    contents.on('did-fail-load', finish);
    contents.on('destroyed', finish);
  });
}

function snapshotScript(maxElements, maxTextChars) {
  return `(() => {
    const MAX_EL = ${Number(maxElements) || MAX_ELEMENTS};
    const MAX_TXT = ${Number(maxTextChars) || MAX_TEXT_CHARS};
    const refs = new Map();
    globalThis.__noetisAgentRefs = refs;
    const vw = window.innerWidth || 1;
    const vh = window.innerHeight || 1;

    function isVisible(el) {
      if (!el || el.nodeType !== 1) return false;
      const style = getComputedStyle(el);
      if (style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity) === 0) return false;
      const rect = el.getBoundingClientRect();
      return rect.width >= 2 && rect.height >= 2;
    }

    function roleOf(el) {
      const explicit = (el.getAttribute('role') || '').trim().toLowerCase();
      if (explicit) return explicit;
      const tag = el.tagName.toLowerCase();
      if (tag === 'a' && el.hasAttribute('href')) return 'link';
      if (tag === 'button') return 'button';
      if (tag === 'textarea') return 'textbox';
      if (tag === 'select') return 'combobox';
      if (tag === 'summary') return 'button';
      if (tag === 'input') {
        const type = (el.getAttribute('type') || 'text').toLowerCase();
        if (type === 'hidden') return '';
        if (['button', 'submit', 'reset'].includes(type)) return 'button';
        if (type === 'checkbox') return 'checkbox';
        if (type === 'radio') return 'radio';
        if (type === 'search') return 'searchbox';
        return 'textbox';
      }
      if (/^h[1-6]$/.test(tag)) return 'heading';
      return '';
    }

    function labelOf(el) {
      const aria = el.getAttribute('aria-label');
      if (aria && aria.trim()) return aria.trim();
      const labelledBy = el.getAttribute('aria-labelledby');
      if (labelledBy) {
        const parts = labelledBy.split(/\\s+/).map(id => document.getElementById(id)?.innerText || '').filter(Boolean);
        if (parts.length) return parts.join(' ').trim();
      }
      if (el.id) {
        const lab = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
        if (lab && lab.innerText.trim()) return lab.innerText.trim();
      }
      const text = (el.innerText || el.value || el.getAttribute('placeholder') || el.getAttribute('title') || el.getAttribute('alt') || '').replace(/\\s+/g, ' ').trim();
      return text.slice(0, 120);
    }

    const INTERACTIVE = new Set(['link', 'button', 'textbox', 'searchbox', 'combobox', 'checkbox', 'radio', 'tab', 'menuitem', 'switch', 'option']);
    const candidates = document.querySelectorAll('a[href], button, input, textarea, select, summary, [role], h1, h2, h3, [tabindex]');
    const elements = [];
    let idx = 0;

    for (const el of candidates) {
      if (elements.length >= MAX_EL) break;
      const role = roleOf(el);
      if (!role || (!INTERACTIVE.has(role) && role !== 'heading')) continue;
      if (!isVisible(el)) continue;
      const rect = el.getBoundingClientRect();
      const inView = rect.bottom >= -120 && rect.top <= vh + 240 && rect.right >= 0 && rect.left <= vw;
      if (!inView && role !== 'heading') continue;
      const name = labelOf(el);
      if (!name && role !== 'textbox' && role !== 'searchbox' && role !== 'combobox') continue;
      const ref = 'e' + (++idx);
      refs.set(ref, el);
      const item = {
        ref,
        role,
        name: name || (el.getAttribute('placeholder') || ''),
        in_viewport: rect.bottom >= 0 && rect.top <= vh,
      };
      if (el.tagName === 'A' && el.href) item.href = String(el.href).slice(0, 300);
      if (['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName)) {
        const type = (el.getAttribute('type') || '').toLowerCase();
        if (type === 'password') item.value = '[redacted]';
        else if (type === 'checkbox' || type === 'radio') item.checked = !!el.checked;
        else if (el.value) item.value = String(el.value).slice(0, 120);
      }
      if (el.disabled || el.getAttribute('aria-disabled') === 'true') item.disabled = true;
      elements.push(item);
    }

    const root = document.querySelector('article, main, [role="main"]') || document.body;
    const rawText = String(root?.innerText || document.body?.innerText || '')
      .replace(/[ \\t]+/g, ' ')
      .replace(/\\n{3,}/g, '\\n\\n')
      .trim();

    return {
      url: location.href,
      title: document.title || '',
      viewport: { width: vw, height: vh },
      scroll: {
        x: Math.round(window.scrollX || 0),
        y: Math.round(window.scrollY || 0),
        height: Math.round(document.documentElement?.scrollHeight || document.body?.scrollHeight || vh),
      },
      elements,
      text: rawText.slice(0, MAX_TXT),
      truncated: rawText.length > MAX_TXT,
    };
  })()`;
}

function locateRefScript(ref, clearValue = false) {
  return `(() => {
    const refs = globalThis.__noetisAgentRefs;
    const el = refs && refs.get(${JSON.stringify(String(ref || ''))});
    if (!el || !el.isConnected) return { ok: false, error: 'Element ref not found or stale; call browser_state again.' };
    el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
    const rect = el.getBoundingClientRect();
    if (rect.width < 1 || rect.height < 1) return { ok: false, error: 'Element is not visible.' };
    if (${clearValue ? 'true' : 'false'} && ('value' in el)) {
      el.focus();
      el.value = '';
      el.dispatchEvent(new Event('input', { bubbles: true }));
    }
    return {
      ok: true,
      x: Math.round(rect.left + rect.width / 2),
      y: Math.round(rect.top + rect.height / 2),
      tag: el.tagName.toLowerCase(),
      type: (el.getAttribute('type') || '').toLowerCase(),
    };
  })()`;
}

function scrollScript(direction, amount) {
  return `(() => {
    const vh = window.innerHeight || 720;
    const step = Math.round(${Number(amount) > 0 ? Number(amount) : 0.75} * vh);
    const dir = ${JSON.stringify(String(direction || 'down'))};
    if (dir === 'top') window.scrollTo({ top: 0, behavior: 'instant' });
    else if (dir === 'bottom') window.scrollTo({ top: document.documentElement.scrollHeight, behavior: 'instant' });
    else if (dir === 'up') window.scrollBy({ top: -step, behavior: 'instant' });
    else window.scrollBy({ top: step, behavior: 'instant' });
    return { y: Math.round(window.scrollY || 0), height: Math.round(document.documentElement.scrollHeight || vh) };
  })()`;
}

function createBrowserAgent({ getController, backendJson, getWindow }) {
  const secret = crypto.randomBytes(32).toString('hex');
  let server = null;
  let listenUrl = '';

  async function ensureContents() {
    const ctrl = getController?.();
    if (!ctrl) throw new Error('Interactive web controller is not initialized');
    const entry = await ctrl.ensureAgentEntry();
    if (!entry || !entry.contents || entry.contents.isDestroyed()) {
      throw new Error('Built-in browser view is not ready');
    }
    return { entry, contents: entry.contents, ctrl };
  }

  async function readState(contents) {
    const snap = await contents.executeJavaScriptInIsolatedWorld(AGENT_WORLD, [
      { code: snapshotScript(MAX_ELEMENTS, MAX_TEXT_CHARS) },
    ]);
    const url = contents.getURL() || snap.url || '';
    const title = contents.getTitle() || snap.title || '';
    const gate = detectHumanGate(url, title, snap.text);
    return {
      ...snap,
      url,
      title,
      canGoBack: Boolean(contents.navigationHistory?.canGoBack?.() ?? contents.canGoBack?.()),
      canGoForward: Boolean(contents.navigationHistory?.canGoForward?.() ?? contents.canGoForward?.()),
      needs_human: Boolean(gate),
      ...(gate ? { needs_human_reason: gate } : {}),
    };
  }

  async function dispatchAction(action, params = {}) {
    const { entry, contents, ctrl } = await ensureContents();

    if (action === 'state') {
      return await readState(contents);
    }

    if (action === 'screenshot') {
      const image = await contents.capturePage();
      if (!image || image.isEmpty()) throw new Error('Failed to capture browser viewport');
      const size = image.getSize();
      const scaled = size.width > 1280 ? image.resize({ width: 1280 }) : image;
      const outSize = scaled.getSize();
      return {
        mime_type: 'image/png',
        data_base64: scaled.toPNG().toString('base64'),
        width: outSize.width,
        height: outSize.height,
        url: contents.getURL(),
        title: contents.getTitle(),
      };
    }

    if (action === 'navigate') {
      const raw = String(params.url || '').trim();
      const target = webUrl(raw.includes('://') ? raw : 'https://' + raw);
      if (!target) throw new Error('Only public http/https URLs are allowed');
      const loadDone = waitForLoad(contents);
      await contents.loadURL(target.href);
      await loadDone;
      await sleep(350);
      if (typeof ctrl.syncAgentEntry === 'function') {
        void ctrl.syncAgentEntry(entry).catch(() => {});
      }
      return await readState(contents);
    }

    if (action === 'click') {
      const ref = String(params.ref || '').trim();
      if (!ref) throw new Error('Missing element ref');
      const curState = await readState(contents);
      if (curState.needs_human) return curState;
      const loc = await contents.executeJavaScriptInIsolatedWorld(AGENT_WORLD, [
        { code: locateRefScript(ref, false) },
      ]);
      if (!loc?.ok) throw new Error(loc?.error || 'Element not found');
      const navPromise = waitForLoad(contents, 2500);
      contents.focus();
      contents.sendInputEvent({ type: 'mouseMove', x: loc.x, y: loc.y });
      contents.sendInputEvent({ type: 'mouseDown', x: loc.x, y: loc.y, button: 'left', clickCount: 1 });
      contents.sendInputEvent({ type: 'mouseUp', x: loc.x, y: loc.y, button: 'left', clickCount: 1 });
      await Promise.race([navPromise, sleep(700)]);
      await sleep(250);
      return await readState(contents);
    }

    if (action === 'type') {
      const ref = String(params.ref || '').trim();
      const text = String(params.text ?? '');
      if (!ref) throw new Error('Missing element ref');
      const curState = await readState(contents);
      if (curState.needs_human) return curState;
      const loc = await contents.executeJavaScriptInIsolatedWorld(AGENT_WORLD, [
        { code: locateRefScript(ref, params.clear !== false) },
      ]);
      if (!loc?.ok) throw new Error(loc?.error || 'Element not found');
      if (loc.type === 'password') {
        return {
          ...curState,
          needs_human: true,
          needs_human_reason: 'Password input detected; please enter credentials directly in the browser pane.',
        };
      }
      contents.focus();
      contents.sendInputEvent({ type: 'mouseDown', x: loc.x, y: loc.y, button: 'left', clickCount: 1 });
      contents.sendInputEvent({ type: 'mouseUp', x: loc.x, y: loc.y, button: 'left', clickCount: 1 });
      await sleep(80);
      if (text) await contents.insertText(text);
      if (params.submit) {
        const navPromise = waitForLoad(contents, 3500);
        contents.sendInputEvent({ type: 'keyDown', keyCode: 'Return' });
        contents.sendInputEvent({ type: 'char', keyCode: '\r' });
        contents.sendInputEvent({ type: 'keyUp', keyCode: 'Return' });
        await Promise.race([navPromise, sleep(1200)]);
      } else {
        await sleep(200);
      }
      return await readState(contents);
    }

    if (action === 'scroll') {
      await contents.executeJavaScriptInIsolatedWorld(AGENT_WORLD, [
        { code: scrollScript(params.direction || 'down', params.amount) },
      ]);
      await sleep(280);
      return await readState(contents);
    }

    if (action === 'back') {
      const nav = contents.navigationHistory;
      if (nav?.canGoBack?.()) {
        const navPromise = waitForLoad(contents, 4000);
        nav.goBack();
        await Promise.race([navPromise, sleep(800)]);
      } else if (contents.canGoBack?.()) {
        const navPromise = waitForLoad(contents, 4000);
        contents.goBack();
        await Promise.race([navPromise, sleep(800)]);
      }
      await sleep(250);
      return await readState(contents);
    }

    throw new Error(`Unsupported browser action: ${action}`);
  }

  function start() {
    if (server) return Promise.resolve(listenUrl);
    return new Promise((resolve, reject) => {
      server = http.createServer((req, res) => {
        const auth = String(req.headers.authorization || '');
        if (auth !== `Bearer ${secret}`) {
          res.writeHead(403, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ error: 'Forbidden' }));
          return;
        }
        if (req.method !== 'POST' || req.url !== '/action') {
          res.writeHead(404, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ error: 'Not found' }));
          return;
        }
        let body = '';
        req.on('data', chunk => {
          body += chunk;
          if (body.length > 2 * 1024 * 1024) req.destroy();
        });
        req.on('end', async () => {
          try {
            const payload = JSON.parse(body || '{}');
            const result = await dispatchAction(payload.action, payload.params || {});
            res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
            res.end(JSON.stringify({ ok: true, result }));
          } catch (error) {
            res.writeHead(400, { 'Content-Type': 'application/json; charset=utf-8' });
            res.end(JSON.stringify({ ok: false, error: String(error?.message || error) }));
          }
        });
      });
      server.on('error', reject);
      server.listen(0, '127.0.0.1', () => {
        const addr = server.address();
        listenUrl = `http://127.0.0.1:${addr.port}/action`;
        resolve(listenUrl);
      });
    });
  }

  async function registerWithBackend() {
    const url = await start();
    const info = await backendJson('/api/library');
    if (!info?.token) return false;
    await backendJson('/api/agent/browser/register', info.token, { url, secret });
    return true;
  }

  function close() {
    if (server) {
      try { server.close(); } catch { /* ignore */ }
      server = null;
      listenUrl = '';
    }
  }

  return { start, registerWithBackend, close, dispatchAction, detectHumanGate };
}

module.exports = { createBrowserAgent, detectHumanGate };
