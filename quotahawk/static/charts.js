import { $, html, exact, short, pct, ratio, cacheHit, bucketLabel, groupNames, icon, localDay,
  localISO, formatDay, spanLabel, put, setPressed, ms, stamp } from "./ui.js";
import { apiPrice, creditPrice, timeText, coverage } from "./costs.js";

const parts = ["Uncached input", "Cached input", "Output"];
const colors = ["var(--input)", "var(--cached)", "var(--output)"];
const swatch = i => `<i class="swatch" style="--swatch:${colors[i]}"></i>`;
const fresh = row => Math.max(0, row.total - row.cached);
const metricParts = {total: [0, 1, 2], fresh: [0, 2], output: [2], api: [], credits: []};
const costMetrics = {api:"API equivalent (USD)", credits:"Estimated Codex credits"};

function breakdown(row) {
  return [Math.max(0, row.input - row.cached), Math.min(row.input, row.cached), row.output];
}

function tokenBands(row) {
  const values = breakdown(row);
  const sum = values.reduce((a,b) => a + b, 0);
  const bands = values.map((v,i) => v ? `<i style="flex:${v};background:${colors[i]}"></i>` : "");
  return `<div class="stack" aria-hidden="true">${sum ? bands.join("") : ""}</div>`;
}

function change(current, previous, asPoints = false) {
  if (current == null || previous == null || (!asPoints && !previous)) return "";
  const delta = asPoints ? current - previous : 100 * (current - previous) / previous;
  const rounded = Number(delta.toFixed(1));
  const sign = rounded > 0 ? "+" : "";
  const amount = exact(rounded);
  const hint = asPoints ? ' title="Percentage-point change"' : "";
  return `<span class="change"${hint}>${sign}${amount}${asPoints ? " pp" : "%"}</span>`;
}

function renderVolume(report, label) {
  const t = report.totals;
  const before = report.period.previous;
  const values = breakdown(t);
  const comparison = before ? change(t.total, before.total) : "";
  const comparisonTitle = report.period.rolling ? "Compared with the previous five hours" :
    before ? `Compared with ${spanLabel(before.first, before.last)}${before.partial ? " through this time" : ""}` : "";
  $("volume-period").textContent = "Local · " + label;
  put($("volume"), `
    <div class="total-line">
      <strong class="big-number" title="${exact(t.total)} tokens">${short(t.total)}</strong>
      <span class="number-label">total tokens</span>
      ${comparison ? `<button class="compare-link" title="${html(comparisonTitle)}" data-compare>${comparison}</button>` : ""}
    </div>
    ${tokenBands(t)}
    <div class="break-list">${parts.map((part,i) => `
      <div class="break-row">
        <span>${swatch(i)}${part}</span>
        <b title="${exact(values[i])}">${short(values[i])}</b>
      </div>`).join("")}
    </div>
    <div class="volume-foot">
      <span><b>${ratio(cacheHit(t))}</b>Cache hit</span>
      <span><b>${exact(t.sessions)}</b>Sessions</span>
      <span><b>${short(t.events)}</b>Usage events</span>
      <span title="Overlapping turns counted once"><b>${html(timeText(t.activeMs))}</b>Active time</span>
      <span title="${html(apiPrice(t) + ' · ' + coverage(t))}"><b>${apiPrice(t,true)}</b>API equivalent${t.assumedCount ? " *" : ""}</span>
      <span title="${html(creditPrice(t) + ' · ' + coverage(t))}"><b>${creditPrice(t,true)}</b>Est. credits${t.assumedCount ? " *" : ""}</span>
    </div>
    ${t.assumedCount || t.apiCount + t.freeCount < t.events || t.creditCount < t.events ? `
      <button class="estimate-hint text-button" data-price-guide>${t.assumedCount ? "* Standard rates assumed for " + exact(t.assumedCount) + " events" : "Partial pricing coverage"} ${icon("right")}</button>` : ""}`);
}

function metricValue(row, metric) {
  if (metric === "api") return row.apiUsd ?? 0;
  if (metric === "credits") return row.credits ?? 0;
  if (metric === "output") return row.output;
  return metric === "fresh" ? fresh(row) : row.total;
}

