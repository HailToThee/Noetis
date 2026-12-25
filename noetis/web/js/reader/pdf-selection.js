/* Selection actions over the original PDF text layer, with optional inline translation popup. */
(function (PR) {
  "use strict";

  const INLINE_KEY = "noetis-pdf-inline-translate";
  const getInline = () => {
    if (PR.pdfInlineTranslate?.get) return PR.pdfInlineTranslate.get();
    const v = PR.ls?.get?.(INLINE_KEY, null);
    return v == null ? true : !!v;
  };
  const setInline = (on) => {
    if (PR.pdfInlineTranslate?.set) return PR.pdfInlineTranslate.set(on);
    PR.ls?.set?.(INLINE_KEY, !!on);
    return !!on;
  };

  const bar = document.createElement("div");
  bar.id = "pdfselbar";
  bar.setAttribute("role", "toolbar");
  bar.innerHTML =
    '<div class="pdf-sel-row">' +
      '<span class="pdf-sel-colors">' +
      ["yellow", "green", "blue", "pink"].map((c) =>
        '<button type="button" class="pdf-color-dot dot-' + c + '" data-pdf-sel="hl" data-color="' + c + '" title="' + PR.esc(PR.t("高亮：{color}", { color: PR.HL_COLORS.find(([k]) => k === c)?.[1] || c })) + '"></button>').join("") +
      '</span>' +
      '<button type="button" data-pdf-sel="ul" title="' + PR.t("下划线") + '"><u>U</u> ' + PR.t("划线") + "</button>" +
      '<button type="button" data-pdf-sel="note">' + PR.icon("note", "sm") + PR.t("记笔记") + "</button>" +
      '<span class="pdf-sel-divider"></span>' +
      '<button type="button" data-pdf-sel="translate">' + PR.icon("en", "sm") + PR.t("翻译") + "</button>" +
      '<button type="button" data-pdf-sel="chat">' + PR.icon("sparkle", "sm") + PR.t("问 AI") + "</button>" +
      '<button type="button" data-pdf-sel="copy">' + PR.icon("copy", "sm") + PR.t("复制") + "</button>" +
      '<span class="pdf-sel-divider"></span>' +
      '<button type="button" class="pdf-sel-inline-toggle" data-pdf-sel="toggle-inline" aria-pressed="true"></button>' +
    '</div>' +
    '<div class="pdf-sel-tr" hidden>' +
      '<div class="pdf-sel-tr-body" role="status" aria-live="polite"></div>' +
      '<div class="pdf-sel-tr-foot">' +
        '<button type="button" data-pdf-sel="copy-tr">' + PR.icon("copy", "sm") + PR.t("复制译文") + "</button>" +
        '<button type="button" data-pdf-sel="retry-tr">' + PR.t("重译") + "</button>" +
        '<button type="button" data-pdf-sel="open-tr">' + PR.t("侧栏打开") + "</button>" +
      '</div>' +
    '</div>';
  document.body.append(bar);

  const trBox = bar.querySelector(".pdf-sel-tr");
  const trBody = bar.querySelector(".pdf-sel-tr-body");
  const toggleBtn = bar.querySelector("[data-pdf-sel='toggle-inline']");

  let pending = null;
  let inlineSeq = 0;
  let lastTranslated = "";
  let interactingInBar = false;

  const paintToggle = () => {
    const on = getInline();
    toggleBtn.classList.toggle("on", on);
    toggleBtn.setAttribute("aria-pressed", String(on));
    toggleBtn.innerHTML = '<span class="pdf-sel-dot" aria-hidden="true"></span>' + PR.t("浮译");
    toggleBtn.title = on ? PR.t("浮条直接翻译：已开启（点击关闭）") : PR.t("浮条直接翻译：已关闭（点击开启）");
  };
  paintToggle();
  PR.on?.("pdf-inline-translate-changed", () => {
    paintToggle();
    if (!pending) return;
    if (getInline()) runInline(pending, false);
    else { trBox.hidden = true; bar.classList.remove("has-tr"); position(pending.rect); }
  });

  const position = (r) => {
    if (!r) return;
    const width = bar.offsetWidth;
    const height = bar.offsetHeight;
    const above = r.top - height - 8;
    const below = r.bottom + 8;
    const top = above >= 54 ? above : (below + height <= innerHeight - 8 ? below : Math.max(54, innerHeight - height - 8));
    bar.style.left = Math.max(8, Math.min(innerWidth - width - 8, r.left + r.width / 2 - width / 2)) + "px";
    bar.style.top = top + "px";
  };

  let inlineCtrl = null;
  let posRaf = 0;
  const schedulePos = (rect) => {
    if (posRaf) return;
    if (typeof requestAnimationFrame === "function") {
      posRaf = requestAnimationFrame(() => { posRaf = 0; if (pending) position(rect); });
    } else {
      position(rect);
    }
  };
  const cancelInline = () => {
    if (inlineCtrl) { inlineCtrl.abort(); inlineCtrl = null; }
    if (posRaf && typeof cancelAnimationFrame === "function") { cancelAnimationFrame(posRaf); posRaf = 0; }
  };

  const runInline = async (sel, force) => {
    if (!sel || !sel.quote) return;
    cancelInline();
    const seq = ++inlineSeq;
    const ctrl = typeof AbortController === "function" ? new AbortController() : null;
    inlineCtrl = ctrl;
    lastTranslated = "";
    trBox.hidden = false;
    bar.classList.add("has-tr");
    trBody.textContent = PR.t("正在翻译…");
    trBody.setAttribute("aria-busy", "true");
    position(sel.rect);
    try {
      const onDelta = (partial) => {
        if (seq !== inlineSeq || !pending || !partial) return;
        lastTranslated = partial;
        trBody.textContent = partial;
        schedulePos(sel.rect);
      };
      const translated = PR.fetchSelectionTranslation
        ? await PR.fetchSelectionTranslation(sel.quote, sel.page, !!force, onDelta, ctrl?.signal)
        : (await PR.api("/api/p/" + PR.pid + "/translate-selection", {
            method: "POST",
            body: { anchor: null, text: sel.quote, page: sel.page || null, from_lang: "auto", to_lang: "auto" },
          })).translation || "";
      if (seq !== inlineSeq || !pending) return;
      lastTranslated = translated;
      trBody.textContent = translated || PR.t("没有译文");
      position(sel.rect);
    } catch (error) {
      if (error?.name === "AbortError") return;
      if (seq !== inlineSeq || !pending) return;
      trBody.textContent = PR.t("翻译失败：{msg}", { msg: error.message });
      position(sel.rect);
    } finally {
      if (inlineCtrl === ctrl) inlineCtrl = null;
      if (seq === inlineSeq) trBody.setAttribute("aria-busy", "false");
    }
  };

  const hide = () => {
    cancelInline();
    inlineSeq++;
    pending = null;
    lastTranslated = "";
    interactingInBar = false;
    trBox.hidden = true;
    bar.classList.remove("open", "has-tr");
  };
  const selected = () => {
    const selection = getSelection();
    if (!selection || selection.isCollapsed || !selection.rangeCount) return null;
    const range = selection.getRangeAt(0);
    const node = range.startContainer.nodeType === 1 ? range.startContainer : range.startContainer.parentElement;
    const layer = node && node.closest(".pdf-text-layer");
    if (!layer) return null;
    const raw = PR.selectionText ? PR.selectionText(range) : selection.toString();
    const quote = PR.cleanSelection(raw || selection.toString());
    if (!quote) return null;
    const pageNode = node.closest(".om-page");
    const page = Number(node.closest(".pv-page")?.dataset.n || pageNode?.dataset.page || node.closest("[id^='p-']")?.id.slice(2) || 0) || null;
    const rects = pageNode && PR.pdfNotes?.rectsFromRange ? PR.pdfNotes.rectsFromRange(range, pageNode) : [];
    return { quote, rect: range.getBoundingClientRect(), page, rects, selection };
  };
  const show = () => {
    const found = selected();
    if (!found) return hide();
    pending = found;
    paintToggle();
    bar.classList.add("open");
    PR.inspectorTranslationAuto?.(found.quote, found.page);
    if (getInline()) {
      runInline(found, false);
    } else {
      trBox.hidden = true;
      bar.classList.remove("has-tr");
      position(found.rect);
    }
  };
  document.addEventListener("mouseup", (event) => {
    if (!event.target.closest || (!event.target.closest(".pdf-text-layer") && !event.target.closest(".om-page"))) return;
    interactingInBar = false;
    setTimeout(show, 10);
  });
  document.addEventListener("mousedown", (event) => {
    if (bar.contains(event.target)) {
      interactingInBar = true;
      return;
    }
    interactingInBar = false;
    if (pending && !event.target.closest?.(".pdf-text-layer")) hide();
  }, true);
  document.addEventListener("selectionchange", PR.debounce(() => {
    if (interactingInBar) return;
    const selection = getSelection();
    if (!selection || selection.isCollapsed) hide();
  }, 120));
  document.addEventListener("scroll", (event) => {
    if (event.target && bar.contains(event.target)) return;
    hide();
  }, { passive: true, capture: true });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && pending) hide();
  });
  // Keep PDF selection intact when clicking toolbar buttons, while letting users select/scroll inside translation text.
  bar.addEventListener("mousedown", (event) => {
    if (!event.target.closest(".pdf-sel-tr-body")) event.preventDefault();
  });
  bar.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-pdf-sel]");
    if (!button || !pending) return;
    const selection = pending;
    const action = button.dataset.pdfSel;
    if (action === "toggle-inline") {
      const hadInspector = !!PR.pdfInlineTranslate?.set;
      const next = setInline(!getInline());
      if (!hadInspector) {
        paintToggle();
        if (next) runInline(selection, false);
        else { trBox.hidden = true; bar.classList.remove("has-tr"); position(selection.rect); }
      }
      return;
    }
    if (action === "retry-tr") {
      runInline(selection, true);
      return;
    }
    if (action === "copy-tr") {
      const txt = lastTranslated || trBody.textContent || "";
      if (!txt) return;
      try {
        await navigator.clipboard.writeText(txt);
        PR.toast(PR.t("已复制"));
      } catch (_) {
        PR.toast(PR.t("复制失败，请手动选中"));
      }
      return;
    }
    if (action === "open-tr") {
      const { quote, rect, page } = selection;
      hide();
      PR.translateSelection({ quote, rect, page });
      return;
    }
    if (action === "hl" || action === "ul" || action === "note") {
      const color = action === "hl" ? button.dataset.color : PR.pdfNotes?.color?.() || "yellow";
      PR.pdfNotes?.setColor?.(color);
      const note = PR.pdfNotes?.create?.(selection, { style: action === "ul" ? "underline" : "highlight", color });
      hide();
      if (note && action === "note") PR.pdfNotes?.openEditor?.(note.id);
      return;
    }
    const { quote, rect, page } = selection;
    hide();
    if (action === "translate") {
      PR.translateSelection({ quote, rect, page });
    } else if (action === "chat") {
      PR.chatAsk({ anchor: "head", quote, page, source: page ? PR.t("原文 P.{p}", { p: page }) : PR.t("原文") });
    } else if (action === "copy") {
      try {
        await navigator.clipboard.writeText(quote);
        PR.toast(PR.t("已复制"));
      } catch (_) {
        PR.toast(PR.t("复制失败，请手动选中"));
      }
    }
  });
  PR.pdfSelection = { bar, show, hide, pending: () => pending, setInline, getInline };
})(window.PR);
