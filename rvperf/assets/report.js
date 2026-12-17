"use strict";
document.querySelector("#print")?.addEventListener("click", () => window.print());
const panels = Array.from(document.querySelectorAll("[data-panel]"));
const tabs = document.querySelectorAll("[data-device]");
function selectDevice() {
  const match = location.hash.match(/^#device-(\d+)$/);
  const active = match && Number(match[1]) < panels.length ? Number(match[1]) : 0;
  panels.forEach((panel, i) => { panel.hidden = i !== active; });
  tabs.forEach((tab, i) => tab.setAttribute("aria-current", String(i === active)));
}
tabs.forEach(tab => tab.addEventListener("click", event => {
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  history.pushState(null, "", tab.hash);
  selectDevice();
}));
window.addEventListener("hashchange", selectDevice);
window.addEventListener("popstate", selectDevice);
document.querySelectorAll(".matrix a[href^='#device-']").forEach(link => {
  link.addEventListener("click", event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    history.pushState(null, "", link.hash);
    selectDevice();
    document.getElementById(link.hash.slice(1))?.scrollIntoView();
  });
});
selectDevice();
document.querySelectorAll(".filterable").forEach(section => {
  const input = section.querySelector("input");
  const select = section.querySelector("select");
  const count = section.querySelector(".matches");
  const rows = Array.from(section.querySelectorAll("tbody tr")).map(row => ({
    row, text: row.textContent.toLowerCase(), states: row.dataset.status.split(" ")
  }));
  const update = () => {
    const query = input.value.trim().toLowerCase();
    let n = 0;
    for (const item of rows) {
      item.row.hidden = !item.text.includes(query) || !!select.value && !item.states.includes(select.value);
      if (!item.row.hidden) ++n;
    }
    count.textContent = n + " / " + rows.length;
  };
  input.addEventListener("input", update);
  select.addEventListener("change", update);
  update();
});