function metricText(row, metric, compact = false) {
  if (metric === "api") return apiPrice(row, compact);
  if (metric === "credits") return creditPrice(row,compact) + " cr";
  const tokens = metricValue(row,metric);
  return compact ? short(tokens) : exact(tokens) + " tokens";
}

function renderChart(series, metric) {
  setPressed("metrics", "metric", metric);
  const cost = costMetrics[metric];
  $("activity-title").textContent = cost ? "Estimated cost" : "Token activity";
  const max = Math.max(0, ...series.map(row => metricValue(row, metric)));
  if (!max) {
    const hasEvents = series.some(row => row.events > 0);
    const empty = cost && hasEvents ? "No priced usage for this selection" : "No activity for this selection";
    put($("activity"), `<div class="empty"><strong>${empty}</strong>Choose another metric or a longer date range.</div>`);
    return;
  }
  const power = 10 ** Math.floor(Math.log10(max));
  const top = Math.ceil(max / power * 2) / 2 * power;
  const keys = metricParts[metric];
  const plotWidth = Math.max(180, $("activity").clientWidth - 80);
  const step = Math.max(1, Math.ceil(series.length * 48 / plotWidth));
  const positions = new Set([series.length - 1]);
  for (let i = 0; i < series.length - step; i += step) positions.add(i);
  const bars = series.map(row => {
    const visible = metricValue(row, metric);
    const values = breakdown(row);
    const message = `${bucketLabel(row.bucket, true)} · ${metricText(row,metric)}`;
    const segments = cost && visible ? [`<i style="flex:1;background:${metric === "api" ? colors[2] : colors[0]}"></i>`] :
      keys.filter(i => values[i] > 0).map(i => `<i style="flex:${values[i]};background:${colors[i]}"></i>`);
    return `<button class="bucket" data-bucket="${html(row.bucket)}" data-focus-key="${html(row.bucket)}"
      aria-label="${html(message)}. Show sessions." ${!visible ? 'aria-disabled="true"' : ""}>
      <span class="bars" style="height:${100 * visible / top}%">${segments.join("")}</span>
    </button>`;
  }).join("");
  const axis = series.map((row,i) => {
    const percent = (i + .5) * 100 / series.length;
    return positions.has(i) ? `<span style="left:${percent}%">${html(bucketLabel(row.bucket))}</span>` : "";
  }).join("");
  const yLabels = [top, top * 2 / 3, top / 3, 0].map(x => `<span>${metric === "api" ? "$" : ""}${short(x)}</span>`).join("");
  const interval = series[0]?.bucket.startsWith("q") ? "15 min" :
    series[0]?.bucket.length === 13 ? "Hourly" : series[0]?.bucket.length === 7 ? "Monthly" : "Daily";
  put($("activity"), `
    <div class="chart-wrap">
      <div class="chart-frame">
        <div class="y-axis">${yLabels}</div><div class="plot">${bars}</div>
        <div class="chart-tip" id="chart-tip" hidden></div>
      </div>
      <div class="x-axis">${axis}</div>
      <div class="chart-bottom">
        <div class="legend">${cost ? `<span>${swatch(metric === "api" ? 2 : 0)}${cost}</span>` : keys.map(i => `<span>${swatch(i)}${parts[i]}</span>`).join("")}</div>
        <span class="quiet">${interval}</span>
      </div>
    </div>`);
}

function chartHint(button, series, metric) {
  const tip = $("chart-tip");
  if (!tip) return;
  const row = series.find(r => r.bucket === button?.dataset.bucket);
  if (!row) {
    tip.hidden = true;
    return;
  }
  const counts = breakdown(row);
  const keys = metricParts[metric];
  tip.innerHTML = `<strong>${html(bucketLabel(row.bucket, true))}</strong>
    <div class="tip-total">${metricText(row,metric)}</div>
    ${costMetrics[metric] ? `<div class="tip-entry">Total tokens<b>${short(row.total)}</b></div>
      <div class="tip-entry">Est. API<b>${apiPrice(row)}</b></div>
      <div class="tip-entry">Est. credits<b>${creditPrice(row)}</b></div>` : ""}
    ${keys.map(i => `
      <div class="tip-entry">${swatch(i)}${parts[i]}<b>${short(counts[i])}</b></div>`).join("")}
    <div class="tip-summary">${exact(row.events)} events · ${ratio(cacheHit(row))} cache hit</div>`;
  tip.hidden = false;
  const rect = button.getBoundingClientRect();
  const frame = tip.parentElement.getBoundingClientRect();
  const start = rect.x - frame.x;
  const left = start > frame.width * .52 ? start - tip.offsetWidth - 8 : start + rect.width + 8;
  tip.style.left = Math.max(0, Math.min(left, frame.width - tip.offsetWidth)) + "px";
}

