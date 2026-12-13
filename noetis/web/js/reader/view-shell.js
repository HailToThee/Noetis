/* PDF-only reader shell. The reflowed translation view is no longer exposed. */
(function (PR) {
  "use strict";
  const body = document.body;

  function original() {
    body.classList.add("view-original");
    body.classList.remove("view-translation", "translation-guide");
    PR.originalView?.show();
  }

  PR.setMainView = original;
  PR.mainView = () => "original";
  PR.setView = original;

  PR.on("rendered", () => { if (PR.mainView() === "original") PR.originalView?.show(); });
  original();
})(window.PR);
