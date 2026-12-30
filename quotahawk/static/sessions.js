import { $, html, icon, exact, short, pct, ratio, cacheHit, contextPercent, stamp, ago, clock, ms, bucketLabel, put } from "./ui.js";
import { apiPrice, creditPrice, coverage, timeText, timer, modeLabel, costPanel, configurations } from "./costs.js";

function table(rows, sort = "recent") {
  if (!rows.length) {
    return '<div class="empty"><strong>No matching sessions</strong>Try another date or filter. Sessions appear once Codex reports token usage.</div>';
  }
  const field = sort === "uncached" ? "Excl. cache" : sort === "output" ? "Output" : "Tokens";
  const amount = r => sort === "uncached" ? r.total - r.cached : sort === "output" ? r.output : r.total;
  const body = rows.map(row => {
    const hint = coverage(row);
    const latest = `Latest: ${row.model} · ${row.lastEffort} effort · ${row.lastSpeed} speed`;
    const more = row.modelCount > 1 ? ` +${row.modelCount-1}` : "";
    const clock = row.activeMs == null ? "No reported turn times" :
      `${timeText(row.activeMs,true)} active · ${timeText(row.elapsedMs,true)} elapsed`;
    return `<tr data-session="${html(row.sid)}">
      <td class="work-col">
        <button class="session-link" title="${html(row.project)}" data-focus-key="${html(row.sid)}"
          aria-label="Open ${html(row.project)} session ${html(row.sid.slice(-8))}">${html(row.project)}</button>
        <span class="session-code">${html(row.client)} · ${html(row.sid.slice(-8))}</span>
        <span class="small-config">${modeLabel(row)}</span>
      </td>
      <td class="config-col" title="${html(latest)}"><span class="model">${html(row.model)}${more}</span>${modeLabel(row)}</td>
      <td class="active-col number" title="${html(clock)}">${timer(row.activeMs,row.running)}
        <small>${row.running ? "Running" : html(timeText(row.elapsedMs)) + " span"}</small></td>
      <td class="bill-col number" title="${html(apiPrice(row)+" · "+hint)}">${apiPrice(row,true)}
        <small class="small-credit">${creditPrice(row,true)} cr</small></td>
      <td class="credit-col number" title="${html(creditPrice(row)+" · "+hint)}">${creditPrice(row,true)}</td>
      <td class="recent-col number" title="${html(stamp(row.last))}">${html(ago(row.last))}</td>
      <td class="tokens-col number" title="${exact(amount(row))}">${short(amount(row))}<small>${exact(row.events)} events</small></td>
    </tr>`;
  }).join("");
  return `<table class="session-list"><thead><tr>
    <th class="work-col">Workspace</th><th class="config-col">Model · effort · speed</th>
    <th class="active-col number">Active time</th><th class="bill-col number">API equiv.<span class="small-credit"> / cr</span></th>
    <th class="credit-col number">Est. credits</th><th class="recent-col number">Last active</th>
    <th class="tokens-col number">${field}</th>
  </tr></thead><tbody>${body}</tbody></table>`;
}

function setOptions(id, label, rows, selected) {
  const el = $(id);
  if (selected && !rows.some(([value]) => value === selected)) rows.push([selected, selected]);
  put(el, `<option value="">${label}</option>` + rows.map(([value, title]) =>
    `<option value="${html(value)}">${html(title)}</option>`).join(""));
  el.value = selected;
}

function renderSessions(data, state) {
  const options = data.options;
  const counts = new Map();
  for (const p of options.projects) counts.set(p.name, (counts.get(p.name) || 0) + 1);
  const projects = options.projects.map(p => [p.id, counts.get(p.name) > 1 ? `${p.name} · ${p.id.slice(-5)}` : p.name]);
  setOptions("workspace-filter", "All workspaces", projects, state.project);
  setOptions("model-filter", "All models", options.models.map(m => [m,m]), state.model);
  setOptions("client-filter", "All clients", options.clients.map(c => [c,c]), state.client);
  setOptions("effort-filter", "All efforts", options.efforts.map(e => [e,e]), state.effort);
  setOptions("speed-filter", "All speeds", options.speeds.map(s => [s,s]), state.speed);
  $("sort-filter").value = state.sort;
  $("clear-filters").hidden = !["project","model","client","effort","speed","q","bucket","since"].some(key => state[key]);
  $("selected-bucket").hidden = !state.bucket && !state.since;
  $("selected-bucket").textContent = state.since ? `Quota readings · ${stamp(Number(state.since))} – ${stamp(Number(state.until))}` :
    state.bucket ? bucketLabel(state.bucket, true) : "";
  const t = data.totals;
  $("session-totals").textContent = `${timeText(t.activeMs)} active · ${apiPrice(t)} API equiv. · ${creditPrice(t)} est. credits · ${short(t.total)} tokens · ${short(t.output)} output · ${ratio(cacheHit(t))} cache hit`;
  $("session-totals").title = coverage(t);
  put($("session-table"), table(data.rows, state.sort));
  $("page-count").textContent = `${exact(data.total)} ${data.total === 1 ? "session" : "sessions"} · Page ${data.page} of ${data.pages}`;
  $("prev").disabled = data.page <= 1;
  $("next").disabled = data.page >= data.pages;
}

