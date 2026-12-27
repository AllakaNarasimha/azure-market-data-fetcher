import { $ } from "/static/shared.js";
import { fail, loadSymbols } from "/static/chain.js";
import { downloadError, loadDownloadSymbols, loadHolidays, refreshJobs } from "/static/downloader.js";
import { strategyDefaults } from "/static/strategy.js";

const tabs = [...document.querySelectorAll('[role="tab"]')];

function selectTab(tab, focus = false) {
  tabs.forEach(item => {
    const active = item === tab;
    item.setAttribute("aria-selected", String(active));
    item.tabIndex = active ? 0 : -1;
    $(item.getAttribute("aria-controls")).hidden = !active;
  });
  if (tab.id === "tab-strategy") strategyDefaults();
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

loadSymbols().catch(fail);
loadDownloadSymbols().catch(downloadError);
loadHolidays().catch(error => downloadError(new Error(`Unable to load trading holidays: ${error.message}`)));
refreshJobs().catch(downloadError);
setInterval(() => refreshJobs().catch(downloadError), 2000);
