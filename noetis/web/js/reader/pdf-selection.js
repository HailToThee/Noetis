/* Selection actions over the original PDF text layer. */
(function (PR) {
  "use strict";

  const bar = document.createElement("div");
  bar.id = "pdfselbar";
  bar.setAttribute("role", "toolbar");
  bar.innerHTML =
    '<span class="pdf-sel-colors">' +
    ["yellow", "green", "blue", "pink"].map((c) =>
      '<button type="button" class="pdf-color-dot dot-' + c + '" data-pdf-sel="hl" data-color="' + c + '" title="' + PR.esc(PR.t("高亮：{color}", { color: PR.HL_COLORS.find(([k]) => k === c)?.[1] || c })) + '"></button>').join("") +
    '</span>' +
    '<button type="button" data-pdf-sel="ul" title="' + PR.t("下划线") + '"><u>U</u> ' + PR.t("划线") + "</button>" +
    '<button type="button" data-pdf-sel="note">' + PR.icon("note", "sm") + PR.t("记笔记") + "</button>" +
    '<span class="pdf-sel-divider"></span>' +
    '<button type="button" data-pdf-sel="translate">' + PR.icon("en", "sm") + PR.t("翻译") + "</button>" +
    '<button type="button" data-pdf-sel="chat">' + PR.icon("sparkle", "sm") + PR.t("问 AI") + "</button>" +
    '<button type="button" data-pdf-sel="copy">' + PR.icon("copy", "sm") + PR.t("复制") + "</button>";
  document.body.append(bar);

  let pending = null;
  const hide = () => {
    pending = null;
    bar.classList.remove("open");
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
    bar.classList.add("open");
    PR.inspectorTranslationAuto?.(found.quote, found.page);
    const r = found.rect;
    const width = bar.offsetWidth;
    const above = r.top - bar.offsetHeight - 8;
    bar.style.left = Math.max(8, Math.min(innerWidth - width - 8, r.left + r.width / 2 - width / 2)) + "px";
    bar.style.top = Math.max(54, above < 54 ? r.bottom + 8 : above) + "px";
  };
  document.addEventListener("mouseup", (event) => {
    if (!event.target.closest || !event.target.closest(".pdf-text-layer")) return;
    setTimeout(show, 10);
  });
  document.addEventListener("selectionchange", PR.debounce(() => {
    const selection = getSelection();
    if (!selection || selection.isCollapsed) hide();
  }, 120));
  document.addEventListener("scroll", hide, { passive: true, capture: true });
  bar.addEventListener("mousedown", (event) => event.preventDefault());
  bar.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-pdf-sel]");
    if (!button || !pending) return;
    const selection = pending;
    const action = button.dataset.pdfSel;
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
  PR.pdfSelection = { bar, show, hide, pending: () => pending };
})(window.PR);

