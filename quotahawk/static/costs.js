import { html, exact, short, icon, spanLabel, windowName } from "./ui.js";

const numbers = new Intl.NumberFormat("en-US", {maximumFractionDigits:2});
const dollars = new Intl.NumberFormat("en-US", {style:"currency", currency:"USD"});
const tiny = new Intl.NumberFormat("en-US", {maximumFractionDigits:6});

function amount(value, usd = false, compact = false) {
  if (value == null) return "—";
  const prefix = usd ? "$" : "";
  if (compact && value >= 10000) return prefix + short(value);
  if (value > 0 && value < .01) return prefix + tiny.format(value);
  return usd ? dollars.format(value) : numbers.format(value);
}

const apiPrice = (row,compact = false) => amount(row.apiUsd, true, compact);
const creditPrice = (row,compact = false) => amount(row.credits, false, compact);

function timeText(value, precise = false) {
  if (value == null) return "—";
  if (value > 0 && value < 1000) return "<1s";
  const seconds = Math.floor(value / 1000);
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor(seconds / 60) % 60;
  const rest = seconds % 60;
  if (precise) return [hours,minutes,rest].map(n => String(n).padStart(2, "0")).join(":");
  if (hours >= 48) return `${Math.floor(hours / 24)}d ${hours % 24}h`;
  if (hours) return `${hours}h ${minutes}m`;
  return minutes ? `${minutes}m ${rest}s` : `${rest}s`;
}

function timer(value, running = false) {
  const live = running && value != null ? ` data-clock-start="${Date.now() - value}"` : "";
  return `<span class="duration-value"${live} title="${html(timeText(value,true))}">${html(timeText(value,running))}</span>`;
}

function tickClocks(doc) {
  for (const clock of doc.querySelectorAll("[data-clock-start]")) {
    const time = timeText(Math.max(0,Date.now() - Number(clock.dataset.clockStart)),true);
    clock.textContent = time;
    clock.title = time;
  }
}

function modeLabel(row, explicit = false) {
  const mixed = row.effort === "Mixed" || row.speed === "Mixed";
  const latest = mixed && row.lastEffort && row.lastSpeed;
  const effort = (latest ? row.lastEffort : row.effort) || "Unreported";
  const speed = (latest ? row.lastSpeed : row.speed) || "Unreported";
  const accent = speed === "Fast" ? "fast" : speed === "Ultrafast" ? "ultrafast" : "";
  const hint = `Reasoning effort: ${effort} · Speed setting: ${speed}`;
  return `<span class="mode-pair" title="${html(hint)}">
    ${latest ? '<small class="latest-mode">Latest</small>' : ""}
    <span class="effort">${explicit ? "<small>Effort</small> " : ""}${html(effort)}</span>
    <span class="speed ${accent}">${explicit ? "<small>Speed</small> " : ""}${accent ? icon("bolt") : ""}${html(speed)}</span>
  </span>`;
}

function coverage(row) {
  const messages = [];
  if (row.assumedCount) messages.push(`Standard rates assumed for ${exact(row.assumedCount)} events with missing or unsupported speed.`);
  if (row.apiCount < row.events) messages.push(`API prices available for ${exact(row.apiCount)} of ${exact(row.events)} events.`);
  if (row.creditCount < row.events) messages.push(`Credit rates available for ${exact(row.creditCount)} of ${exact(row.events)} events.`);
  if (row.freeCount) messages.push("Automatic safety reviews use zero Codex credits.");
  return messages.join(" ");
}

function costNotes(row, rates) {
  const note = coverage(row);
  return `<div class="rate-notes">
    ${note ? `<p class="cost-caveat">${html(note)}</p>` : ""}
      <p>API equivalent uses public USD token rates for the recorded model and speed setting. It counts cached input separately and applies long-context rates per request above 272,000 input tokens where available.</p>
    <p>Codex credits estimate the same activity at published credit rates. Included plan usage can cover this work. Actual charges depend on your plan, tools and billing route.</p>
    ${row.longCount ? `<p>${exact(row.longCount)} events used long-context API rates.</p>` : ""}
    ${row.cacheWrites ? `<p>${exact(row.cacheWrites)} reported cache-write tokens use the default 30-minute write rate where applicable.</p>` : ""}
    <p>Reference rates · ${html(rates.date)} ·
      <a href="${html(rates.api)}" target="_blank" rel="noopener">API prices</a> ·
      <a href="${html(rates.credits)}" target="_blank" rel="noopener">Codex credits</a></p>
  </div>`;
}

