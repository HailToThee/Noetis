/* Resolve PDF destinations into page numbers and user-space target points. */
(function (PR) {
  "use strict";

  function parse(array, pageCount, view) {
    if (!Array.isArray(array) || !array.length) return null;
    const pageIndex = Number.isInteger(array[0]) ? array[0] : null;
    if (pageIndex != null && pageCount != null && (pageIndex < 0 || pageIndex >= pageCount)) return null;
    const box = Array.isArray(view) && view.length === 4 ? view : [0, 0, 0, 0];
    const target = array[1];
    const name = typeof target === "string" ? target : (target && typeof target.name === "string" ? target.name : "");
    let x = box[0], y = box[3], rect = null;
    let hasX = false, hasY = false;
    if (name === "XYZ") {
      if (Number.isFinite(array[2])) { x = array[2]; hasX = true; }
      if (Number.isFinite(array[3])) { y = array[3]; hasY = true; }
    } else if (name === "FitH" || name === "FitBH") {
      if (Number.isFinite(array[2])) { y = array[2]; hasY = true; }
    } else if (name === "FitR") {
      if (Number.isFinite(array[2])) { x = array[2]; hasX = true; }
      if (Number.isFinite(array[5])) { y = array[5]; hasY = true; }
      if ([array[2], array[3], array[4], array[5]].every(Number.isFinite)) {
        rect = [array[2], array[3], array[4], array[5]];
      }
    } else if (name === "FitV" || name === "FitBV") {
      if (Number.isFinite(array[2])) { x = array[2]; hasX = true; }
    }
    return {
      pageIndex,
      x,
      y,
      hasX,
      hasY,
      name,
      zoom: name === "XYZ" && Number.isFinite(array[4]) ? array[4] : null,
      rect,
    };
  }

  async function resolve(pdf, dest) {
    if (!pdf || dest == null) return null;
    try {
      const array = typeof dest === "string" ? await pdf.getDestination(dest) : dest;
      if (!Array.isArray(array) || !array.length) return null;
      const ref = array[0];
      // PDF destinations store page numbers as 0-based indices.
      const pageIndex = typeof ref === "number" ? ref : await pdf.getPageIndex(ref);
      if (!Number.isInteger(pageIndex) || pageIndex < 0 || pageIndex >= pdf.numPages) return null;
      const page = await pdf.getPage(pageIndex + 1);
      const base = page.getViewport({ scale: 1 });
      const view = Array.isArray(page.view) && page.view.length === 4
        ? page.view
        : [0, 0, base.width, base.height];
      const parsed = parse(array, pdf.numPages, view);
      if (!parsed) return null;
      return { ...parsed, pageNumber: pageIndex + 1, pageIndex, view };
    } catch (_) {
      return null;
    }
  }

  PR.pdfDest = { parse, resolve };
})(window.PR);
