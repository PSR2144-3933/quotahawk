import { $, html, icon, exact, short, pct, stamp, duration, showDrawer, rangeNames } from "./ui.js";
import { amount } from "./costs.js";

const tools = {
  antigravity: ["Google Antigravity", "Gemini and other model limits from agy usage.", "Check quota"],
  gemini: ["Gemini CLI", "Token counts from saved chat sessions.", "Read history"],
  claude: ["Claude Code", "Assistant usage from local project logs.", "Read history"],
  kimi: ["Kimi Code", "Metered requests from local agent logs.", "Read history"],
  opencode: ["OpenCode", "Seven-day totals from opencode stats.", "Read stats"]
};
const local = ["gemini","claude","kimi"];
const snapshots = new Map();
let busy = false;
let period = "7d";

function quota(result) {
  const groups = new Map();
  for (const row of result.limits) {
    if (!groups.has(row.group)) groups.set(row.group, []);
    groups.get(row.group).push(row);
  }
  return Array.from(groups, ([name, limits]) => `<div class="other-group">
    <strong>${html(name)}</strong>
    ${limits.map(row => {
      const seconds = row.resets ? row.resets - Date.now()/1000 : null;
      const expired = seconds != null && seconds <= 0;
      const when = expired ? "Reset passed · Refresh for a new reading" :
        seconds == null ? "Reset time unavailable" : `Resets in ${duration(seconds)} · ${stamp(row.resets)}`;
      const color = row.remaining <= 10 ? "var(--red)" : row.remaining <= 25 ? "var(--amber)" : "var(--accent)";
      return `<div class="window">
        <div class="window-label"><span>${html(row.window)}</span>
          <strong>${expired ? "Unknown" : pct(row.remaining) + " left"}</strong></div>
        <div class="track"><i style="width:${expired ? 0 : row.remaining}%;background:${color}"></i></div>
        <div class="window-meta">${html(when)}</div>
      </div>`;
    }).join("")}
  </div>`).join("");
}

function history(result) {
  const details = result.files === 0 ? "No saved sessions found in the default location." :
    result.total === 0 ? "No metered activity in this period." : "";
  const gap = result.partial || result.skipped ? '<p class="warn">Partial results · Some files or records could not be read.</p>' : "";
  if (details) return `<p>${details}</p>${gap}`;
  const metrics = [["Tokens",result.total],["Output",result.output],["Cache reads",result.cached],["Sessions",result.sessions]];
  return `<div class="other-metrics">${metrics.map(([name,value]) =>
    `<div><span>${name}</span><b title="${exact(value)}">${short(value)}</b></div>`).join("")}</div>
    <p>${html(rangeNames[result.period])}${result.cost != null ? ` · ${amount(result.cost,true)} reported cost` : ""}
    ${result.lastAt ? ` · Last activity ${html(stamp(result.lastAt))}` : ""}</p>${gap}`;
}

function row(tool) {
  const [name, description, label] = tools[tool];
  return `<section class="detail-section tool-card">
    <div class="tool-heading"><div><h3>${name}</h3><p>${description}</p></div>
      <button class="button" type="button" data-tool="${tool}">${label}</button></div>
    <div id="result-${tool}" class="tool-result" role="status"></div>
  </section>`;
}

function key(tool) { return local.includes(tool) ? tool + "-" + period : tool; }

function update() {
  if (!$("tool-panel")) return;
  for (const tool of Object.keys(tools)) {
    const saved = snapshots.get(key(tool));
    const button = $("tool-panel").querySelector(`[data-tool="${tool}"]`);
    button.disabled = Boolean(busy);
    button.textContent = busy === tool ? "Checking…" : saved?.result ? "Refresh" : tools[tool][2];
    const box = $("result-" + tool);
    const result = saved?.result;
    box.innerHTML = (saved?.error ? `<p class="warn">${html(saved.error)}</p>` : "") + (result ?
      (result.limits ? quota(result) : history(result)) + `<small>${saved.error ? "Last successful check" : "Checked"} · ${html(stamp(result.checkedAt))}</small>` : "");
  }
  $("tool-period").disabled = Boolean(busy);
}

export function openTools(post) {
  const options = ["5h","today","7d","30d","all"].map(id =>
    `<option value="${id}">${html(rangeNames[id])}</option>`).join("");
  showDrawer("Other tools","tools",`<div id="tool-panel">
    <h2>Other tools</h2>
    <p class="tool-intro">Run a check when you need it. Results stay in this window and are separate from your Codex totals.</p>
    <div class="tool-label">Plan quota</div>
    ${row("antigravity")}
    <div class="tool-label"><label for="tool-period">Local usage</label>
      <select id="tool-period">${options}</select></div>
    ${local.map(row).join("")}
    <div class="tool-label">CLI statistics</div>
    ${row("opencode")}
    <p class="tool-intro">QuotaHawk uses the installed CLIs for Antigravity and OpenCode. Local history checks read usage counters on this computer. No other tool is polled in the background.</p>
  </div>`);
  $("tool-period").value = period;
  $("tool-period").onchange = event => { period = event.target.value; update(); };
  $("tool-panel").onclick = async event => {
    const button = event.target.closest("[data-tool]");
    if (!button || busy) return;
    const tool = button.dataset.tool;
    const cache = key(tool);
    busy = tool;
    update();
    try {
      const result = await post("/api/tools", local.includes(tool) ? {tool,range:period} : {tool});
      snapshots.set(cache, {result});
    } catch (error) {
      snapshots.set(cache, {result:snapshots.get(cache)?.result, error:error.message});
    } finally {
      busy = false;
      update();
    }
  };
  update();
}
