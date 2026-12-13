/* 一键停止处理：表头的“停止处理”按钮（有论文在用模型时才出现）。 */
(function (PR) {
  "use strict";
  const L = PR.lib;
  const btn = PR.$("#stopAllBtn");

  // 正在或等着用模型的论文；只渲染原页的（type 为 prepare）不算
  L.modelBusy = (i) => !!(i.job && ["queued", "running", "confirm"].includes(i.job.state) && i.job.type !== "prepare");

  PR.stopJobs = async function (items, at) {
    const its = items.filter(L.modelBusy);
    if (!its.length) return PR.toast(PR.t("选中的论文没有在处理"));
    if (!(await PR.confirm({ title: PR.t("停止 {n} 篇的处理？", { n: its.length }), body: PR.t("已完成的部分保留；还没渲染的原页照常渲染。"), ok: PR.t("停止"), danger: true, at }))) return;
    try {
      const r = await PR.api("/api/jobs/stop", { method: "POST", body: { ids: its.map((i) => i.id) } });
      PR.toast(PR.t("已停止 {n} 篇", { n: r.stopped }));
    } catch (e) { PR.toast(PR.t("停止失败：{msg}", { msg: PR.esc(e.message) })); }
    L.load();
  };

  PR.renderStopAll = function () {
    const n = L.items.filter(L.modelBusy).length;
    btn.hidden = !n || L.picking;
    btn.innerHTML = PR.icon("stop", "sm") + PR.t("停止处理（{n}）", { n });
  };
  btn.title = PR.t("停止所有论文的整理任务，已完成的部分保留");
  btn.onclick = () => PR.stopJobs(L.items, btn);
})(window.PR);