function names(rows) {
  const counts = new Map();
  for (const r of rows) counts.set(r.name, (counts.get(r.name) || 0) + 1);
  return row => counts.get(row.name) > 1 ? `${row.name} · ${row.id.slice(-5)}` : row.name;
}

function renderRankings(report, group, metric) {
  const values = report.groups[group];
  const display = names(values);
  const rows = values.slice().sort((a,b) => metricValue(b,metric) - metricValue(a,metric)).slice(0,5);
  const highest = rows.length ? metricValue(rows[0], metric) : 0;
  if (!highest) {
    put($("projects"), '<div class="empty">No matching activity.</div>');
    return;
  }
  const total = metricValue(report.totals, metric);
  put($("projects"), `<div class="workspace-list">${rows.filter(r => metricValue(r,metric)).map((row,i) => {
    const value = metricValue(row,metric);
    const message = `${display(row)} · ${metricText(row,metric)} · ${pct(100 * value / total)}`;
    return `<button class="project-row" data-dimension="${group}" data-id="${html(row.id)}"
        data-focus-key="${html(row.id)}" title="${html(message)}">
        <span class="project-label"><span>${html(display(row))}</span><b>${metricText(row,metric,true)}</b></span>
        <span class="project-bar"><i style="width:${value / highest * 100}%;--opacity:${1 - i * .13}"></i></span>
      </button>`;
  }).join("")}</div>`);
}

function renderComparison(report) {
  const t = report.totals;
  const previous = report.period.previous;
  const metrics = [
    ["Total tokens", row => row.total],
    ["Excluding cached input", fresh],
    ["Output tokens", row => row.output],
    ["Input cache hit", cacheHit]
  ];
  $("comparison-caption").textContent = report.period.rolling ? "vs previous 5 hours" : previous ?
    `vs ${spanLabel(previous.first, previous.last)}${previous.partial ? " through this time" : ""}` : "All recorded history";
  $("comparison").previousElementSibling.querySelector("h2").innerHTML =
    icon("trend") + (previous ? "Period comparison" : "All-time totals");
  put($("comparison"), metrics.map(([name, read],i) => {
    const value = read(t);
    const prior = previous ? read(previous) : null;
    const format = i === 3 ? ratio : short;
    const comparison = previous ? change(value, prior, i === 3) : "";
    return `<div class="compare-cell">
      <span>${name}</span>
      <div><strong title="${value == null ? "" : exact(value)}">${format(value)}</strong>${comparison}</div>
      ${previous ? `<small>Previously ${format(prior)}</small>` : ""}
    </div>`;
  }).join(""));
}