function timingRow(title, value) {
  return `<div class="break-row"><span>${title}</span><b>${value}</b></div>`;
}

function turnDuration(row) {
  if (row.status === "started" && row.started && Date.now()/1000 - row.last < 180) {
    return timer(Math.max(0,Date.now() - row.started*1000), true);
  }
  return ms(row.duration);
}

function turnFeed(detail, sort) {
  const turns = detail.turnRows;
  if (!turns.length) return "";
  const valueLabel = {output:"Output",apiUsd:"API est.",credits:"Credits"}[sort] || "Tokens";
  const bars = turns.map(row => {
    const at = stamp(row.first);
    const metadata = [row.status === "stopped" ? "Stopped" : "",
      row.compactions ? `${row.compactions} compaction${row.compactions === 1 ? "" : "s"}` : ""].filter(Boolean);
    if (row.status === "started") {
      metadata.push(Date.now() / 1000 - row.last < 180 ? "In progress" : "End unreported");
    }
    let value = short(sort === "output" ? row.output : row.total);
    if (sort === "apiUsd") value = apiPrice(row,true);
    if (sort === "credits") value = creditPrice(row,true);
    return `<tr data-turn="${html(row.turn)}">
      <td><button class="turn-link" aria-label="Inspect turn at ${html(at)}">${html(at)}</button>
        ${modeLabel(row)}
        ${metadata.length ? `<small>${metadata.join(" · ")}</small>` : ""}</td>
      <td class="number" title="${exact(row.events)} events · ${apiPrice(row)} API equiv. · ${creditPrice(row)} credits">${value}</td>
      <td class="number">${ratio(cacheHit(row))}</td>
      <td class="number">${ms(row.ttft)}</td>
      <td class="number">${turnDuration(row)}</td>
    </tr>`;
  }).join("");
  const pager = detail.turnPages > 1 ? `<div class="turn-pager">
    <span>Page ${detail.turnPage} of ${detail.turnPages}</span>
    <button class="button" data-turn-page="${detail.turnPage - 1}" ${detail.turnPage === 1 ? "disabled" : ""}>Previous</button>
    <button class="button" data-turn-page="${detail.turnPage + 1}" ${detail.turnPage === detail.turnPages ? "disabled" : ""}>Next</button>
  </div>` : "";
  return `<section class="detail-section" id="turn-history">
    <div class="metric-row"><h3>Turn history</h3>
      <select class="mini-select" id="turn-sort" aria-label="Sort turns">
        ${Object.entries({recent:"Most recent", total:"Most tokens", output:"Most output", duration:"Longest duration",
                           ttft:"Slowest first token", compactions:"Most compactions", apiUsd:"Highest API estimate",
                           credits:"Most Codex credits"}).map(([key,name]) =>
          `<option value="${key}" ${key === sort ? "selected" : ""}>${name}</option>`).join("")}
      </select>
    </div>
    <p>${exact(detail.meteredTurns)} metered turns · ${detail.stopped} stopped · ${detail.compactions} compactions</p>
    <table class="turns"><thead><tr>
      <th>First event</th><th class="number">${valueLabel}</th><th class="number">Cache</th>
      <th class="number" title="Time to first token">First token</th><th class="number">Duration</th>
    </tr></thead><tbody>${bars}</tbody></table>${pager}
    <p>Tokens follow your filters. Timings cover the whole turn where reported.</p>
  </section>`;
}

