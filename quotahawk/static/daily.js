import { $, exact, html, icon, localDay, short, showDrawer, stamp } from "./ui.js";

const dayLabel = iso => localDay(iso).toLocaleDateString(undefined, {month:"short", day:"numeric"});
const count = value => value == null ? "—" : short(value);
const points = value => value == null ? "—" : `${exact(value)} pp`;

function breakdown(day, official, utc) {
  const native = official?.days[day.date];
  const clock = ts => new Date(ts*1000).toLocaleTimeString([], {
    hour:"2-digit",minute:"2-digit", timeZone: utc ? "UTC" : undefined
  });
  const source = native == null ? (official ? "No date reported" : "Not checked") : exact(native);
  const observation = day.points == null ? "Not enough comparable weekly readings." :
    `${exact(day.readings)} readings · ${clock(day.firstAt)} – ${clock(day.lastAt)}${utc ? " UTC" : ""}`;
  const cycles = day.points == null ? "" : day.segments.map(segment =>
    `<div class="day-segment"><span>${segment.at ? `After refill · ${html(clock(segment.at))}` : "Starting interval"}</span>
       <span>${exact(segment.from)}% → ${exact(segment.to)}%</span>
       <b>${points(Number((segment.to-segment.from).toFixed(4)))}</b></div>`).join("");
  return `<div class="day-breakdown">
    <div class="day-heading"><b>${html(day.date)}</b><span>Week used <strong>${points(day.points)}</strong></span></div>
    ${cycles}
    <p>${html(observation)}</p>
    <div class="day-exact"><span>Local tokens<b>${exact(day.tokens)}</b></span>
      <span>Codex tokens<b>${source}</b></span></div>
    <p>Local excluding cache · ${exact(day.uncached)} &nbsp; Output · ${exact(day.output)}</p>
  </div>`;
}

export async function openDaily(api, post, sample) {
  showDrawer("Usage history","calendar",`<section id="daily-panel">
    <h2>Daily consumption</h2>
    <div class="day-controls"><div class="segmented mini" role="group" aria-label="Group local activity by">
      <button data-zone="local" aria-pressed="true">Local time</button>
      <button data-zone="utc" aria-pressed="false">UTC</button>
    </div>
    ${sample ? "" : '<button id="fetch-days" class="text-button">'+icon("refresh")+'Check Codex totals</button>'}</div>
    <p id="account-days" role="status"></p>
    <div id="day-summary"></div>
    <div id="day-list" aria-live="polite"></div>
    <section class="detail-section"><h3>How to read these numbers</h3>
      <p><b>Week used</b> adds observed rises in your weekly allowance meter. Each point (pp) is one percentage point of that allowance. A refill starts a new interval. The sum can exceed 100 pp. Gaps in readings can miss usage.</p>
      <p><b>Local</b> counts metered tokens in this Codex folder, including cached input. Switch the day boundary above to compare local time with UTC.</p>
      <p><b>Codex</b> shows the signed-in account’s own dated totals. Dates stay as supplied. Reporting delays, other devices and different counting rules can produce differences. A dash means no reading.</p>
    </section>
  </section>`);
  const panel = $("daily-panel");
  const button = $("fetch-days");
  const message = $("account-days");
  let history, official, selected, zone = "local", sequence = 0;
  const current = () => $("drawer").open && $("daily-panel") === panel;

  function render() {
    if (!current() || !history) return;
    const day = history.days.find(d=>d.date===selected) || history.days[0];
    selected = day.date;
    $("day-summary").innerHTML = breakdown(day,official,zone==="utc");
    const rows = history.days.map(d => `<button data-date="${d.date}" class="day-grid day-button" aria-pressed="${d.date===selected}">
      <span>${html(dayLabel(d.date))}${d.refills ? '<small title="A reset or refill occurred"> ↻</small>' : ""}</span>
      <span>${points(d.points)}</span><span>${count(d.tokens)}</span><span>${count(official?.days[d.date])}</span></button>`);
    $("day-list").innerHTML = `<div class="day-grid day-columns"><span>Date</span><span>Week used</span><span>Local</span><span>Codex</span></div>` + rows.join("");
  }

  async function load() {
    const seq = ++sequence;
    const target = zone;
    history = null;
    $("day-summary").innerHTML = "";
    $("day-list").textContent = "Reading local history…";
    try {
      const data = await api("/api/daily?zone="+target);
      if (!current() || seq !== sequence) return;
      history = data;
      render();
    } catch (error) {
      if (current() && seq === sequence) $("day-list").textContent = error.message;
    }
  }

  message.textContent = sample ? "Sample data · Live checks are disabled." :
    "Check Codex totals to fetch account token counts for comparison. No daily quota percentage is supplied.";
  if (button) button.onclick = async () => {
    button.disabled = true;
    message.textContent = "Reading daily token counts from Codex…";
    try {
      const data = await post("/api/account/daily");
      if (!current()) return;
      official = data;
      message.textContent = `Latest Codex date · ${data.latest} · Checked ${stamp(data.checkedAt)}`;
      button.lastChild.textContent = "Refresh Codex totals";
      await load();
    } catch (error) {
      message.textContent = error.message + (official ? " Showing the last successful check." : "");
    } finally {
      button.disabled = false;
    }
  };
  panel.onclick = event => {
    const target = event.target.closest("button");
    if (target?.dataset.zone && (zone !== target.dataset.zone || !history)) {
      zone = target.dataset.zone;
      selected = null;
      for (const item of panel.querySelectorAll("[data-zone]")) item.setAttribute("aria-pressed",item===target);
      load();
    } else if (target?.dataset.date) {
      selected = target.dataset.date;
      render();
      panel.querySelector('[data-date="'+selected+'"]')?.focus({preventScroll:true});
      $("drawer").scrollTop = 0;
    }
  };
  await load();
}