function renderCalendar(data, period) {
  const values = new Map(data.days.map(row => [row.day, row]));
  const volumes = data.days.map(row => row.total).sort((a,b) => a-b);
  const first = localDay(data.first);
  let months = "", cells = "", lastMonth = -1;
  let streak = 0, longest = 0;
  const focus = document.activeElement?.dataset.day;
  const focusDay = focus || (period.last >= data.first && period.last <= data.last ? period.last : data.last);
  for (let i = 0; i < 53 * 7; i++) {
    const day = new Date(first);
    day.setDate(first.getDate() + i);
    const iso = localISO(day);
    if (iso > data.last) break;
    const week = Math.floor(i / 7);
    if (i % 7 === 0 && lastMonth !== day.getMonth()) {
      if (week || day.getDate() <= 12) {
        const name = day.toLocaleDateString(undefined, {month:"short"});
        months += `<span style="grid-column:${Math.min(week + 1,52)}">${html(name)}</span>`;
      }
      lastMonth = day.getMonth();
    }
    const v = values.get(iso);
    streak = v ? streak + 1 : 0;
    longest = Math.max(longest, streak);
    let intensity = 0;
    if (v) {
      intensity = 1;
      while (intensity < 5 && v.total > volumes[Math.floor(volumes.length * intensity / 5)]) intensity++;
    }
    const title = `${formatDay(iso,true)} · ${exact(v?.total || 0)} tokens`;
    const selected = iso >= period.first && iso <= period.last;
    cells += `<button data-day="${iso}" data-focus-key="${iso}" data-level="${intensity}"
      class="day${selected ? " selected" : ""}" tabindex="${iso === focusDay ? 0 : -1}"
      aria-label="${html(title)}" aria-pressed="${selected}"></button>`;
  }
  $("calendar-caption").textContent = `${data.days.length} active days · Longest streak ${longest}d`;
  const container = $("calendar");
  const previousScroll = container.querySelector(".calendar-scroll");
  const rightGap = previousScroll && !container.dataset.showRecent ?
    previousScroll.scrollWidth - previousScroll.scrollLeft - previousScroll.clientWidth : 0;
  delete container.dataset.showRecent;
  put(container, `
    <div class="calendar-scroll">
      <div class="calendar-layout">
        <div class="months">${months}</div>
        <div class="weekdays"><span>Mon</span><span>Wed</span><span>Fri</span><span>Sun</span></div>
        <div class="days" role="group" aria-label="Daily usage. Use arrow keys to move, Enter to inspect a day.">${cells}</div>
      </div>
    </div>
    <div class="calendar-bottom">
      <span id="calendar-info">${html(spanLabel(data.first, data.last))}</span>
      <span class="intensity">Less ${[0,1,2,3,4,5].map(level => `<i data-level="${level}"></i>`).join("")} More</span>
    </div>`);
  const scroll = container.querySelector(".calendar-scroll");
  scroll.scrollLeft = scroll.scrollWidth - scroll.clientWidth - Math.max(0, rightGap);
}

function calendarHint(button, calendar) {
  if (!calendar || !$("calendar-info")) return;
  if (!button) {
    $("calendar-info").textContent = spanLabel(calendar.first, calendar.last);
    return;
  }
  const iso = button.dataset.day;
  const row = calendar.days.find(r => r.day === iso);
  $("calendar-info").textContent = `${formatDay(iso, true)} · ${exact(row?.total || 0)} tokens · ${exact(row?.sessions || 0)} sessions`;
}

function moveDay(event) {
  const steps = {ArrowRight:7, ArrowLeft:-7, ArrowUp:-1, ArrowDown:1};
  if (!Object.hasOwn(steps,event.key) || !event.target.matches(".day")) return;
  event.preventDefault();
  const days = Array.from($("calendar").querySelectorAll(".day"));
  const next = days[days.indexOf(event.target) + steps[event.key]];
  if (next) {
    event.target.tabIndex = -1;
    next.tabIndex = 0;
    next.focus();
  }
}

function timingRow(row, display) {
  const worst = row.slowest;
  const description = worst.wait == null ? "Longest turn" : "Slowest first token";
  const duration = ms(worst.wait ?? worst.duration);
  return `<tr data-slow-id="${html(worst.id)}" data-slow-turn="${html(worst.turn)}">
    <td class="col-name">
      <button class="session-link" data-focus-key="${html(row.id)}" title="${html(display(row))}">${html(display(row))}</button>
      <small title="${html(stamp(worst.ts))}">${description} · ${duration} ${icon("right")}</small>
    </td>
    <td class="col-count number" title="${exact(row.timed)} first-token measurements">${exact(row.count)}</td>
    <td class="col-first number">${ms(row.first)}</td>
    <td class="col-tail number">${ms(row.tail)}</td>
    <td class="col-duration number">${ms(row.duration)}</td>
    <td class="col-rate number" title="Median output tokens per minute of elapsed turn time">${row.outputRate == null ? "—" : short(row.outputRate)}</td>
  </tr>`;
}

