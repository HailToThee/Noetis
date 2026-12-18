/* Reader shell: web entries use the integrated browser view; PDF entries keep the original view. */
(function (PR) {
  "use strict";
  const body = document.body;
  const isWeb = () => PR.state.paper?.meta?.source_type === "web";

  function apply() {
    if (isWeb()) {
      body.classList.add("view-web");
      body.classList.remove("view-original", "view-translation", "translation-guide");
      PR.webShell?.show?.();
      PR.syncInlineWeb?.();
      return;
    }
    body.classList.remove("view-web");
    body.classList.add("view-original");
    body.classList.remove("view-translation", "translation-guide");
    PR.originalView?.show();
  }

  PR.setMainView = apply;
  PR.mainView = () => (isWeb() ? "web" : "original");
  PR.setView = apply;

  PR.on("rendered", apply);
  if (PR.state.paper) apply();
  else body.classList.add("view-original");
})(window.PR);