function historyRow(step) {
  return `<tr><td title="${html(stamp(step.ts))}">${html(clock(step.ts))}${modeLabel(step)}</td>
    ${["input","cached","output"].map(key => `<td class="number" title="${exact(step[key])}">${short(step[key])}</td>`).join("")}
    </tr>`;
}

function detailView(data, label, sort) {
  const fill = contextPercent(data);
  const footprint = fill == null ? "<p>Context size was unavailable for this request.</p>" : `
    <div class="track"><i style="width:${Math.min(100, fill)}%"></i></div>
    <p>${short(data.context)} of ${short(data.capacity)} context tokens · ${pct(fill)}</p>`;
  const timing = data.turns ?
    timingRow("Median time to first token",ms(data.ttft)) + timingRow("Median turn duration",ms(data.duration)) :
    "<p>No completed turns with timing information in this selection.</p>";
  const model = data.modelCount > 1 ? `${data.modelCount} models` : data.model;
  const started = stamp(data.startAt);
  const ended = data.running ? "now" : stamp(data.endAt);
  const limited = data.untimedTurns || data.openEnded;
  return `<h2 id="detail-title">${html(data.project)}</h2>
    <span class="session-code">${html(data.sid)}</span>
    <div class="detail-sub">
      <span class="source">${html(data.client)}</span><span class="model">${html(model)}</span> · ${html(label)}
    </div>
    <div class="session-modes">${modeLabel(data,true)}</div>
    ${configurations(data)}
    <section class="session-clock">
      <div class="clock-fields">
        <div><small>Active time</small><strong>${timer(data.activeMs,data.running)}</strong></div>
        <div><small>Elapsed span</small><strong>${timer(data.elapsedMs,data.running)}</strong></div>
      </div>
      <p>${html(started)} – ${html(ended)} · ${data.running ? "Running" : "Selected range"}</p>
      ${!limited && data.activeMs >= 1000 ? `<p>Per active hour · ${short(data.total*3600000/data.activeMs)} tokens/h · ${short(data.output*3600000/data.activeMs)} output/h</p>` : ""}
      ${limited ? '<p>Some turns lack timing records. Open turns with no recent activity end at the last observed event.</p>' : ""}
    </section>
    ${costPanel(data)}
    <div class="facts">
      <div><small>Total tokens</small><strong title="${exact(data.total)}">${short(data.total)}</strong></div>
      <div><small>Usage events</small><strong>${short(data.events)}</strong></div>
      <div><small>Cache hit</small><strong>${ratio(cacheHit(data))}</strong></div>
    </div>
    <section class="detail-section"><h3>Last request footprint</h3>${footprint}</section>
    <section class="detail-section"><h3>Turn timing</h3>${timing}</section>
    ${turnFeed(data, sort)}
    <section class="detail-section">
      <h3>Latest usage events</h3>
      <p>Showing ${data.steps.length} of ${exact(data.events)} · ${short(data.reasoning)} reasoning tokens in this selection</p>
      <table><thead><tr><th>Time</th><th class="number">Input</th><th class="number">Cached</th><th class="number">Output</th></tr></thead>
      <tbody>${data.steps.map(historyRow).join("")}</tbody></table>
    </section>`;
}

function footprintChart(data) {
  const {points, markers} = data.timeline;
  const count = data.events;
  if (!points.length) return '<p>Codex did not report context sizes for these events.</p>';
  const peak = Math.max(...points.map(pair => pair[1]));
  const cap = Math.max(100, Math.ceil(peak/10)*10);
  const x = i => count === 1 ? 200 : Number((400*i/(count - 1)).toFixed(2));
  const y = percent => Number((106 - 100*percent/cap).toFixed(2));
  const line = points.map(([index, value], i) => `${i ? "L" : "M"}${x(index)} ${y(value)}`).join(" ");
  const pageEnd = count - (data.page - 1)*data.pageSize - 1;
  const pageStart = Math.max(0,pageEnd - data.pageSize + 1);
  const start = x(pageStart), end = x(pageEnd);
  const highlight = data.pages > 1 ?
    `<rect x="${Math.min(398,start)}" y="6" width="${Math.max(2,end-start)}" height="100" fill="var(--accent)" opacity=".11"/>` : "";
  const dots = points.length < 22 ?
    points.map(([index, fraction]) => `<circle cx="${x(index)}" cy="${y(fraction)}" r="2.7" fill="var(--accent)"/>`).join("") : "";
  const lines = markers.map(i => `<path d="M${x(i)} 3v106" stroke="var(--amber)" stroke-dasharray="3 3" stroke-width="1.4"/>`).join("");
  const paged = count > data.pageSize;
  return `<div class="footprint-chart">
    <div class="quota-chart-scale"><span>${cap}%</span><span>0%</span></div>
    <div class="trace">
      <svg viewBox="0 0 400 112" preserveAspectRatio="none" role="img"
        aria-label="Peak request footprint ${pct(peak)} of context. ${markers.length} compactions.">
        <path d="M0 6h400 M0 56h400 M0 106h400" stroke="var(--line)" stroke-dasharray="4 4" fill="none"/>
        ${highlight}${lines}
        <path d="${line}" stroke="var(--accent)" vector-effect="non-scaling-stroke" stroke-width="1.7" fill="none"/>
        ${dots}
      </svg>
      ${paged ? '<button class="trace-jump" title="Go to events at this point" aria-label="Choose a point in the turn to see its events" tabindex="-1"></button>' : ""}
    </div>
    <div class="quota-chart-times"><span>First request</span><span>Latest request</span></div>
  </div>
  <div class="trace-caption"><span>${pct(peak)} peak context</span>
    <span class="marker-label">${markers.length} compaction${markers.length === 1 ? "" : "s"}</span></div>`;
}