function renderAnalysis(report, group, sort, timings = null) {
  setPressed("dimensions","group",group);
  const rows = (timings || report.groups)[group].slice();
  if (!rows.length) {
    const label = timings ? "No completed turns with timing records" : "No metered sessions";
    put($("analysis-table"), `<div class="empty">${label} in this selection. Choose another date range.</div>`);
    return;
  }
  const costs = $("analysis-mode").value === "cost";
  const fields = costs ? [
    ["name", groupNames[group], row => row.name],
    ["api", "API equiv.", row => row.apiUsd],
    ["credits", "Est. credits", row => row.credits],
    ["total", "Tokens", row => row.total],
    ["output", "Output", row => row.output],
    ["sessions", "Sessions", row => row.sessions]
  ] : timings ? [
    ["name", groupNames[group], row => row.name],
    ["count", "Turns", row => row.count],
    ["first", "First token", row => row.first],
    ["tail", "P90 wait", row => row.tail],
    ["duration", "Duration", row => row.duration],
    ["rate", "Output / min", row => row.outputRate]
  ] : [
    ["name", groupNames[group], row => row.name],
    ["total", "Tokens", row => row.total],
    ["fresh", "Excl. cache", fresh],
    ["output", "Output", row => row.output],
    ["cache", "Cache hit", cacheHit],
    ["sessions", "Sessions", row => row.sessions]
  ];
  const display = names(rows);
  const read = (fields.find(field => field[0] === sort.key) || fields[1])[2];
  rows.sort((a, b) => {
    const left = read(a), right = read(b);
    if (left == null || right == null) return Number(left == null) - Number(right == null);
    const order = typeof left === "string" ? left.localeCompare(right) : left - right;
    return sort.ascending ? order : -order;
  });
  const headers = fields.map(([key, label]) => {
    const sorted = sort.key === key;
    const aria = sorted ? `aria-sort="${sort.ascending ? "ascending" : "descending"}"` : "";
    const symbol = sorted ? (sort.ascending ? " ↑" : " ↓") : "";
    return `<th class="col-${key}" ${aria}><button data-order="${key}" data-focus-key="sort-${key}">${label}${symbol}</button></th>`;
  }).join("");
  const body = rows.map(row => timings ? timingRow(row,display) : costs ? `
    <tr data-dimension="${group}" data-id="${html(row.id)}" data-cost-sort="${sort.key === "credits" ? "credits" : "api"}">
      <td class="col-name"><button class="session-link" data-focus-key="${html(row.id)}">${html(display(row))}</button>
        <span class="project-bar"><i style="width:${report.totals.apiUsd ? (row.apiUsd || 0) / report.totals.apiUsd * 100 : 0}%"></i></span></td>
      <td class="col-api number" title="${html(coverage(row))}">${apiPrice(row)}</td>
      <td class="col-credits number" title="${html(coverage(row))}">${creditPrice(row)}</td>
      <td class="col-total number">${short(row.total)}</td>
      <td class="col-output number">${short(row.output)}</td>
      <td class="col-sessions number">${exact(row.sessions)}</td>
    </tr>` : `
    <tr data-dimension="${group}" data-id="${html(row.id)}">
      <td class="col-name"><button class="session-link" data-focus-key="${html(row.id)}" title="${html(display(row))}">${html(display(row))}</button>
        <span class="project-bar"><i style="width:${100 * row.total / report.totals.total}%"></i></span></td>
      <td class="col-total number" title="${exact(row.total)}">${short(row.total)}</td>
      <td class="col-fresh number" title="${exact(fresh(row))}">${short(fresh(row))}</td>
      <td class="col-output number" title="${exact(row.output)}">${short(row.output)}</td>
      <td class="col-cache number">${ratio(cacheHit(row))}</td>
      <td class="col-sessions number">${exact(row.sessions)}</td>
    </tr>`).join("");
  const note = timings ? `<p class="timing-note">Turn duration and output per minute include tool time. P90 appears after 10 readings. In 90% of measured turns the first token arrived within that time. Select a row to inspect its slowest turn.</p>` : "";
  const priceNote = costs ? `<div class="cost-note">Public rate estimates · ${html(report.rateCard.date)}
    <span>${html(coverage(report.totals))}</span><button class="text-button" data-price-guide>How this is calculated ${icon("right")}</button></div>` : "";
  put($("analysis-table"), `<table class="rank-table ${costs ? "cost-ranks" : ""}"><thead><tr>${headers}</tr></thead><tbody>${body}</tbody></table>${note}${priceNote}`);
}

export { renderVolume, renderChart, chartHint, renderRankings, renderComparison, renderCalendar, calendarHint, moveDay, renderAnalysis };
