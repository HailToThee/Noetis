/* 导入：对话框（选文件 / 链接）+ 把 PDF 拖进窗口任何地方 + 在页面上直接粘贴链接。 */
(function (PR) {
  "use strict";
  const L = PR.lib;
  const dlg = PR.$("#importDlg");
  const pref = () => Object.assign({ keepFilename: false }, PR.ls.get("noetis-import", null) || {});
  const savePref = (p) => PR.ls.set("noetis-import", Object.assign(pref(), p));

  PR.openImport = function (ref) {
    const p = pref();
    const interactive = window.noetisDesktop && window.parent !== window && window.parent.noetisLiveTabs && PR.feature("interactiveWeb");
    dlg.querySelector(".dialog").innerHTML =
      '<div class="imp-head"><h2>' + PR.t("导入论文或博客") + '</h2><button type="button" class="btn icon" id="impCloseX" aria-label="' + PR.t("关闭") + '" title="' + PR.t("关闭") + '">' + PR.icon("x", "sm") + "</button></div>" +
      '<div class="dropzone" id="pick">' + PR.icon("upload") + '<div class="big">' + PR.t("选择 PDF，或拖到这里") + '</div><div class="hint">' + PR.t("可以一次选多个；同一个文件不会重复导入") + "</div></div>" +
      '<div class="or">' + PR.t("或者") + "</div>" +
      '<label class="field"><span>' + PR.t("博客链接、论文链接、arXiv 编号、DOI 或论文标题") + '</span><div class="inline"><input class="input" id="arxivRef" placeholder="' + PR.t("2411.00640 · 10.18653/v1/N19-1423 · 论文或博客网页链接 · 论文标题") + '">' +
      '<button class="btn accent" id="arxivGo">' + PR.t("导入") + "</button></div></label>" +
      (interactive ? '<label class="field"><span>' + PR.t("链接类型") + '</span><select class="input" id="impKind"><option value="auto">' + PR.t("自动识别") + '</option><option value="web">' + PR.t("网页 / 博客（保留原排版）") + '</option><option value="interactive">' + PR.t("交互网页（在线阅读）") + '</option><option value="pdf">' + PR.t("PDF 论文") + '</option></select></label>' : '') +
      '<div class="imp-bulk"><button class="linkish" id="folderGo">' + PR.icon("folder", "sm") + PR.t("导入整个文件夹") + "</button>" +
      '<button class="linkish" id="zoteroGo">' + PR.icon("upload", "sm") + PR.t("从 Zotero 迁移整个文献库") + "</button></div>" +
      '<div class="imp-section">' +
      '<label class="zt-opt"><input type="checkbox" id="impKeepFilename"' + (p.keepFilename ? " checked" : "") + ">" + PR.t("用原文件名作为文献库标题") + "</label>" +
      "</div>" +
      '<div class="actions"><button class="btn" id="impClose">' + PR.t("关闭") + "</button></div>";
    dlg.classList.add("open");
    setTimeout(() => {
      if (!dlg.classList.contains("open")) return;
      const i = PR.$("#arxivRef"); if (ref) i.value = ref; i.focus();
    }, 50);
  };

  const close = () => dlg.classList.remove("open");
  function opts(pdfOnly = false) {
    return { translate: false, read: false, scope: "all", model: "", target: "", translation_extra: "" };
  }

  dlg.addEventListener("click", (e) => {
    if (e.target === dlg || e.target.closest("#impClose, #impCloseX")) close();
    if (e.target.closest("#pick")) { delete PR.$("#fileInput").dataset.pdfOnly; PR.$("#fileInput").click(); }
    if (e.target.closest("#arxivGo")) importRef(PR.$("#arxivRef").value);
    if (e.target.closest("#impEngine")) { close(); PR.openSettings(); }
    if (e.target.closest("#zoteroGo")) { close(); PR.openZotero(); }
    if (e.target.closest("#folderGo")) { close(); PR.openFolderImport(!!pref().keepFilename); }
  });
  dlg.addEventListener("change", (e) => {
    if (e.target.id === "impKeepFilename") savePref({ keepFilename: e.target.checked });
  });
  dlg.addEventListener("keydown", (e) => { if (e.target.id === "arxivRef" && e.key === "Enter") importRef(e.target.value); if (e.key === "Escape") close(); });
  PR.$("#importBtn").onclick = () => PR.openImport();
  PR.$("#fileInput").addEventListener("change", (e) => {
    const pdfOnly = e.target.dataset.pdfOnly === "1";
    delete e.target.dataset.pdfOnly;
    importFiles(Array.from(e.target.files), pdfOnly);
    e.target.value = "";
  });
  PR.$("#fileInput").addEventListener("cancel", (e) => { delete e.target.dataset.pdfOnly; });
  PR.importPdfOnly = async function () {
    const ref = PR.$("#arxivRef").value.trim();
    if (ref) {
      const button = PR.$("#impPdfOnly");
      if (button.disabled) return;
      button.disabled = true;
      try { await importRef(ref, true); }
      finally { button.disabled = false; }
    } else {
      // Open synchronously from the click so browsers preserve user activation.
      const input = PR.$("#fileInput");
      input.dataset.pdfOnly = "1";
      input.click();
    }
  };

  async function importFiles(files, pdfOnly = false) {
    const pdfs = files.filter((f) => /\.pdf$/i.test(f.name) || f.type === "application/pdf");
    if (!pdfs.length) return PR.toast(PR.t("只支持 PDF 文件"));
    const o = opts(pdfOnly);
    const keepFilename = pref().keepFilename ? "1" : "0";
    const activeCat = !pdfOnly && L.tag ? L.tag : "";
    let last = null;
    for (const [k, f] of pdfs.entries()) {
      PR.toast(PR.t("正在导入 {i}/{n}：{name}", { i: k + 1, n: pdfs.length, name: PR.esc(f.name) }), null, 60000);
      try {
        const r = await PR.api("/api/import?translate=" + (o.translate ? 1 : 0) + "&read=" + (o.read ? 1 : 0) + "&model=" + encodeURIComponent(o.model) + "&target=" + encodeURIComponent(o.target) + "&scope=" + encodeURIComponent(o.scope) + "&translation_extra=" + encodeURIComponent(o.translation_extra) + "&keep_filename=" + keepFilename + "&category=" + encodeURIComponent(activeCat) + "&name=" + encodeURIComponent(f.name), { method: "POST", body: f });
        last = r.id;
        if (!r.new) PR.toast(r.queued ? PR.t("《{name}》已重新加入准备队列", { name: PR.esc(f.name) }) : PR.t("《{name}》已经在库里了", { name: PR.esc(f.name) }));
      } catch (e) { PR.toast(PR.t("导入失败：{msg}", { msg: PR.esc(e.message) })); }
    }
    await L.load();
    if (last) { L.select(last); PR.toast(PR.t("已导入 {n} 篇", { n: pdfs.length }), { label: PR.t("打开"), fn: () => L.openReader(last) }, 6000); }
  }

  async function importRef(ref, pdfOnly = false) {
    ref = (ref || "").trim();
    if (!ref) return;
    const kind = PR.$("#impKind")?.value || "auto";
    const interactive = kind === "interactive" && !pdfOnly;
    const btn = PR.$("#arxivGo");
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spin"></span> ' + PR.t("查找中"); }
    else PR.toast('<span class="spin"></span> ' + PR.t("正在查找并下载 {ref}", { ref: PR.esc(ref) }), null, 60000);
    const o = opts(pdfOnly);
    const activeCat = !pdfOnly && L.tag ? L.tag : "";
    try {
      const r = await PR.api("/api/import-url", { method: "POST", body: { ref, kind: pdfOnly ? "pdf" : kind, category: activeCat, ...o } });
      close();
      await L.load();
      L.select(r.id);
      if (interactive && window.parent.noetisTabs) {
        await window.parent.noetisTabs.open("/read/" + encodeURIComponent(r.id), { interactive: true });
        return;
      }
      PR.toast(r.new ? PR.t("已导入") : r.queued ? PR.t("已重新加入准备队列") : PR.t("这篇已经在库里了"), { label: PR.t("打开"), fn: () => L.openReader(r.id) }, 6000);
    } catch (e) {
      PR.toast(PR.t("导入失败：{msg}", { msg: PR.esc(e.message) }), null, 8000);
      if (btn) { btn.disabled = false; btn.textContent = PR.t("导入"); }
    }
  }
  PR.importRef = importRef;

  /* 在文献库页面直接 Ctrl+V 一个链接或 arXiv 编号 */
  document.addEventListener("paste", (e) => {
    if (e.target.closest("input, textarea, [contenteditable]") || PR.$(".dialog-backdrop.open")) return;
    const files = Array.from(e.clipboardData.files || []);
    if (files.length) { e.preventDefault(); return importFiles(files); }
    const t = (e.clipboardData.getData("text") || "").trim();
    if (/^(https?:\/\/\S+|(arxiv:)?\d{4}\.\d{4,5}(v\d+)?|(doi:\s*)?10\.\d{4,9}\/\S+)$/i.test(t)) { e.preventDefault(); PR.openImport(t); }
  });

  /* 拖进窗口任何地方都能导入 */
  let depth = 0;
  const overlay = PR.$("#dropOverlay");
  const hasFiles = (e) => Array.from(e.dataTransfer && e.dataTransfer.types || []).includes("Files");
  window.addEventListener("dragenter", (e) => { if (!hasFiles(e)) return; depth++; overlay.classList.add("on"); });
  window.addEventListener("dragleave", () => { depth = Math.max(0, depth - 1); if (!depth) overlay.classList.remove("on"); });
  window.addEventListener("dragover", (e) => { if (hasFiles(e)) e.preventDefault(); });
  window.addEventListener("drop", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault(); depth = 0; overlay.classList.remove("on");
    importFiles(Array.from(e.dataTransfer.files));
  });
})(window.PR);
