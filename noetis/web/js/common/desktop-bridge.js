// Only same-origin pages inside our tab shell inherit the main-frame bridge.
(() => {
  if (window.noetisDesktop || window.parent === window) return;
  try {
    const host = window.parent;
    if (host.location.origin !== location.origin || !host.noetisTabs || !host.noetisDesktop) return;
    window.noetisDesktop = Object.fromEntries(
      Object.entries(host.noetisDesktop).filter(([key]) => key !== 'onBeforeQuit')
    );
  } catch (_) { /* External frames receive no desktop capabilities. */ }
})();