function turnView(data, params) {
  const formatTime = timestamp => new Date(timestamp * 1000).toLocaleTimeString([], {hour12:false});
  const stepRows = data.steps.map((step,index) => {
    const position = data.events - (data.page-1)*data.pageSize - index;
    return `<tr>
      <td title="${html(stamp(step.ts))} · ${apiPrice(step)} API equiv. · ${creditPrice(step)} credits">${html(formatTime(step.ts))}${modeLabel(step)}</td>
      <td class="number" title="${exact(step.input)}">${short(step.input)}</td>
      <td class="number" title="${exact(step.cached)}">${short(step.cached)}</td>
      <td class="number" title="${exact(step.output)}">${short(step.output)}</td>
      <td class="number" title="Event ${position} · ${html(step.model)}">${ratio(contextPercent(step))}</td>
    </tr>`;
  }).join("");
  const pager = data.pages > 1 ? `<div class="turn-pager">
    <span>Page ${data.page} of ${data.pages}</span>
    <button class="button" data-event-page="${data.page-1}" ${data.page <= 1 ? "disabled" : ""}>Newer</button>
    <button class="button" data-event-page="${data.page+1}" ${data.page >= data.pages ? "disabled" : ""}>Older</button>
  </div>` : "";
  const models = data.models.join(", ");
  return `<div class="turn-toolbar">
    <button class="text-button" data-back-session>${icon("arrow")} Back to session</button>
    <a class="button" href="/export.csv?${html(params.toString())}" download>${icon("download")}Export turn</a>
  </div>
  <h2 id="detail-title">${html(stamp(data.first))}</h2>
    <div class="detail-sub"><span class="model">${html(models)}</span> · ${exact(data.events)} usage event${data.events === 1 ? "" : "s"}</div>
  <div class="session-modes">${modeLabel(data,true)}</div>
  <div class="facts">
    <div><small>Tokens</small><strong>${short(data.total)}</strong></div>
    <div><small>First token</small><strong>${ms(data.ttft)}</strong></div>
    <div><small>Duration</small><strong>${turnDuration(data)}</strong></div>
  </div>
  <section class="detail-section">
    <h3>Request footprint</h3>
    ${footprintChart(data)}
    ${data.pages > 1 ? "<p>The shaded section shows the current page. Select the chart to jump to another part of the turn.</p>" : ""}
  </section>
  ${costPanel(data)}
  <section class="detail-section">
    <h3>Token breakdown</h3>
    ${timingRow("Uncached input",exact(Math.max(0,data.input-data.cached)))}
    ${timingRow("Cached input",exact(data.cached) + " · " + ratio(cacheHit(data)))}
    ${timingRow("Output",exact(data.output))}
    ${timingRow("Reported reasoning",exact(data.reasoning))}
  </section>
  <section class="detail-section event-list">
    <h3>Usage events</h3>${pager}
    <table><thead><tr>
      <th>Time</th><th class="number">Input</th><th class="number">Cached</th>
      <th class="number">Output</th><th class="number">Context</th>
    </tr></thead><tbody>${stepRows}</tbody></table>
  </section>`;
}

export { table, renderSessions, detailView, turnView };
