/* Dynamic translation-provider settings & translation glossary rules dialog. */
(function (PR) {
  "use strict";
  let schema = [], cfg = null, rendered = "", activeTab = "api";
  let rulesState = { enabled: true, rules: [] }, bulkMode = false, bulkDraft = "";
  const drafts = {};

  const dialog = () => PR.$("#translationApiDlg");
  const current = () => cfg?.selection_translation || {};
  const values = (provider) => current()[provider] || {};

  function fieldHtml(provider, field) {
    const draft = drafts[provider] || {};
    const cleared = !!draft["clear_" + field.key];
    const value = cleared ? "" : (draft[field.key] ?? (values(provider)[field.key] || ""));
    if (field.checkbox) {
      const checked = ["1", "true", "yes", "on"].includes(String(value).trim().toLowerCase());
      return '<label class="info-field"><span>' + PR.esc(field.label) + '</span><span class="tp-auto"><input type="checkbox" data-tp-key="' +
        PR.esc(field.key) + '"' + (checked ? " checked" : "") + '> <span class="hint">' + PR.esc(field.placeholder || "") + '</span></span></label>';
    }
    const placeholder = cleared ? PR.t("已清空，保存后生效") : (field.placeholder || "");
    const input = '<input class="input" data-tp-key="' + PR.esc(field.key) + '" type="' + (field.secret ? "password" : "text") +
      '" value="' + PR.esc(value) + '" placeholder="' + PR.esc(placeholder) + '" autocomplete="off">';
    const clear = field.secret ? '<button class="btn sm line' + (cleared ? " on" : "") + '" data-tp-clear="' + PR.esc(field.key) + '">' + PR.t("清空") + '</button>' : "";
    return '<label class="info-field"><span>' + PR.esc(field.label) + '</span><span class="tp-secret-row">' + input + clear + '</span></label>';
  }

  function bodyHtml(provider) {
    const row = schema.find(p => p.id === provider);
    return (row?.fields || []).map(f => fieldHtml(provider, f)).join("") || '<p class="hint">' + PR.t("此引擎使用当前翻译模型，无需额外配置。") + '</p>';
  }

  function remember() {
    if (!rendered || activeTab !== "api") return;
    const draft = (drafts[rendered] ||= {});
    for (const input of dialog().querySelectorAll("[data-tp-key]")) {
      draft[input.dataset.tpKey] = input.type === "checkbox" ? (input.checked ? "1" : "0") : input.value.trim();
    }
  }

  function rulesToText(list) {
    return (list || []).map((r) => (r.target && r.target !== r.source ? r.source + " = " + r.target : r.source)).join("\n");
  }

  function parseBulkText(text) {
    const out = [];
    const seen = new Map();
    for (const raw of String(text || "").split(/\r?\n/)) {
      const line = raw.trim();
      if (!line || line.startsWith("#")) continue;
      const parts = line.split(/\s*(?:=>|->|=|\t)\s*/);
      const source = (parts[0] || "").trim();
      if (!source) continue;
      const target = (parts.slice(1).join(" = ").trim()) || source;
      const key = source.toLowerCase();
      const item = { source: source.slice(0, 200), target: target.slice(0, 200), case_sensitive: false, enabled: true };
      if (seen.has(key)) out[seen.get(key)] = item;
      else { seen.set(key, out.length); out.push(item); }
    }
    return out;
  }

  function syncBulkIfOpen() {
    const ta = dialog()?.querySelector("[data-tr-bulk]");
    if (ta) {
      bulkDraft = ta.value;
      rulesState.rules = parseBulkText(bulkDraft);
    }
  }

  function tabsHtml() {
    const count = (rulesState.rules || []).length;
    return '<div class="tp-dlg-tabs" role="tablist">' +
      '<button type="button" class="' + (activeTab === "api" ? "on" : "") + '" data-tp-dlg-tab="api">' + PR.t("API 设置") + '</button>' +
      '<button type="button" class="' + (activeTab === "rules" ? "on" : "") + '" data-tp-dlg-tab="rules">' + PR.t("翻译规则") + (count ? " (" + count + ")" : "") + '</button></div>';
  }

  function apiPaneHtml(selected) {
    return '<label class="info-field"><span>' + PR.t("划词翻译引擎") + '</span><select class="input" data-tp-provider>' +
      schema.map(p => '<option value="' + PR.esc(p.id) + '"' + (p.id === selected ? " selected" : "") + '>' + PR.esc(p.name) + '</option>').join("") + '</select></label>' +
      '<div class="tp-settings-fields">' + bodyHtml(selected) + '</div>' +
      '<p class="hint">' + PR.t("已保存密钥显示为打码值；只改其他字段时不会覆盖真实密钥。") + '</p>' +
      '<div class="tp-test-result" data-tp-test-result role="status"></div>' +
      '<div class="actions"><button class="btn line" data-tp-test-saved>' + PR.t("测试连接") + '</button><span class="grow"></span><button class="btn" data-tp-cancel>' + PR.t("取消") + '</button><button class="btn primary" data-tp-save>' + PR.t("保存") + '</button></div>';
  }

  function rulesPaneHtml() {
    const list = rulesState.rules || [];
    const header = '<div class="tp-rules-bar">' +
      '<label class="tp-auto"><input type="checkbox" data-tr-enabled' + (rulesState.enabled ? " checked" : "") + '> ' + PR.t("启用翻译规则") + '</label>' +
      '<button type="button" class="btn sm line" data-tr-mode>' + (bulkMode ? PR.t("切回列表") : PR.t("批量编辑")) + '</button></div>';
    let body = "";
    if (bulkMode) {
      body = '<textarea class="input tp-rules-bulk" data-tr-bulk rows="9" placeholder="' +
        PR.esc(PR.t("每行一条规则，例如：\nTransformer\nDAgger\nflow matching = 流匹配\n（只写原文表示保持原词不翻译）")) + '">' +
        PR.esc(bulkDraft) + '</textarea>' +
        '<p class="hint">' + PR.t("支持「原文」（保留原词不翻）或「原文 = 译文」，# 开头为注释。") + '</p>';
    } else {
      const addRow = '<div class="tp-rules-add">' +
        '<input class="input" data-tr-src placeholder="' + PR.esc(PR.t("原文，如 Transformer")) + '" autocomplete="off">' +
        '<span class="tp-rules-arrow">→</span>' +
        '<input class="input" data-tr-dst placeholder="' + PR.esc(PR.t("译文（留空=保留原词）")) + '" autocomplete="off">' +
        '<button type="button" class="btn sm accent" data-tr-add>' + PR.t("添加") + '</button></div>';
      const rows = list.length
        ? list.map((r, i) => '<div class="tp-rule-row' + (r.enabled === false ? " off" : "") + '" data-tr-i="' + i + '">' +
            '<input type="checkbox" data-tr-toggle="' + i + '"' + (r.enabled === false ? "" : " checked") + ' title="' + PR.t("启用/停用") + '">' +
            '<span class="tp-rule-term"><b>' + PR.esc(r.source) + '</b><i>→</i><em>' + PR.esc(r.target) + '</em>' +
            (r.target === r.source ? '<small class="tp-rule-keep">' + PR.t("保留原词") + '</small>' : "") + '</span>' +
            '<button type="button" class="btn sm line tp-rule-case' + (r.case_sensitive ? " on" : "") + '" data-tr-case="' + i + '" title="' + PR.t("区分大小写") + '">Aa</button>' +
            '<button type="button" class="btn sm line" data-tr-del="' + i + '" title="' + PR.t("删除") + '">×</button></div>').join("")
        : '<p class="hint tp-rules-empty">' + PR.t("还没有规则。例如添加 Transformer（译文留空），所有翻译引擎都会保留 Transformer 不再误译。") + '</p>';
      body = addRow + '<div class="tp-rules-list">' + rows + '</div>' +
        '<p class="hint">' + PR.t("对百度、阿里、DeepL、Google、自定义 API 和 LLM 均生效；词条按长到短匹配。") + '</p>';
    }
    return header + body +
      '<div class="actions"><span class="grow"></span><button class="btn" data-tp-cancel>' + PR.t("取消") + '</button><button class="btn primary" data-tr-save>' + PR.t("保存规则") + '</button></div>';
  }

  function render(provider) {
    remember();
    const selected = provider || dialog().querySelector("[data-tp-provider]")?.value || rendered || current().provider || "llm";
    dialog().querySelector(".dialog").innerHTML =
      '<h2>' + PR.t("翻译设置") + '</h2>' + tabsHtml() +
      (activeTab === "rules" ? rulesPaneHtml() : apiPaneHtml(selected));
    dialog().classList.add("open");
    if (activeTab === "api") {
      rendered = selected;
      const select = dialog().querySelector("[data-tp-provider]");
      if (select) select.onchange = () => render(select.value);
    }
  }

  function collect() {
    const provider = dialog().querySelector("[data-tp-provider]").value;
    const options = {};
    for (const input of dialog().querySelectorAll("[data-tp-key]")) {
      options[input.dataset.tpKey] = input.type === "checkbox" ? (input.checked ? "1" : "0") : input.value.trim();
    }
    const draft = (drafts[provider] ||= {});
    Object.assign(draft, options);
    for (const [k, v] of Object.entries(draft)) if (k.startsWith("clear_") && v) options[k] = true;
    return { provider, options };
  }

  function addRuleFromInputs() {
    const srcInput = dialog()?.querySelector("[data-tr-src]");
    const dstInput = dialog()?.querySelector("[data-tr-dst]");
    const source = (srcInput?.value || "").trim();
    if (!source) { srcInput?.focus(); return; }
    const target = (dstInput?.value || "").trim() || source;
    const list = rulesState.rules || (rulesState.rules = []);
    const idx = list.findIndex((r) => !r.case_sensitive && r.source.toLowerCase() === source.toLowerCase());
    const item = { source: source.slice(0, 200), target: target.slice(0, 200), case_sensitive: false, enabled: true };
    if (idx >= 0) list[idx] = item;
    else list.unshift(item);
    bulkDraft = rulesToText(list);
    render();
    dialog()?.querySelector("[data-tr-src]")?.focus();
  }

  async function open(provider, tab) {
    const [p, c, r] = await Promise.all([
      PR.api("/api/translate/providers"),
      PR.api("/api/config"),
      PR.api("/api/translate/rules").catch(() => ({ enabled: true, rules: [] })),
    ]);
    schema = p.providers || [];
    cfg = c.config || {};
    rulesState = { enabled: r.enabled !== false, rules: Array.isArray(r.rules) ? r.rules.map((x) => ({ ...x })) : [] };
    bulkMode = false;
    bulkDraft = rulesToText(rulesState.rules);
    activeTab = tab === "rules" ? "rules" : "api";
    for (const k of Object.keys(drafts)) delete drafts[k];
    rendered = "";
    render(provider || current().provider);
  }

  document.addEventListener("click", async (event) => {
    if (event.target.closest("[data-inspector-settings], [data-tp-settings]")) {
      event.preventDefault();
      try { await open(null, "api"); } catch (e) { PR.toast(e.message); }
      return;
    }
    if (event.target.closest("[data-tp-rules]")) {
      event.preventDefault();
      try { await open(null, "rules"); } catch (e) { PR.toast(e.message); }
    }
  });
  document.addEventListener("input", (event) => {
    const input = event.target.closest("[data-tp-key]");
    if (!input) return;
    const provider = dialog().querySelector("[data-tp-provider]")?.value;
    if (!provider) return;
    const draft = (drafts[provider] ||= {});
    if (!draft["clear_" + input.dataset.tpKey]) return;
    delete draft["clear_" + input.dataset.tpKey];
    const button = [...dialog().querySelectorAll("[data-tp-clear]")].find((b) => b.dataset.tpClear === input.dataset.tpKey);
    button?.classList.remove("on");
  });
  document.addEventListener("change", (event) => {
    if (event.target.matches("[data-tr-enabled]")) {
      rulesState.enabled = event.target.checked;
      return;
    }
    const tog = event.target.closest("[data-tr-toggle]");
    if (tog) {
      const i = Number(tog.dataset.trToggle);
      if (rulesState.rules[i]) { rulesState.rules[i].enabled = tog.checked; render(); }
    }
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && event.target.matches("[data-tr-src], [data-tr-dst]")) {
      event.preventDefault();
      addRuleFromInputs();
    }
  });
  document.addEventListener("click", async (event) => {
    const tabBtn = event.target.closest("[data-tp-dlg-tab]");
    if (tabBtn) {
      const next = tabBtn.dataset.tpDlgTab;
      if (next !== activeTab) {
        if (activeTab === "rules" && bulkMode) syncBulkIfOpen();
        if (activeTab === "api") remember();
        activeTab = next;
        render();
      }
      return;
    }
    if (event.target.closest("[data-tr-mode]")) {
      if (bulkMode) { syncBulkIfOpen(); bulkMode = false; }
      else { bulkDraft = rulesToText(rulesState.rules); bulkMode = true; }
      render();
      return;
    }
    if (event.target.closest("[data-tr-add]")) { addRuleFromInputs(); return; }
    const caseBtn = event.target.closest("[data-tr-case]");
    if (caseBtn) {
      const i = Number(caseBtn.dataset.trCase);
      if (rulesState.rules[i]) { rulesState.rules[i].case_sensitive = !rulesState.rules[i].case_sensitive; render(); }
      return;
    }
    const delBtn = event.target.closest("[data-tr-del]");
    if (delBtn) {
      const i = Number(delBtn.dataset.trDel);
      rulesState.rules.splice(i, 1);
      bulkDraft = rulesToText(rulesState.rules);
      render();
      return;
    }
    if (event.target.closest("[data-tr-save]")) {
      if (bulkMode) syncBulkIfOpen();
      const pendingSrc = dialog()?.querySelector("[data-tr-src]")?.value?.trim();
      if (!bulkMode && pendingSrc) addRuleFromInputs();
      try {
        const saved = await PR.api("/api/translate/rules", { method: "POST", body: rulesState });
        rulesState = saved;
        PR.clearTranslationCache?.();
        try { window.parent?.noetisTabs?.clearTranslationCache?.(); } catch (_) {}
        dialog().classList.remove("open");
        PR.toast(PR.t("已保存 {n} 条翻译规则", { n: (saved.rules || []).length }));
        PR.refreshInspectorTranslation?.();
      } catch (e) { PR.toast(PR.t("保存失败：{msg}", { msg: e.message })); }
      return;
    }
    const clearBtn = event.target.closest("[data-tp-clear]");
    if (clearBtn) {
      const provider = dialog().querySelector("[data-tp-provider]").value;
      const field = clearBtn.dataset.tpClear;
      const draft = (drafts[provider] ||= {});
      draft["clear_" + field] = !draft["clear_" + field];
      render(provider);
      return;
    }
    if (event.target.closest("[data-tp-cancel]")) return dialog().classList.remove("open");
    if (event.target.closest("[data-tp-save]")) {
      const { provider, options } = collect();
      try {
        await PR.api("/api/config", { method: "POST", body: { selection_translation: { provider, [provider]: options } } });
        PR.clearTranslationCache?.();
        dialog().classList.remove("open");
        PR.toast(PR.t("已保存"));
      } catch (e) { PR.toast(PR.t("保存失败：{msg}", { msg: e.message })); }
      return;
    }
    if (event.target.closest("[data-tp-test-saved]")) {
      const { provider, options } = collect();
      remember();
      const clean = Object.fromEntries(Object.entries(options).filter(([k, v]) => typeof v === "string" && v && !v.startsWith("••••") && !k.startsWith("clear_")));
      const out = dialog().querySelector("[data-tp-test-result]");
      out.textContent = PR.t("正在测试…");
      try {
        const r = await PR.api("/api/translate/test", { method: "POST", body: { provider, options: clean, from_lang: "auto", to_lang: "zh" } });
        out.textContent = r.ok ? r.text + "  (" + r.elapsed + "ms)" : PR.t("测试失败：{msg}", { msg: r.error });
      } catch (e) { out.textContent = PR.t("测试失败：{msg}", { msg: e.message }); }
    }
  });
  PR.openTranslationSettings = open;
  PR.openTranslationRules = () => open(null, "rules");
})(window.PR);
