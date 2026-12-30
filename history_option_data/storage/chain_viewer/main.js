import { $, api, post } from "/static/shared.js";
import { fail, loadSymbols } from "/static/chain.js";
import { applyDownloadSettings, downloadError, loadDownloadSymbols, loadHolidays, refreshJobs } from "/static/downloader.js";
import { initDownloadSettings } from "/static/download-settings.js";

const tabs = [...document.querySelectorAll('[role="tab"]')];
let researchModule;
let pendingResearchRun;

function selectTab(tab, focus = false) {
  tabs.forEach(item => {
    const active = item === tab;
    item.setAttribute("aria-selected", String(active));
    item.tabIndex = active ? 0 : -1;
    $(item.getAttribute("aria-controls")).hidden = !active;
  });
  $("app-menu").hidden = tab.id !== "tab-download";
  if ($("app-menu").hidden) {
    $("app-menu-options").hidden = true;
    $("menu-toggle").setAttribute("aria-expanded", "false");
  }
  if (tab.id === "tab-strategy") {
    import("/static/research-runner.js").then(module => {
      researchModule = module;
      if (!$("panel-strategy").hidden) {
        if (pendingResearchRun) {
          module.showResearchRun(pendingResearchRun);
          pendingResearchRun = null;
        } else module.initResearch();
      }
    }).catch(error => {
      $("research-message").textContent =
        `Unable to load shared runner: ${error.message}. Restart the viewer after active downloads finish.`;
    });
  } else researchModule?.suspendResearch();
  if (tab.id === "tab-builder") {
    import("/static/strategy-builder.js").then(builder => {
      if (!$("panel-builder").hidden) builder.initBuilder(id => {
        pendingResearchRun = id;
        selectTab($("tab-strategy"), true);
      });
    }).catch(error => {
      $("builder-message").textContent =
        `Unable to load builder: ${error.message}. Restart the viewer after active downloads finish.`;
    });
  }
  if (tab.id === "tab-regime") {
    import("/static/regime.js").then(module => module.initRegime()).catch(() => {
      $("regime-message").textContent = "Restart the viewer after active downloads finish to use market regime replay.";
    });
  }
  if (focus) tab.focus();
}
tabs.forEach((tab, index) => {
  tab.onclick = () => selectTab(tab);
  tab.onkeydown = event => {
    let target;
    if (event.key === "ArrowRight") target = (index + 1) % tabs.length;
    else if (event.key === "ArrowLeft") target = (index + tabs.length - 1) % tabs.length;
    else if (event.key === "Home") target = 0;
    else if (event.key === "End") target = tabs.length - 1;
    else return;
    event.preventDefault();
    selectTab(tabs[target], true);
  };
});

initDownloadSettings({
  load: () => api("download-settings"),
  save: body => post("download-settings", body),
  reset: body => post("download-settings/reset", body),
  onSaved: applyDownloadSettings,
});

loadSymbols().catch(fail);
loadDownloadSymbols().catch(downloadError);
loadHolidays().catch(error => downloadError(new Error(`Unable to load download settings or trading holidays: ${error.message}`)));
refreshJobs().catch(downloadError);
setInterval(() => refreshJobs().catch(downloadError), 2000);