function quotaPoints(row) {
  if (!row?.points) return "—";
  return row.points < .01 ? "<0.01 pp" : `~${numbers.format(row.points)} pp`;
}

function quotaRows(data) {
  if (data.freeCount === data.events) return '<p>Automatic safety reviews use no included quota.</p>';
  if (!data.quotaShare?.length) return '<p>Quota share unavailable for these events.</p>';
  const entries = data.quotaShare.map(row => {
    const pool = row.pool === "codex" ? "" : ` · ${row.pool}`;
    const name = windowName("primary",row.minutes).replace(/ window$/, "") + pool;
    const share = row.points > 0 ? quotaPoints(row) : "No measured rise";
    const count = row.covered ? `${exact(row.covered)} of ${exact(row.events)} events covered` : "Waiting for comparable readings";
    return `<div class="share-row"><div><b>${html(name)}</b><small>${count}</small></div><strong>${html(share)}</strong></div>`;
  }).join("");
  const legacy = data.quotaShare.some(q => q.legacy) ? " Some older readings lack an account ID." : "";
  return `<div class="quota-shares">${entries}</div>
    <p>Percentage points (pp) sum across resets. Each half hour’s observed change is shared across local sessions by model and speed. ChatGPT and other devices can also use the allowance, so this estimate can overstate a session’s share.${legacy}</p>`;
}

function costFacts(row) {
  return `<div class="cost-pair">
    <div><small>API equivalent</small><strong title="${apiPrice(row)}">${apiPrice(row)}</strong></div>
    <div><small>Est. Codex credits</small><strong title="${creditPrice(row)}">${creditPrice(row)}</strong></div>
  </div>`;
}

function costPanel(row) {
  const incomplete = row.apiCount + row.freeCount < row.events || row.creditCount < row.events;
  const supported = row.sid && /^[0-9a-f-]{36}$/i.test(row.sid) && row.freeCount !== row.events;
  return `<section class="detail-section costs-section">
    <h3>Estimated cost</h3>
    ${costFacts(row)}
      ${row.assumedCount ? `<p class="cost-caveat">Standard pricing used for ${exact(row.assumedCount)} events with missing or unsupported speed.</p>` : ""}
      ${incomplete ? '<p class="cost-caveat">Partial estimate. Some events have no listed price.</p>' : ""}
    <details class="rate-details" data-keep="pricing">
        <summary>Pricing assumptions and coverage</summary>
      ${costNotes(row,row.rateCard)}
    </details>
    ${supported ? `<div class="provider-check">
      <button class="text-button" id="check-session" title="Ask your signed-in Codex CLI for its estimate across this entire thread">${icon("refresh")}Check whole session with Codex</button>
      <p id="provider-result" role="status"></p>
    </div>` : ""}
    <h3 class="quota-label">Estimated quota share</h3>${quotaRows(row)}
  </section>`;
}

function priceGuide(report) {
  return `<h2>Time and cost</h2>
    <p class="detail-sub">${report.period.rolling ? "Last 5 hours" : html(spanLabel(report.period.first,report.period.last))}</p>
    <section class="detail-section guide-costs">
      ${costFacts(report.totals)}
      ${costNotes(report.totals,report.rateCard)}
    </section>
    <section class="detail-section">
      <h3>Active time · ${html(timeText(report.totals.activeMs))}</h3>
      <p>Active time merges overlapping turns and includes time on tools. Elapsed time spans the first to last activity, including gaps. Timings cover matching turns within the dates you selected.</p>
      <p>Open a session to see its effort, selected speed, turn timings and share of observed quota changes.</p>
    </section>`;
}

function configurations(data) {
  if (!data.configurations || data.configurations.length < 2) return "";
  const rows = data.configurations.map(row => `
    <tr><td><span class="model">${html(row.model)}</span>${modeLabel(row)}</td>
      <td class="number">${short(row.total)}</td>
      <td class="number" title="${apiPrice(row)}">${apiPrice(row,true)}</td>
      <td class="number" title="${creditPrice(row)}">${creditPrice(row,true)}</td></tr>`).join("");
  return `<details class="configuration-list" data-keep="modes">
    <summary>${data.configurations.length} model, effort and speed combinations</summary>
    <table><thead><tr><th>Configuration</th><th class="number">Tokens</th><th class="number">API est.</th><th class="number">Credits</th></tr></thead><tbody>${rows}</tbody></table>
  </details>`;
}

export { amount, apiPrice, creditPrice, quotaPoints, timeText, timer, tickClocks, coverage, modeLabel, priceGuide, costPanel, configurations };
