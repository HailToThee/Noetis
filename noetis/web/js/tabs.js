/* Existing library and reader pages stay mounted per tab. */
(() => {
  "use strict";
  const desktop = window.noetisDesktop;
  const frameless = desktop?.isElectron === true && desktop.platform !== "darwin";
  if (frameless) document.body.classList.add("is-electron-frameless");
  const tabs = new Map();
  const strip = document.querySelector("#tabs");
  let active = "library";
  const saved = new URLSearchParams(location.hash.slice(1));
  const initial = new URLSearchParams(location.search).get("open");
  let restoring = true;
  function rememberTabs() {
    if (restoring) return;
    const state = new URLSearchParams();
    for (const id of tabs.keys()) if (id !== "library") state.append("paper", id);
    if (active !== "library") state.set("active", active);
    const url = new URL(location.href);
    url.searchParams.delete("open");
    url.hash = state.toString();
    if (url.href !== location.href) history.replaceState(null, "", url);
  }
  const t = text => window.PR?.t(text) || text;
  const SUN_PATH = "M10 13.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM10 2v1.6M10 16.4V18M2 10h1.6M16.4 10H18M4.3 4.3l1.2 1.2M14.5 14.5l1.2 1.2M15.7 4.3l-1.2 1.2M5.5 14.5l-1.2 1.2";
  const WARM_PATH = "M4 4.5A2.5 2.5 0 0 1 6.5 3H10v13.5H6.5A2.5 2.5 0 0 0 4 18V4.5zM16 4.5A2.5 2.5 0 0 0 13.5 3H10v13.5h3.5A2.5 2.5 0 0 1 16 18V4.5z";
  const MOON_PATH = "M16.5 12.3A7 7 0 0 1 7.7 3.5a7 7 0 1 0 8.8 8.8z";
  const shellBrowserBtn = document.querySelector("#shellBrowserBtn");
  const shellThemeBtn = document.querySelector("#shellThemeBtn");
  const shellLangBtn = document.querySelector("#shellLangBtn");
  const shellHelpBtn = document.querySelector("#shellHelpBtn");
  const shellSettingsBtn = document.querySelector("#shellSettingsBtn");
  const shellBrand = document.querySelector("#shellBrand");
  function paintShellTheme() {
    if (!shellThemeBtn) return;
    const mode = document.documentElement.dataset.theme || "light";
    const path = mode === "dark" ? SUN_PATH : mode === "warm" ? MOON_PATH : WARM_PATH;
    shellThemeBtn.innerHTML = '<svg class="i sm" viewBox="0 0 20 20" aria-hidden="true"><path d="' + path + '"/></svg>';
    const label = mode === "dark" ? t("换成浅色") : mode === "warm" ? t("换成深色") : t("换成米黄色");
    shellThemeBtn.title = label;
    shellThemeBtn.setAttribute("aria-label", label);
  }
  function paintShellLang() {
    if (!shellLangBtn) return;
    const lang = tabs.get("library")?.frame.contentWindow?.PR?.lang || window.PR?.lang || "zh-CN";
    const isEn = String(lang).toLowerCase().startsWith("en");
    shellLangBtn.textContent = isEn ? "中" : "EN";  // i18n-ok language glyph
    const label = isEn ? t("切换到中文界面") : t("切换到英文界面");
    shellLangBtn.title = label;
    shellLangBtn.setAttribute("aria-label", label);
  }
  function syncFont(prefs) {
    if (!prefs) return;
    window.PR?.applyReadingFont?.(prefs, document.documentElement);
    for (const tab of tabs.values()) {
      const win = tab.frame.contentWindow, doc = tab.frame.contentDocument;
      if (doc?.documentElement) (win?.PR?.applyReadingFont || window.PR?.applyReadingFont)?.(prefs, doc.documentElement);
      if (win?.PR?.prefs) {
        if ("font" in prefs) win.PR.prefs.font = prefs.font;
        if ("customFont" in prefs) win.PR.prefs.customFont = prefs.customFont;
      }
    }
  }
  try { syncFont(JSON.parse(localStorage.getItem("noetis-prefs") || "{}")); } catch (_) {}
  function syncTheme(tab) {
    const theme = tab.frame.contentDocument?.documentElement.dataset.theme;
    if (active === tab.id && theme) {
      document.documentElement.dataset.theme = theme;
      paintShellTheme();
    }
  }
  function notify(text) {
    const el = document.querySelector("#message");
    el.textContent = text; el.hidden = false;
    clearTimeout(notify.timer); notify.timer = setTimeout(() => { el.hidden = true; }, 5000);
  }
  function select(id) {
    if (!tabs.has(id)) return;
    const previous = tabs.get(active);
    if (previous && active !== id) previous.frame.contentWindow.PR?.captureProgress?.();
    active = id;
    for (const [key, tab] of tabs) {
      const selected = key === id;
      tab.node.classList.toggle("active", selected);
      tab.button.setAttribute("aria-selected", String(selected));
      tab.button.tabIndex = selected ? 0 : -1;
      tab.frame.classList.toggle("inactive", !selected);
      const hidden = !selected || tab.frame.classList.contains("live-covered");
      tab.frame.setAttribute("aria-hidden", String(hidden));
      tab.frame.inert = hidden;
    }
    const tab = tabs.get(id);
    window.noetisLiveTabs?.select(id);
    if (tab.needsSnapshot && !tab.frame.classList.contains("live-covered")) {
      tab.needsSnapshot = false;
      const reader = tab.frame.contentWindow.PR;
      (reader?.resumeDeferredReader || reader?.resumeWebSnapshot)?.();
    }
    syncTheme(tab);
    document.title = tab.button.textContent + " · Noetis";
    tab.node.scrollIntoView({ block: "nearest", inline: "nearest" });
    tab.frame.contentWindow.focus();
    rememberTabs();
  }
  async function save(tab) {
    const pr = tab.frame.contentWindow.PR;
    pr?.finishPanelNote?.();
    pr?.autosaveNote?.flush();
    await pr?.flushPrefs?.();
    return await pr?.flushProgress?.() !== false;
  }
  async function close(id) {
    const tab = tabs.get(id);
    if (!tab || id === "library" || tab.closing) return;
    tab.closing = true;
    try {
      if (!await save(tab)) throw new Error("save failed");
      const ids = [...tabs.keys()], index = ids.indexOf(id);
      if (active === id) select(ids[index - 1] || "library");
      await window.noetisLiveTabs?.drop(id);
      tab.observer?.disconnect(); tab.themeObserver?.disconnect();
      tab.frame.remove(); tab.node.remove(); tabs.delete(id);
      rememberTabs();
    } catch (_) { notify(t("尚未保存成功，请保持标签打开，稍后重试")); }
    finally { tab.closing = false; }
  }
  function keyboard(e) {
    if (!(e.ctrlKey || e.metaKey)) return;
    if (e.key === "Tab") {
      e.preventDefault(); e.stopImmediatePropagation();
      const ids = [...tabs.keys()], step = e.shiftKey ? -1 : 1;
      select(ids[(ids.indexOf(active) + step + ids.length) % ids.length]);
    } else if (e.key.toLowerCase() === "w") {
      e.preventDefault(); e.stopImmediatePropagation(); void close(active);
    }
  }
  async function open(raw, options = {}) {
    const url = new URL(raw, location.origin);
    if (url.origin !== location.origin) return;
    if (url.pathname === "/open") {
      try {
        const response = await fetch(url.href);
        if (!response.ok) throw new Error(t("没有这篇论文"));
        const target = new URL(response.url);
        const block = url.searchParams.get("block");
        if (block) target.hash = block;
        return open(target.href, options);
      } catch (error) { notify(error.message); return; }
    }
    const match = url.pathname.match(/^\/read\/([a-zA-Z0-9_-]+)$/);
    if (url.origin !== location.origin || !match) return;
    const id = match[1];
    const existing = tabs.has(id);
    if (!existing) create(id, url.href, t("正在打开…"));
    select(id);
    if (options.interactive) {
      const frame = tabs.get(id).frame;
      frame.dataset.requestInline = "true";
      frame.contentDocument?.querySelector('[data-web-layout="native"]')?.click();
    }
    if (!existing) return;
    const frame = tabs.get(id).frame, win = frame.contentWindow;
    if (url.searchParams.has("cite_from") || url.searchParams.has("cite_return")) {
      if (!win.PR?.state?.paper) { frame.src = url.href; return; }
      win.history.replaceState(win.history.state, "", url.href);
      win.PR.citationNav.setup();
      if (url.searchParams.has("cite_return")) win.PR.citationNav.restore();
      else if (url.hash) win.PR.jumpTo(decodeURIComponent(url.hash.slice(1)), { noBack: true, instant: true });
    } else if (url.hash) {
      win.location.hash = url.hash;
      if (win.PR?.jumpTo) requestAnimationFrame(() => win.PR.jumpTo(url.hash.slice(1), { instant: true }));
    }
  }
  function bind(tab) {
    const win = tab.frame.contentWindow, doc = win.document;
    doc.body?.classList.add("in-tabs-shell");
    win.PR?.setPollingPaused?.(tab.frame.classList.contains("live-covered"));
    if (win.PR?.lib) win.PR.lib.openReader = id => open("/read/" + encodeURIComponent(id));
    if (win.PR?.citationNav) win.PR.openPaperTab = open;
    doc.addEventListener("click", e => {
      const link = e.target.closest("a[href]");
      if (!link || link.matches("[data-cite-paper], [data-cite-passage]")) return;
      const url = new URL(link.href);
      if (url.origin !== location.origin) return;
      if (url.hash && url.pathname === win.location.pathname && url.search === win.location.search) return;
      if (url.pathname.startsWith("/read/")) {
        e.preventDefault(); e.stopImmediatePropagation(); open(url.href);
      } else if (url.pathname === "/" || url.pathname === "/index.html") {
        e.preventDefault(); e.stopImmediatePropagation(); select("library");
      }
    }, true);
    doc.addEventListener("keydown", keyboard, true);
    const updateTitle = () => {
      const title = tab.id === "library" ? t("文献库") : (doc.title.replace(/\s*[·|–-]\s*Noetis.*$/i, "") || t("论文"));
      tab.button.textContent = title; tab.button.title = title;
      tab.frame.title = title;
      if (active === tab.id) document.title = title + " · Noetis";
    };
    tab.observer?.disconnect();
    tab.observer = new MutationObserver(updateTitle);
    tab.observer.observe(doc.querySelector("title") || doc.head, { childList: true, subtree: true, characterData: true });
    tab.themeObserver?.disconnect();
    tab.themeObserver = new MutationObserver(() => syncTheme(tab));
    tab.themeObserver.observe(doc.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    syncTheme(tab);
    paintShellLang();
    updateTitle();
  }
  function create(id, url, title) {
    const node = document.createElement("div"); node.className = "paper-tab";
    const button = document.createElement("button"); button.className = "tab-title";
    button.setAttribute("role", "tab"); button.id = "tab-" + id;
    button.textContent = title; button.onclick = () => select(id); node.append(button);
    const frame = document.createElement("iframe"); frame.className = "paper-pane inactive";
    frame.id = "pane-" + id; frame.title = title;
    button.setAttribute("aria-controls", frame.id);
    const tab = { id, node, button, frame }; tabs.set(id, tab);
    if (id !== "library") {
      const x = document.createElement("button"); x.className = "tab-close";
      x.textContent = "×"; x.setAttribute("aria-label", t("关闭论文"));
      x.onclick = () => void close(id); node.append(x);
      node.addEventListener("auxclick", e => { if (e.button === 1) { e.preventDefault(); void close(id); } });
    }
    button.addEventListener("keydown", e => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
      e.preventDefault();
      const ids = [...tabs.keys()], pos = ids.indexOf(id);
      const next = e.key === "Home" ? 0 : e.key === "End" ? ids.length - 1 : (pos + (e.key === "ArrowLeft" ? -1 : 1) + ids.length) % ids.length;
      select(ids[next]); tabs.get(ids[next]).button.focus();
    });
    frame.addEventListener("load", () => bind(tab));
    frame.src = url; strip.append(node); document.querySelector("#panes").append(frame);
  }
  document.addEventListener("keydown", keyboard, true);
  document.querySelector("#newTab").onclick = () => select("library");
  if (shellBrand) shellBrand.onclick = () => select("library");
  if (shellBrowserBtn) {
    shellBrowserBtn.title = t("内置浏览器");
    shellBrowserBtn.setAttribute("aria-label", shellBrowserBtn.title);
    shellBrowserBtn.onclick = async () => {
      const pr = tabs.get("library")?.frame.contentWindow?.PR || tabs.get(active)?.frame.contentWindow?.PR;
      if (!pr?.api) return;
      shellBrowserBtn.disabled = true;
      try {
        const data = await pr.api("/api/browser", { method: "POST", body: {} });
        if (data?.url) await open(data.url);
      } catch (e) {
        notify(t("无法打开内置浏览器") + (e?.message ? "：" + e.message : ""));  // i18n-ok punctuation
      } finally {
        shellBrowserBtn.disabled = false;
      }
    };
  }
  if (shellThemeBtn) {
    paintShellTheme();
    shellThemeBtn.onclick = () => {
      const cur = document.documentElement.dataset.theme || "light";
      const next = cur === "light" ? "warm" : cur === "warm" ? "dark" : "light";
      document.documentElement.dataset.theme = next;
      paintShellTheme();
      try {
        const prefs = JSON.parse(localStorage.getItem("noetis-prefs") || "{}");
        prefs.theme = next;
        localStorage.setItem("noetis-prefs", JSON.stringify(prefs));
      } catch (_) {}
      let savedVia = false;
      for (const tab of tabs.values()) {
        const win = tab.frame.contentWindow, doc = tab.frame.contentDocument;
        if (doc?.documentElement) doc.documentElement.dataset.theme = next;
        if (win?.PR?.prefs) win.PR.prefs.theme = next;
        if (!savedVia && win?.PR?.savePrefs) {
          win.PR.savePrefs("reader", { theme: next });
          savedVia = true;
        }
      }
    };
  }
  if (shellLangBtn) {
    paintShellLang();
    shellLangBtn.onclick = async () => {
      const pr = tabs.get("library")?.frame.contentWindow?.PR || tabs.get(active)?.frame.contentWindow?.PR;
      if (!pr?.api) return;
      const isEn = String(pr.lang || window.PR?.lang || "").toLowerCase().startsWith("en");
      shellLangBtn.disabled = true;
      try {
        await pr.api("/api/prefs", { method: "POST", body: { ui: { lang: isEn ? "zh" : "en" } } });
        rememberTabs();
        location.reload();
      } catch (e) {
        shellLangBtn.disabled = false;
        notify(t("保存失败") + (e?.message ? "：" + e.message : ""));  // i18n-ok punctuation
      }
    };
  }
  if (shellHelpBtn) {
    shellHelpBtn.title = t("帮助与关于");
    shellHelpBtn.setAttribute("aria-label", shellHelpBtn.title);
    shellHelpBtn.onclick = () => {
      select("library");
      tabs.get("library")?.frame.contentWindow?.PR?.openHelp?.();
    };
  }
  if (shellSettingsBtn) {
    shellSettingsBtn.title = t("设置");
    shellSettingsBtn.setAttribute("aria-label", shellSettingsBtn.title);
    shellSettingsBtn.onclick = () => {
      const current = tabs.get(active)?.frame.contentWindow?.PR;
      if (current?.openSettings) return void current.openSettings();
      select("library");
      tabs.get("library")?.frame.contentWindow?.PR?.openSettings?.();
    };
  }
  if (frameless) {
    const maximize = document.querySelector("#windowMaximize");
    const minimize = document.querySelector("#windowMinimize");
    const close = document.querySelector("#windowClose");
    minimize.title = t("最小化");
    minimize.setAttribute("aria-label", minimize.title);
    close.title = t("关闭");
    close.setAttribute("aria-label", close.title);
    function setMaximized(state) {
      const maximized = !!(state && typeof state === "object" ? state.maximized : state);
      maximize.classList.toggle("maximized", maximized);
      const label = maximized ? t("还原") : t("最大化");
      maximize.title = label;
      maximize.setAttribute("aria-label", label);
    }
    minimize.onclick = () => void desktop.minimize().catch(() => {});
    maximize.onclick = () => void desktop.toggleMaximize().catch(() => {});
    close.onclick = () => void desktop.close().catch(() => {});
    desktop.isMaximized?.().then(setMaximized).catch(() => {});
    desktop.onMaximized?.(setMaximized);
    document.querySelector(".window-bar").addEventListener("dblclick", event => {
      if (event.target.closest("button, .shell-tools, .window-controls")) return;
      void desktop.toggleMaximize().catch(() => {});
    });
  }
  function setSnapshotCovered(id, covered) {
    const tab = tabs.get(id);
    if (!tab) return;
    tab.frame.classList.toggle("live-covered", covered);
    tab.frame.inert = id !== active || covered;
    tab.frame.setAttribute("aria-hidden", String(tab.frame.inert));
    const pr = tab.frame.contentWindow.PR;
    pr?.setPollingPaused?.(covered);
    tab.needsSnapshot = !covered && id !== active;
    if (!covered && id === active) (pr?.resumeDeferredReader || pr?.resumeWebSnapshot)?.();
  }
  async function translateInteractive(id) {
    const pr = tabs.get(id)?.frame.contentWindow.PR;
    if (!pr?.canAsk?.()) { notify(t("没有可用的翻译模型")); return; }
    try {
      const failed = pr.state.job?.state === "partial";
      if (await pr.startTranslation(id, failed ? { failed: true } : {})) await pr.poll();
    } catch (error) { notify(error.message); }
  }
  async function translateVisible(id, texts) {
    const pr = tabs.get(id)?.frame.contentWindow.PR;
    if (!pr?.canAsk?.()) throw new Error(t("没有可用的翻译模型"));
    return pr.api("/api/p/" + id + "/translate-visible", { method: "POST", body: { texts } });
  }
  function clearTranslationCache() {
    for (const tab of tabs.values()) {
      try { tab.frame.contentWindow?.PR?.clearTranslationCache?.(); } catch (_) {}
    }
  }
  window.noetisTabs = { open, select, close, syncFont, clearTranslationCache, translateInteractive, translateVisible, setSnapshotCovered,
    saveAll: () => Promise.all([...tabs.values()].map(save)), keyboard };
  window.noetisDesktop?.onBeforeQuit(() => window.noetisTabs.saveAll());
  create("library", "/", t("文献库")); select("library");
  for (const id of new Set(saved.getAll("paper"))) {
    if (/^[a-zA-Z0-9_-]+$/.test(id) && id !== "library") create(id, "/read/" + id, t("正在打开…"));
  }
  if (tabs.has(saved.get("active"))) select(saved.get("active"));
  restoring = false;
  if (initial) void open(initial);
})();
