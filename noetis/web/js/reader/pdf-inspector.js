/* Phase C: right inspector with Info / Translate / Chat. */
(function (PR) {
  "use strict";
  const S = PR.state;
  const root = () => PR.$("#pdfInspector");
  const key = "noetis-pdf-inspector";
  const tkey = "noetis-translate-panel";
  const state = { open: false, tab: "translate", width: 380, auto: true };
  const saved = PR.ls.get(key, null);
  if (saved) Object.assign(state, saved);
  state.open = false;
  const clampWidth = (w) => {
    const maxW = Math.max(560, Math.min(840, Math.floor((window.innerWidth || 1280) * 0.65)));
    return Math.max(280, Math.min(maxW, Math.round(Number(w) || 380)));
  };
  state.width = clampWidth(state.width);
  const tstate = PR.ls.get(tkey, null);
  if (tstate) Object.assign(state, tstate);
  if (state.auto == null) state.auto = true;

  const chat = PR.$("#chatpanel");
  if (chat) root().querySelector('[data-pane="chat"]')?.append(chat);
  PR.$("#readerDock")?.remove();
  PR.$('#bar [data-act="settings"]')?.remove();
  if (PR.$("#bar .save-state")) PR.$("#bar .save-state").style.display = "none";
  if (PR.$("#jobState")) PR.$("#jobState").style.display = "none";

  const meta = () => (S.paper?.meta || {});
  const isWeb = () => meta().source_type === "web";
  const override = () => ((S.item || {}).meta_override ||= {});
  let autoAbstract = "";
  let infoKind = null;
  const value = (field) => {
    const m = meta();
    const o = override();
    if (o[field]) return o[field];
    const map = { title: m.title_zh || m.title_en || m.title || m.short_zh || (document.querySelector(".bar-title")?.textContent || ""), authors: Array.isArray(m.authors) ? m.authors.join(", ") : (m.authors || ""),
      year: m.year || (m.date || "").slice(0, 4), date: m.date || "", venue: m.venue || m.journal || m.conference || "",
      arxiv: m.arxiv || m.arxiv_id || "", doi: m.doi || (isWeb() ? "" : m.url) || "", url: isWeb() ? (m.live_url || m.url || "") : (m.url || ""),
      pages: m.page_count || (m.pages || []).length || "",
      file: m.source || (S.paper?.source_pdf || ""), abstract: m.abstract || (isWeb() ? m.abstract_en : "") || autoAbstract || "" };
    return map[field] ?? "";
  };
  const fields = () => isWeb()
    ? [["title", "标题"], ["authors", "作者"], ["year", "年份"], ["venue", "站点 / 出处"], ["url", "网页链接"]]  // i18n-ok labels go through PR.t below
    : [["title", "标题"], ["authors", "作者"], ["year", "年份"], ["venue", "期刊 / 会议 / arXiv ID"], ["doi", "DOI / 链接"], ["pages", "页数"], ["file", "文件名 / 路径"]];  // i18n-ok labels go through PR.t below

  function webSyncHtml() {
    const m = meta();
    const synced = !!m.web_synced_at;
    const title = synced
      ? PR.t("已同步 {chunks} 段 · {chars} 字", { chunks: m.web_chunk_count || 0, chars: m.web_char_count || 0 })
      : PR.t("尚未同步网页正文");
    const url = m.web_synced_url || m.live_url || m.url || "";
    return '<div class="info-web-sync-row"><span class="info-web-sync-state">' + PR.esc(title) + '</span></div>' +
      (url ? '<div class="info-web-sync-url"><a href="' + PR.esc(url) + '" target="_blank" rel="noopener">' + PR.esc(url) + '</a></div>' : "") +
      (m.web_synced_at ? '<div class="hint">' + PR.esc(PR.t("同步时间：{t}", { t: PR.shortTime ? PR.shortTime(m.web_synced_at) : m.web_synced_at })) + '</div>' : "") +
      '<button class="btn sm line" type="button" data-info-web-sync>' + PR.esc(PR.t(synced ? "重新同步网页正文" : "同步网页正文")) + '</button>';  // i18n-ok
  }

  function renderWebSync() {
    const box = PR.$("#pdfInspector [data-web-sync]");
    if (box) box.innerHTML = webSyncHtml();
  }

  function infoHtml() {
    const text = fields().map(([key, label]) => '<label class="info-field"><span>' + PR.esc(PR.t(label)) + '</span><input class="input" data-info="' + key + '" value="' + PR.esc(value(key)) + '" autocomplete="off"></label>').join("");
    return '<div class="info-fields">' + text + '</div>' +
      (isWeb() ? '<div class="info-web-sync" data-web-sync>' + webSyncHtml() + '</div>' : '') +
      '<details class="info-abstract" open><summary>' + PR.t("摘要") + '</summary><textarea class="input" rows="7" data-info="abstract">' + PR.esc(value("abstract")) + '</textarea></details>' +
      '<div class="info-actions"><button class="btn sm line" data-info-copy="title">' + PR.t("复制标题") + '</button>' +
      '<button class="btn sm line" data-info-copy="bibtex">' + PR.t("复制 BibTeX") + '</button>' +
      '<button class="btn sm line" data-info-copy="text">' + PR.t("复制引用文本") + '</button></div>';
  }

  function bibtex() {
    const authors = value("authors").split(/\s*,\s*/).filter(Boolean).join(" and ");
    const id = (value("title").split(/\s+/).slice(0, 3).join("") || "paper").replace(/[^A-Za-z0-9]/g, "");
    return "@article{" + (value("arxiv") ? "arxiv" + value("arxiv").replace(/\D/g, "") : id) + ",\n" +
      "  title={" + value("title") + "},\n  author={" + authors + "},\n  year={" + value("year") + "},\n" +
      (value("venue") ? "  journal={" + value("venue") + "},\n" : "") +
      (value("arxiv") ? "  eprint={" + value("arxiv") + "},\n  archivePrefix={arXiv},\n" : "") +
      (value("doi") ? "  doi={" + value("doi") + "},\n" : "") + "}";
  }

  async function saveInfo(field, text) {
    override()[field] = text;
    if (meta().meta) meta()[field] = text;
    try {
      await PR.api("/api/p/" + PR.pid + "/item", { method: "POST", body: { meta_override: override() } });
    } catch (error) { PR.toast(PR.t("保存失败：{msg}", { msg: error.message })); }
  }

  function abstractFrom(text) {
    const flat = String(text || "").replace(/-\s+(?=[a-z])/g, "").replace(/\s+/g, " ").trim();
    const found = flat.match(/\babstract\b[\s:—–-]*(.*?)(?=\b(?:introduction|keywords|index terms)\b|\b1\.\s+[A-Z])/i);
    return found ? found[1].trim().slice(0, 4000) : "";
  }

  async function fillPdfInfo() {
    const host = PR.$("#pdfInspector [data-pane='info']");
    if (!host || host.dataset.filled === "1") return;
    if (isWeb()) { host.dataset.filled = "1"; return; }
    const doc = PR.originalView?.document?.();
    if (!doc) { setTimeout(fillPdfInfo, 700); return; }
    host.dataset.filled = "1";
    try {
      const info = (await doc.getMetadata()).info || {};
      const chunks = [];
      for (let n = 1; n <= Math.min(2, doc.numPages); n++) {
        const page = await doc.getPage(n);
        chunks.push((await page.getTextContent()).items.map(i => i.str || "").join(" "));
      }
      const text = chunks.join(" ");
      if (!autoAbstract) autoAbstract = abstractFrom(text);
      const fallbacks = {
        title: info.Title || "", authors: info.Author || "", abstract: autoAbstract,
        arxiv: (text.match(/arXiv:\s*(\d{4}\.\d{4,5})/i) || [])[1] || "", doi: (text.match(/\b(10\.\d{4,9}\/[^\s]+)/) || [])[1] || "",
      };
      for (const [field, fallback] of Object.entries(fallbacks)) {
        const input = host.querySelector('[data-info="' + field + '"]');
        if (input && !input.value.trim() && fallback) input.value = fallback.trim();
      }
    } catch (_) { /* Metadata is optional. */ }
  }

  const cache = new Map();
  const inflight = new Map();
  const inlineKey = "noetis-pdf-inline-translate";
  let requestSeq = 0;
  let paneCtrl = null;
  const translatePane = () => PR.$("#pdfInspector [data-pane='translate']");
  const source = () => translatePane()?.querySelector("[data-tp-source]");
  const result = () => translatePane()?.querySelector("[data-tp-result]");

  const getInlineEnabled = () => {
    const savedVal = PR.ls.get(inlineKey, null);
    return savedVal == null ? true : !!savedVal;
  };
  const setInlineEnabled = (on) => {
    const val = !!on;
    PR.ls.set(inlineKey, val);
    const cb = translatePane()?.querySelector("[data-tp-inline]");
    if (cb) cb.checked = val;
    PR.emit?.("pdf-inline-translate-changed", val);
    return val;
  };
  PR.pdfInlineTranslate = { get: getInlineEnabled, set: setInlineEnabled };

  function translateHtml() {
    return '<div class="tp-controls"><label><span>' + PR.t("引擎") + '</span><select class="input" data-tp-engine>' +
      [["llm", PR.t("跟随翻译模型")], ["baidu", PR.t("百度翻译")], ["alibaba", PR.t("阿里翻译")]].map(([v, l]) => '<option value="' + v + '">' + l + "</option>").join("") + '</select></label>' +
      '<label><span>' + PR.t("方向") + '</span><select class="input" data-tp-dir><option value="auto">' + PR.t("自动互译") + '</option><option value="zh">' + PR.t("任意 → 中文") + '</option><option value="en">' + PR.t("中 → 英") + '</option></select></label>' +
      '<label class="tp-auto"><input type="checkbox" data-tp-auto checked> ' + PR.t("划词自动翻译") + '</label>' +
      '<label class="tp-auto"><input type="checkbox" data-tp-inline checked> ' + PR.t("浮条直接翻译") + '</label>' +
      '<button class="btn sm line" data-tp-rules title="' + PR.t("术语/翻译规则") + '">' + PR.t("规则") + '</button>' +
      '<button class="btn sm line" data-tp-test>' + PR.t("测试连接") + '</button><button class="btn icon" data-tp-settings title="' + PR.t("翻译 API 设置") + '">⚙</button></div>' +
      '<div class="tp-source"><div class="tp-label"><span>' + PR.t("原文") + '</span><button class="linkish" data-tp-fold>' + PR.t("折叠") + '</button></div>' +
      '<textarea class="input" data-tp-source rows="5" placeholder="' + PR.t("在 PDF 中划词，或粘贴文本…") + '"></textarea>' +
      '<div class="tp-run"><span class="hint">Ctrl+Enter</span><button class="btn sm accent" data-tp-run>' + PR.t("翻译") + '</button></div></div>' +
      '<div class="tp-result" data-tp-result role="status" aria-live="polite"></div>' +
      '<div class="tp-actions"><button class="btn sm line" data-tp-retry>' + PR.t("重新翻译") + '</button><button class="btn sm line" data-tp-copy>' + PR.t("复制译文") + '</button>' +
      '<button class="btn sm line" data-tp-ai>' + PR.t("AI 详解") + '</button><button class="btn sm line" data-tp-chat>' + PR.t("转去问 AI") + '</button></div>' +
      '<details class="tp-history"><summary>' + PR.t("本次翻译历史") + '</summary><div data-tp-history></div></details>';
  }

  function clean(text) {
    return PR.cleanSelection(text);
  }
  function remember(text, translated, page) {
    const host = translatePane()?.querySelector("[data-tp-history]");
    state.history = (state.history || []).filter(h => h.text !== text);
    state.history.unshift({ text, translated, page });
    state.history = state.history.slice(0, 15);
    if (host) host.innerHTML = state.history.map((h, i) => '<button class="tp-history-item" data-tp-history-i="' + i + '">' + PR.esc(h.text.slice(0, 90)) + "</button>").join("");
    PR.ls.set(tkey, { auto: state.auto, history: state.history });
  }
  async function fetchTranslation(rawText, page, force, onDelta, signal) {
    const text = clean(rawText);
    if (!text) return "";
    const engine = translatePane()?.querySelector("[data-tp-engine]")?.value || "default";
    const dir = translatePane()?.querySelector("[data-tp-dir]")?.value || "auto";
    const fromLang = dir === "en" ? "zh" : "auto";
    const toLang = dir === "en" ? "en" : dir === "zh" ? "zh" : "auto";
    const key = engine + "\0" + dir + "\0" + text;
    if (!force && cache.has(key)) {
      const hit = cache.get(key);
      if (typeof onDelta === "function") onDelta(hit);
      return hit;
    }

    const subscribe = (entry) => new Promise((resolve, reject) => {
      if (signal?.aborted) return reject(Object.assign(new Error("Aborted"), { name: "AbortError" }));
      const sub = { onDelta: typeof onDelta === "function" ? onDelta : null, resolve, reject, done: false };
      entry.subs.add(sub);
      if (entry.partial && sub.onDelta) sub.onDelta(entry.partial);
      const onAbort = () => {
        if (sub.done) return;
        sub.done = true;
        entry.subs.delete(sub);
        if (!entry.subs.size && entry.ctrl) entry.ctrl.abort();
        reject(Object.assign(new Error("Aborted"), { name: "AbortError" }));
      };
      if (signal) signal.addEventListener("abort", onAbort, { once: true });
      entry.promise.then(
        (val) => {
          if (sub.done) return;
          sub.done = true;
          if (signal) signal.removeEventListener("abort", onAbort);
          resolve(val);
        },
        (err) => {
          if (sub.done) return;
          sub.done = true;
          if (signal) signal.removeEventListener("abort", onAbort);
          reject(err);
        },
      );
    });

    if (!force && inflight.has(key)) return subscribe(inflight.get(key));

    const ctrl = typeof AbortController === "function" ? new AbortController() : null;
    const entry = { subs: new Set(), partial: "", ctrl, promise: null };
    const notify = (partial) => {
      entry.partial = partial;
      for (const sub of entry.subs) {
        try { sub.onDelta?.(partial); } catch (_) { /* ignore UI callback errors */ }
      }
    };
    const payload = { anchor: null, text, page: page || null, from_lang: fromLang, to_lang: toLang };
    const fallbackOnce = () => PR.api("/api/p/" + PR.pid + "/translate-selection", {
      method: "POST",
      body: payload,
    }).then((data) => {
      const translated = data.translation || "";
      if (translated) notify(translated);
      return translated;
    });

    const runStream = async () => {
      if (typeof fetch !== "function" || typeof TextDecoder !== "function") {
        return fallbackOnce();
      }
      const res = await fetch("/api/p/" + PR.pid + "/translate-selection-stream", {
        method: "POST",
        signal: ctrl?.signal,
        headers: { "Content-Type": "application/json", "X-Token": PR.token || "" },
        body: JSON.stringify(payload),
      });
      if (res.status === 404) return fallbackOnce();
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.error || ("HTTP " + res.status));
      }
      if (!res.body || typeof res.body.getReader !== "function") {
        const data = await res.json().catch(() => ({}));
        const translated = data.translation || "";
        if (translated) notify(translated);
        return translated;
      }
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = "";
      let acc = "";
      let finalText = null;
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n")) >= 0) {
          const line = buf.slice(0, idx);
          buf = buf.slice(idx + 1);
          if (!line.trim()) continue;
          const ev = JSON.parse(line);
          if (ev.error) throw new Error(ev.error);
          if (typeof ev.text === "string") {
            acc = ev.text;
            notify(acc);
          } else if (ev.t) {
            acc += ev.t;
            notify(acc);
          }
          if (ev.done) {
            finalText = typeof ev.translation === "string" ? ev.translation : acc;
            if (finalText !== acc) {
              acc = finalText;
              notify(acc);
            }
          }
        }
      }
      return (finalText !== null ? finalText : acc).trim();
    };

    entry.promise = runStream().then((translated) => {
      cache.set(key, translated);
      remember(text, translated, page);
      return translated;
    }).finally(() => {
      if (inflight.get(key) === entry) inflight.delete(key);
    });
    inflight.set(key, entry);
    return subscribe(entry);
  }
  PR.fetchSelectionTranslation = fetchTranslation;

  async function translate(text, page, force) {
    text = clean(text);
    if (!text || !result()) return;
    const box = result();
    const engine = translatePane()?.querySelector("[data-tp-engine]")?.value || "default";
    const dir = translatePane()?.querySelector("[data-tp-dir]")?.value || "auto";
    const key = engine + "\0" + dir + "\0" + text;
    if (paneCtrl) { paneCtrl.abort(); paneCtrl = null; }
    const seq = ++requestSeq;
    if (!force && cache.has(key)) { box.textContent = cache.get(key); return; }
    const ctrl = typeof AbortController === "function" ? new AbortController() : null;
    paneCtrl = ctrl;
    box.textContent = PR.t("正在翻译…"); box.setAttribute("aria-busy", "true");
    try {
      const translated = await fetchTranslation(
        text,
        page,
        force,
        (partial) => { if (seq === requestSeq && partial) box.textContent = partial; },
        ctrl?.signal,
      );
      if (seq !== requestSeq) return;
      box.textContent = translated || PR.t("没有译文");
    } catch (error) {
      if (error?.name === "AbortError") return;
      if (seq === requestSeq) box.textContent = PR.t("翻译失败：{msg}", { msg: error.message });
    } finally {
      if (paneCtrl === ctrl) paneCtrl = null;
      if (seq === requestSeq) box.setAttribute("aria-busy", "false");
    }
  }

  function refreshInfo() {
    const host = PR.$("#pdfInspector [data-pane='info']");
    if (!host) return;
    const kind = isWeb() ? "web" : "pdf";
    if (infoKind !== kind) {
      host.innerHTML = infoHtml();
      host.dataset.filled = kind === "web" ? "1" : "";
      infoKind = kind;
    }
    for (const [field] of fields()) {
      const input = host.querySelector('[data-info="' + field + '"]');
      if (input && document.activeElement !== input) input.value = value(field);
    }
    const abstract = host.querySelector('[data-info="abstract"]');
    if (abstract && document.activeElement !== abstract) abstract.value = value("abstract");
    renderWebSync();
  }
  function render() {
    const box = root();
    box.classList.toggle("open", state.open);
    document.body.classList.toggle("pdf-inspector-open", state.open);
    box.style.width = state.width + "px";
    document.documentElement.style.setProperty("--inspector-w", state.width + "px");
    PR.$$("#pdfInspector [data-inspector-tab]").forEach(b => b.classList.toggle("on", b.dataset.inspectorTab === state.tab));
    PR.$$("#pdfInspector .inspector-pane").forEach(p => { p.hidden = p.dataset.pane !== state.tab; });
    if (chat) chat.hidden = state.tab !== "chat" || !state.open;
    if (state.tab === "info") { refreshInfo(); fillPdfInfo(); }
    if (state.tab === "notes") PR.pdfNotes?.renderPanel?.();
    if (state.tab === "chat") PR.renderChat?.();
    PR.pdfNotes?.refreshLayout?.();
    PR.ls.set(key, state);
  }
  function ensureTranslate() {
    if (!translatePane().dataset.ready) {
      translatePane().innerHTML = translateHtml(); translatePane().dataset.ready = "1";
      const auto = translatePane().querySelector("[data-tp-auto]"); auto.checked = !!state.auto;
      const inlineCb = translatePane().querySelector("[data-tp-inline]"); if (inlineCb) inlineCb.checked = getInlineEnabled();
      PR.api("/api/translate/providers").then(d => {
        const sel = translatePane().querySelector("[data-tp-engine]");
        if (!sel || !d.providers) return;
        sel.innerHTML = d.providers.map(p => '<option value="' + PR.esc(p.id) + '">' + PR.esc(p.name) + '</option>').join("");
        PR.api("/api/config").then(c => { sel.value = c.config?.selection_translation?.provider || "llm"; }).catch(() => {});
      }).catch(() => {});
    }
  }
  function open(tab, force) {
    if (tab) state.tab = tab;
    state.open = force == null ? true : !!force;
    if (state.tab === "translate") ensureTranslate();
    render();
  }

  PR.openInspector = (tab) => open(tab, true);
  PR.toggleInspector = () => open(null, !state.open);
  PR.inspectorOpen = () => state.open;
  PR.inspectorTab = () => state.tab;
  PR.openSide = (name) => { if (name === "chat") return open("chat", true); if (!name) return open(null, false); };
  PR.toggleDock = () => open(null, !state.open);
  PR.toggleChat = (force) => open("chat", force == null ? (state.tab !== "chat" || !state.open) : !!force);
  PR.chatOpen = () => state.open && state.tab === "chat";

  PR.clearTranslationCache = () => { cache.clear(); inflight.clear(); };
  PR.refreshInspectorTranslation = () => {
    const text = source()?.value?.trim();
    if (text && state.open && state.tab === "translate") translate(text, state.page, true);
  };
  PR.openInspectorTranslation = (text, page) => { state.page = page; open("translate", true); const s = source(); if (s) { s.value = clean(text); } translate(text, page); return true; };
  PR.inspectorTranslationAuto = (text, page) => {
    if (!state.open || state.tab !== "translate" || !state.auto) return false;
    state.page = page;
    const s = source(); if (s) s.value = clean(text); translate(text, page); return true;
  };
  const baseTranslateSelection = PR.translateSelection;
  PR.translateSelection = (selection) => {
    if (PR.openInspectorTranslation(selection.quote, selection.page)) return;
    return baseTranslateSelection?.(selection);
  };

  root().addEventListener("click", (event) => {
    const tab = event.target.closest("[data-inspector-tab]");
    if (tab) { state.tab = tab.dataset.inspectorTab; state.open = true; if (state.tab === "translate") ensureTranslate(); if (state.tab === "notes") PR.pdfNotes?.renderPanel?.(); if (state.tab === "chat") PR.renderChat?.(); render(); return; }
    if (event.target.closest("[data-inspector-close]")) return open(null, false);
    if (event.target.closest("[data-tp-test]")) {
      const engine = translatePane().querySelector("[data-tp-engine]").value;
      const dir = translatePane().querySelector("[data-tp-dir]").value;
      const from = dir === "en" ? "zh" : "auto", to = dir === "en" ? "en" : dir === "zh" ? "zh" : "auto";
      result().textContent = PR.t("正在测试…");
      PR.api("/api/translate/test", { method: "POST", body: { provider: engine, from_lang: from, to_lang: to } }).then(r => {
        result().textContent = r.ok ? r.text + "  (" + r.elapsed + "ms)" : PR.t("测试失败：{msg}", { msg: r.error });
      }).catch(e => { result().textContent = PR.t("测试失败：{msg}", { msg: e.message }); });
      return;
    }
    if (event.target.closest("[data-tp-settings]")) return PR.openTranslationSettings?.();
    if (event.target.closest("[data-inspector-settings]")) return PR.openTranslationSettings?.();
    if (event.target.closest("[data-tp-run]")) return translate(source()?.value, state.page, true);
    if (event.target.closest("[data-tp-retry]")) return translate(source()?.value, state.page, true);
    if (event.target.closest("[data-tp-copy]")) { navigator.clipboard.writeText(result()?.textContent || "").then(() => PR.toast(PR.t("已复制"))); return; }
    if (event.target.closest("[data-tp-ai]")) return PR.chatAsk?.({ anchor: "head", quote: source()?.value || "", page: state.page, source: state.page ? "P." + state.page : "", draft: "请解释这段的术语和长难句：" });  // i18n-ok prompt for the model
    if (event.target.closest("[data-tp-chat]")) return PR.chatAsk?.({ anchor: "head", quote: source()?.value || "", page: state.page, source: state.page ? "P." + state.page : "" });
    const hist = event.target.closest("[data-tp-history-i]");
    if (hist) { const h = state.history?.[Number(hist.dataset.tpHistoryI)]; if (h) { source().value = h.text; result().textContent = h.translated; } }
    const webSync = event.target.closest("[data-info-web-sync]");
    if (webSync) {
      if (typeof PR.syncWebContext === "function") {
        webSync.disabled = true;
        const previous = webSync.textContent;
        webSync.textContent = PR.t("正在同步…");
        Promise.resolve(PR.syncWebContext({ force: true })).catch(() => {}).finally(() => {
          renderWebSync();
          const next = PR.$("#pdfInspector [data-info-web-sync]");
          if (next) { next.disabled = false; next.textContent = previous; renderWebSync(); }
        });
      }
      return;
    }
    const copy = event.target.closest("[data-info-copy]");
    if (copy) { const text = copy.dataset.infoCopy === "bibtex" ? bibtex() : copy.dataset.infoCopy === "title" ? value("title") : value("title") + " " + value("authors") + " " + value("year"); navigator.clipboard.writeText(text).then(() => PR.toast(PR.t("已复制"))); }
  });
  root().addEventListener("change", (event) => {
    if (event.target.matches("[data-tp-auto]")) { state.auto = event.target.checked; PR.ls.set(tkey, { auto: state.auto, history: state.history }); }
    if (event.target.matches("[data-tp-inline]")) { setInlineEnabled(event.target.checked); }
    if (event.target.matches("[data-tp-engine]")) { PR.clearTranslationCache(); PR.api("/api/config", { method: "POST", body: { selection_translation: { provider: event.target.value } } }).catch(() => {}); }
    if (event.target.matches("[data-info]")) saveInfo(event.target.dataset.info, event.target.value);
  });
  root().addEventListener("blur", (event) => { if (event.target.matches("[data-info]")) saveInfo(event.target.dataset.info, event.target.value); }, true);
  root().addEventListener("keydown", (event) => {
    if (event.target.matches("[data-tp-source]") && (event.ctrlKey || event.metaKey) && event.key === "Enter") { event.preventDefault(); translate(event.target.value, state.page); }
  });
  function applyWidth() {
    const box = root();
    if (!box) return;
    state.width = clampWidth(state.width);
    box.style.width = state.width + "px";
    document.documentElement.style.setProperty("--inspector-w", state.width + "px");
    PR.pdfNotes?.refreshLayout?.();
  }
  const grip = root().querySelector(".inspector-grip");
  if (grip) {
    grip.title = PR.t("拖动调整面板宽度（双击恢复）");
    grip.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      if (grip.setPointerCapture) {
        try { grip.setPointerCapture(e.pointerId); } catch {}
      }
      const start = e.clientX, width = state.width;
      document.body.classList.add("inspector-resizing");
      PR.syncWebBounds?.();
      const move = (ev) => {
        state.width = clampWidth(width + start - ev.clientX);
        applyWidth();
      };
      const finish = () => {
        window.removeEventListener("pointermove", move);
        window.removeEventListener("pointerup", finish);
        window.removeEventListener("pointercancel", finish);
        window.removeEventListener("blur", finish);
        document.body.classList.remove("inspector-resizing");
        PR.ls.set(key, state);
        PR.syncWebBounds?.();
      };
      window.addEventListener("pointermove", move);
      window.addEventListener("pointerup", finish);
      window.addEventListener("pointercancel", finish);
      window.addEventListener("blur", finish);
    });
    grip.addEventListener("dblclick", () => {
      state.width = 380;
      applyWidth();
      PR.ls.set(key, state);
      PR.syncWebBounds?.();
    });
    window.addEventListener("resize", () => {
      applyWidth();
      PR.syncWebBounds?.();
    });
  }
  PR.$("#pdfInspector [data-pane='info']").innerHTML = infoHtml();
  infoKind = isWeb() ? "web" : "pdf";
  PR.refreshInspectorInfo = () => { const host = PR.$("#pdfInspector [data-pane='info']"); if (host) refreshInfo(); };
  PR.on?.("rendered", () => PR.refreshInspectorInfo());
  PR.on?.("remote", (changed) => { if (changed?.includes?.("paper")) PR.refreshInspectorInfo(); });
  render();
  if (saved?.open) open(saved.tab, true);
})(window.PR);
