// In-app updates for the Windows NSIS installer, the macOS app and the Linux AppImage.
// The renderer never supplies a feed URL or installer path.
// An AppImage can only replace itself when launched from the .AppImage file (APPIMAGE is set);
// extracted or source runs keep the download link. macOS releases are signed with a fixed
// self-signed certificate (scripts/mac_sign.cjs); Squirrel.Mac only accepts an update signed by the same one.
function canUpdate(platform, env) {
  return platform === "win32" || platform === "darwin" || (platform === "linux" && !!env.APPIMAGE);
}

function updatesDisabled(env) {
  return /^(1|true|yes|on)$/i.test(String(env.NOETIS_NO_UPDATES || "").trim());
}

function registerUpdates({ app, ipcMain, updater, trustedWindow, getWindow, prepareInstall, recover, platform = process.platform, env = process.env }) {
  const supported = !updatesDisabled(env) && app.isPackaged && canUpdate(platform, env);
  let state = { supported, phase: "idle", version: "", percent: 0, error: "" };
  let busy = false;
  const publish = (patch) => {
    state = { ...state, ...patch };
    const win = getWindow();
    if (win && !win.isDestroyed()) win.webContents.send("noetis:update-state", state);
  };
  if (supported) {
    updater.autoDownload = false;
    updater.autoInstallOnAppQuit = false;
    updater.allowDowngrade = false;
    updater.setFeedURL({ provider: "github", owner: "HailToThee", repo: "noetis" });
    updater.on("error", error => publish({ phase: "error", error: error.message }));
    updater.on("download-progress", progress => publish({ phase: "downloading", percent: progress.percent, transferred: progress.transferred, total: progress.total }));
    updater.on("update-downloaded", info => publish({ phase: "downloaded", version: info.version, percent: 100 }));
  }
  ipcMain.handle("noetis:update-state", event => { trustedWindow(event); return state; });
  ipcMain.handle("noetis:update-download", async event => {
    trustedWindow(event);
    if (!supported || busy || state.phase === "downloaded") return state;
    busy = true;
    try {
      publish({ phase: "checking", error: "", percent: 0 });
      const result = await updater.checkForUpdates();
      if (!result || !result.isUpdateAvailable) {
        publish({ phase: "current" });
      } else {
        publish({ phase: "downloading", version: result.updateInfo.version });
        await updater.downloadUpdate();
      }
    } catch (error) { publish({ phase: "error", error: error.message }); }
    finally { busy = false; }
    return state;
  });
  ipcMain.handle("noetis:update-install", async event => {
    trustedWindow(event);
    if (!supported || busy || state.phase !== "downloaded") return state;
    busy = true;
    try {
      publish({ phase: "installing", error: "" });
      await prepareInstall();
      updater.quitAndInstall(true, true);
      if (state.phase === "error") await recover();
    } catch (error) {
      publish({ phase: "downloaded", error: error.message });
      await recover();
    } finally { busy = false; }
    return state;
  });
}

module.exports = { registerUpdates, canUpdate, updatesDisabled };
