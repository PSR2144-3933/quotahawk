import { $, html, icon, short, exact, pct, duration, stamp, ago, windowName, contextPercent, put } from "./ui.js";
import { apiPrice, creditPrice, modeLabel, timer, quotaPoints } from "./costs.js";

const ink = remaining => remaining <= 10 ? "var(--red)" : remaining <= 25 ? "var(--amber)" : "var(--accent)";
const isExpired = window => window.expired || (window.resets != null && window.resets <= Date.now() / 1000);
const observed = pool => `${pool.source === "account" ? "Account snapshot" : "Session snapshot"} · ${ago(pool.ts)}`;

function dial(left, caption) {
  const coord = (r, deg) => { const rad = deg * Math.PI / 180; return `${(108 + r * Math.cos(rad)).toFixed(2)} ${(100 + r * Math.sin(rad)).toFixed(2)}`; };
  let track = "", filled = "", ticks = "";
  const segments = 54;
  for (let i = 0; i < segments; i++) {
    const a = 145 + 250 * i / segments, size = 250 / segments - 1.28;
    const arc = (end) => `M${coord(79,a)}A79 79 0 0 1 ${coord(79,end)}`;
    track += arc(a + size);
    const fraction = Math.max(0, Math.min(1, (left ?? 0) * segments / 100 - i));
    if (fraction > 0) filled += arc(a + size * fraction);
  }
  for (let i = 0; i <= 25; i++) ticks += `M${coord(90,145 + i * 10)}L${coord(i % 5 === 0 ? 97 : 93,145 + i * 10)}`;
  const color = left == null ? "var(--quiet)" : ink(left);
  return `<div class="dial"><svg viewBox="0 0 216 157" aria-hidden="true"><path d="${ticks}" fill="none" stroke="var(--quiet)" stroke-width=".8"/><path d="${track}" fill="none" stroke="var(--line)" stroke-width="10"/><path d="${filled}" fill="none" stroke="${color}" stroke-width="10"/></svg>
    <div class="dial-value"><strong>${left == null ? "—" : `${Number(left.toFixed(1))}<span>%</span>`}</strong><small>remaining</small></div><div class="dial-caption">${html(caption)}</div></div>`;
}
function windows(pool) {
  return Object.entries(pool?.windows || {}).sort((a,b) => (a[1].minutes ?? Infinity) - (b[1].minutes ?? Infinity));
}
function tightest(pool) {
  return windows(pool).filter(([,w]) => !isExpired(w)).sort((a,b) => b[1].used-a[1].used)[0];
}
function windowRow([slot,w]) {
  const left = 100 - w.used, expired = isExpired(w);
  const when = expired ? "Reset passed · awaiting snapshot" : w.resets ? "Resets in " + duration(w.resets - Date.now()/1000) : "Reset time unavailable";
  return `<div class="window"><div class="window-label"><span>${html(windowName(slot,w.minutes))}</span><strong>${expired ? "Unknown" : pct(left)+" left"}</strong></div>
    <div class="track"><i style="width:${expired ? 0 : left}%;background:${ink(left)}"></i></div><div class="window-meta" title="${w.resets ? html(stamp(w.resets)) : ""}"><span>${html(when)}</span>${w.resets && !expired ? `<time datetime="${new Date(w.resets*1000).toISOString()}">${html(stamp(w.resets))}</time>` : ""}</div></div>`;
}

function currentPace(pool, window, basis = "auto") {
  const now = Date.now() / 1000;
  let forecast = window.forecast;
  if (!forecast || isExpired(window) || pool.stale || now - pool.ts > 1200) return null;
  if (forecast.mode !== "trend" && (basis === "trend" || now >= forecast.validUntil)) {
    forecast = forecast.trend;
  } else if (basis === "recent" && forecast.measured) {
    forecast = forecast.measured;
  }
  return forecast?.emptyAt > now ? forecast : null;
}

function sampleSpan(seconds) {
  return seconds < 60 ? seconds + "s" : duration(seconds);
}

const paceLabels = {burst:"Recent burst", active:"Active pace", trend:"Longer trend"};

function tokenRate(rate, factor = 1) {
  if (rate?.tokensPerHour == null) return "";
  const total = rate.tokensPerHour * factor;
  const output = rate.outputPerHour * factor;
  const hint = `${exact(Math.round(total))} local tokens/h, including cache reads · ${exact(Math.round(output))} output tokens/h`;
  return `<b class="token-rate" title="${html(hint)}">${short(total)} tokens/h</b>`;
}

function ratePair(rate, factor = 1) {
  const local = tokenRate(rate,factor);
  return `${rateLabel(rate.perHour * factor)}/h${local ? " · " + local : ""}`;
}

function paceWindow(pool) {
  const measured = windows(pool).filter(([, w]) => currentPace(pool, w));
  const risks = measured.filter(([, w]) => currentPace(pool,w).emptyAt < w.resets);
  risks.sort((a,b) => currentPace(pool,a[1]).emptyAt - currentPace(pool,b[1]).emptyAt);
  const tight = tightest(pool);
  if (tight?.[1].used >= 100) return tight;
  return risks[0] || measured.find(([, w]) => currentPace(pool,w).mode !== "trend") ||
    measured.find(([slot]) => slot === tight?.[0]) || measured[0] || tight;
}

function weeklyOnly(pool) {
  const rows = windows(pool);
  return rows.length === 1 && rows[0][1].minutes === 10080;
}

function proLabel(pool) {
  const plan = pool?.plan?.toLowerCase();
  return plan === "promax" ? "Pro 500" : plan === "prolite" ? "Pro 100" : plan === "pro" ? "Pro 200" : "";
}

function proWeekly(pool) {
  return weeklyOnly(pool) && pool.pool === "codex" && Boolean(proLabel(pool));
}

function recentLocalUsage(bins) {
  if (!bins?.length) return "";
  const total = bins.reduce((sum, value) => sum + value, 0);
  const max = Math.max(1,...bins);
  const bars = bins.map(value => `<i style="height:${Math.max(6,value*100/max)}%"${value ? "" : ' class="idle"'}></i>`).join("");
  return `<button class="local-activity" data-five-hours data-focus-key="five-hours"
      title="${exact(total)} local Codex tokens over the last 5 hours. View 15-minute activity.">
    <span>Last 5h · Local</span><span class="local-bars" aria-hidden="true">${bars}</span>
    <b>${short(total)} tokens</b>${icon("right")}
  </button>`;
}

function renderQuota(pools, pool, recent, today) {
  put($("pool"), pools.map(p => `<option value="${html(p.pool)}">${html(p.name)}</option>`).join(""));
  $("pool").value = pool?.pool || "";
  $("pool").hidden = pools.length < 2;
  if (!pool) {
    put($("quota"), `<div class="no-quota">
      ${dial(null,"Quota window")}
      <div class="empty"><strong>Waiting for quota data</strong>Run a Codex turn or check your account for a fresh snapshot.</div>
    </div>`);
    return;
  }
  const first = tightest(pool);
  const left = first ? 100 - first[1].used : null;
  const rows = windows(pool);
  const focus = paceWindow(pool);
  const forecast = focus && currentPace(pool, focus[1]);
  const caption = first ? windowName(first[0], first[1].minutes) : rows.length ? "Awaiting snapshot" : "Spend allowance";
  const allowance = pool.spend ? `<div class="budget">Spend <strong>${html(pool.spend.used)} / ${html(pool.spend.limit)} ${html(pool.spend.unit)}</strong></div>` : "";
  let note = "";
  if (pool.stale && first) {
    note = `<div class="forecast warn">${icon("history")}Last recorded values · Check account to refresh.</div>`;
  } else if (left === 0) {
    note = `<div class="forecast depleted">${icon("gauge")}${html(caption)} depleted · 0% remaining</div>`;
  } else if (pool.allowed === false) {
    note = `<div class="forecast warn">${icon("gauge")}Codex reports that included usage is unavailable.</div>`;
  } else if (forecast) {
    const [slot, w] = focus;
    const name = windowName(slot, w.minutes);
    const atRisk = forecast.emptyAt < w.resets;
    const burst = forecast.mode === "burst";
    const line = atRisk ? `${name} could run out by ${stamp(forecast.emptyAt)}` : `${name} is on pace to last until reset`;
    const measured = forecast.measured ? "Adaptive" : `${paceLabels[forecast.mode]} · ${sampleSpan(forecast.span)}`;
    const comparison = forecast.trend ?
      `<span>${burst ? "Burst" : "Active"} ${ratePair(forecast.measured)}</span>
       <span>Longer trend ${ratePair(forecast.trend)}</span>` : "";
    note = `<div class="forecast forecast-stack ${atRisk ? "warn" : ""}">
      <span>${icon("trend")}${html(line)}${burst && !forecast.measured ? " if this burst continues" : ""}</span>
      <div class="rate-summary"><span>${html(measured)} · ${ratePair(forecast)}</span>${comparison}</div>
    </div>`;
  } else if (pool.lastHour?.tokensPerHour != null) {
    note = `<div class="forecast">${icon("pulse")}Local · Last 60 min ${tokenRate(pool.lastHour)}</div>`;
  }
  let budget = "";
  if (rows.length === 1 && first?.[1].resets) {
    const hours = (first[1].resets - Date.now() / 1000) / 3600;
    const perDay = hours > 36;
    const amount = left / hours * (perDay ? 24 : 1);
    if (hours > 0) budget = `<div class="budget" title="Remaining balance divided by time left. This is a suggested pace.">To last until reset <strong>${rateLabel(amount)}/${perDay ? "day" : "h"}</strong></div>`;
  }
  const todayLine = pool.pool === "codex" && today && rows.some(([,w])=>w.minutes===10080) ?
    `<button class="today-use" data-daily data-focus-key="daily" title="Weekly percentage points consumed since local midnight. Open daily details.">
       <span>Used today${today.refills ? ` · ${today.refills} refill${today.refills===1?"":"s"}` : ""}</span>
       <strong>${today.points == null ? "Awaiting data" : `${exact(today.points)} pp`}</strong>${icon("right")}
     </button>` : "";
  const explanation = proWeekly(pool) ? `${proLabel(pool)} · Weekly only · No 5-hour cap` :
    weeklyOnly(pool) ? "Only a weekly window reported" : "";
  const activity = weeklyOnly(pool) && pool.pool === "codex" ? recentLocalUsage(recent) : "";
  const title = [pool.name, proLabel(pool) || pool.plan].filter(Boolean).join(" · ");
  put($("quota"), `<div class="quota-body">${dial(left, caption)}
    <div class="window-list">
      ${explanation ? `<div class="window-scope">${explanation}</div>` : ""}
      ${rows.map(windowRow).join("")}${todayLine}${budget}${allowance}${activity}
    </div>
    </div>${note}
    <div class="quota-foot">
      <span title="${html(stamp(pool.ts))}">${icon("history")}${html(observed(pool))}</span>
      <span class="pool-name">${html(title)}</span>
      ${focus ? `<button class="text-button" data-pace="${focus[0]}" data-focus-key="pace">Pace details ${icon("right")}</button>` : ""}
    </div>`);
}

function rateLabel(rate) {
  return rate > 0 && rate < .01 ? "&lt;0.01%" : Number(rate.toFixed(rate >= 10 ? 1 : 2)) + "%";
}

function quotaChart(samples) {
  if (!samples || samples.length < 2) return "";
  const start = samples[0][0], end = samples.at(-1)[0];
  const values = samples.map(s => s[1]);
  const low = Math.max(0, Math.floor(Math.min(...values) / 5) * 5 - 2);
  const high = Math.min(100, Math.ceil(Math.max(...values) / 5) * 5 + 2);
  const x = time => ((time - start) / (end - start) * 400).toFixed(2);
  const y = value => (108 - 100 * (value - low) / (high - low)).toFixed(2);
  const line = samples.map(([ts, value], i) => i ? `H${x(ts)} V${y(value)}` : `M0 ${y(value)}`).join(" ");
  return `<div class="quota-chart">
    <div class="quota-chart-scale"><span>${high}%</span><span>${low}%</span></div>
    <svg viewBox="0 0 400 116" preserveAspectRatio="none" role="img"
      aria-label="Quota used from ${values[0]}% to ${values.at(-1)}% over ${duration(end - start)}">
      <path d="M0 8H400 M0 58H400 M0 108H400" stroke="var(--line)" stroke-dasharray="4 4" fill="none"/>
      <path d="${line} V108 H0 Z" fill="var(--accent)" opacity=".09"/>
      <path d="${line}" stroke="var(--accent)" vector-effect="non-scaling-stroke" stroke-width="2" fill="none"/>
    </svg>
    <div class="quota-chart-times"><span>${html(stamp(start))}</span><span>${html(stamp(end))}</span></div>
  </div>`;
}

function projection(pool, window, factor, basis = "auto") {
  const forecast = currentPace(pool, window, basis);
  if (!forecast) return "Waiting for a current estimate.";
  const perHour = forecast.perHour * factor;
  const left = 100 - window.used - (forecast.pointProgress || 0);
  const untilReset = Math.max(0, (window.resets - pool.ts) / 3600);
  const atReset = left - perHour * untilReset;
  if (left <= 0) return `<strong>Limit reached</strong> · Resets ${html(stamp(window.resets))}`;
  if (atReset >= 0) return `<strong>${pct(atReset)} left at reset</strong> at ${ratePair(forecast,factor)}.`;
  const empty = pool.ts + left / perHour * 3600;
  return `<strong class="warn">Runs out ${html(stamp(empty))}</strong> · ${duration(window.resets - empty)} before reset at ${ratePair(forecast,factor)}.`;
}

function paceChoices(automatic, basis, reset) {
  if (!automatic?.measured) return "";
  const choice = (key, title, pace) => {
    const outcome = pace.emptyAt < reset ? `~${duration(pace.emptyAt - Date.now()/1000)} left` : "Through reset";
    const windowSpan = key === "auto" ? "" : ` · ${html(sampleSpan(pace.span))}`;
    return `<button class="pace-choice" data-basis="${key}" aria-pressed="${basis === key}">
      <span>${title}${windowSpan}</span>
      <strong>${rateLabel(pace.perHour)}<small>/h</small>${tokenRate(pace)}</strong>
      <span>${html(outcome)}</span>
    </button>`;
  };
  return `<div class="pace-choices" role="group" aria-label="Projection basis">
    ${choice("auto","Adaptive",automatic)}
    ${choice("recent",paceLabels[automatic.mode],automatic.measured)}
    ${choice("trend","Longer trend",automatic.trend)}
  </div>`;
}

function paceDetails(pool, slot, factor = 100, basis = "auto") {
  const w = pool.windows[slot];
  const automatic = currentPace(pool, w);
  const forecast = currentPace(pool, w, basis);
  const burst = forecast?.mode === "burst";
  const active = forecast?.mode === "active";
  const choices = paceChoices(automatic, basis, w.resets);
  const rows = windows(pool);
  const options = rows.length > 1 ? `<div class="segmented mini pace-switch">
    ${rows.map(([key, item]) => `<button data-slot="${key}" aria-pressed="${key === slot}">${html(windowName(key, item.minutes))}</button>`).join("")}
    </div>` : "";
  const change = w.recentChange;
  const span = change ? sampleSpan(Math.round(change.endAt - change.startAt)) : "";
  const accountChange = change ? `<p>Weekly usage ${change.points === 0 ? "was unchanged" :
      `${change.points > 0 ? "rose" : "fell"} by ${Math.abs(change.points)} percentage point${Math.abs(change.points) === 1 ? "" : "s"}`}
      over ${html(span)} of readings in the last 5 hours.</p>` : "";
  const scope = proWeekly(pool) ? `<p>Pro shares one weekly allowance across ChatGPT and Codex. There is no separate five-hour cap.
      The 5h view counts local Codex activity on this computer.</p>` :
    weeklyOnly(pool) ? "<p>The latest reading contains only a weekly window. The 5h view shows local activity.</p>" : "";
  const info = `<h2>${html(windowName(slot, w.minutes))}</h2>
    <p class="detail-sub">${html(pool.name)} · ${html(observed(pool))}</p>${options}
    ${scope || accountChange ? `<div class="shared-scope">${scope}${accountChange}</div>` : ""}`;
  if (isExpired(w)) return info + '<div class="empty">This reset has passed. Check your account for a new snapshot.</div>';
  const remaining = 100 - w.used;
  const hours = w.resets ? (w.resets - pool.ts) / 3600 : 0;
  const hourlyBudget = hours > 0 ? remaining / hours : null;
  const atRisk = forecast && forecast.emptyAt < w.resets;
  const paceStat = choices ?
    `<small>${atRisk ? "Time to empty" : "At reset"}</small><strong>${atRisk ? duration(forecast.emptyAt - Date.now()/1000) : pct(Math.max(0, remaining - (forecast.pointProgress || 0) - hours * forecast.perHour))}</strong>` :
    `<small>${burst ? "Burst" : "Trend"} / h</small><strong>${forecast ? rateLabel(forecast.perHour) : "—"}</strong>`;
  const stats = `<div class="facts pace-facts">
    <div><small>Remaining</small><strong>${pct(remaining)}</strong></div>
    <div>${paceStat}</div>
    <div><small>Budget / h</small><strong>${hourlyBudget == null ? "—" : rateLabel(hourlyBudget)}</strong></div>
  </div>`;
  let context = "Waiting for movement. A burst needs at least three readings over 30 seconds and two percentage points of use.";
  if (remaining === 0) context = "Codex reports no quota remaining in this window.";
  else if (pool.stale) context = "Check your account for a fresh quota reading.";
  else if (forecast) context = `Usage rose ${Number(forecast.spent.toFixed(2))} percentage point${forecast.spent === 1 ? "" : "s"} over ${sampleSpan(forecast.span)}, based on ${exact(forecast.samples)} readings.`;
  const trend = `<section class="detail-section"><h3>Quota used</h3>
    ${quotaChart(burst || active ? w.recentHistory : w.history)}<p>${html(context)}</p>
    ${forecast?.tokensPerHour != null ? `<p class="measured-rate">${ratePair(forecast)} · ${short(forecast.outputPerHour)} output/h</p>
      <p>Hourly token rates include cached input and use local events for this account and quota pool. The percentage can also reflect activity elsewhere.</p>` :
      forecast ? "<p>No matching local token readings for this pace.</p>" : ""}
    ${forecast?.pointProgress ? "<p>Codex still reports 1% left. The time estimate includes continued activity since the last change, capped at half a percentage point.</p>" : ""}
      <p>${w.resets ? `Resets ${html(stamp(w.resets))}. The hourly budget spreads the remaining allowance evenly until then.` : "Codex has not reported a reset time."}</p>
      ${forecast ? `<button class="text-button pace-sessions" data-pace-sessions>View local sessions during these readings ${icon("arrow")}</button>` : ""}
  </section>`;
  let method = "The longer trend includes pauses between readings. Model choice and time away can change the result.";
  if (burst) method = "This estimate assumes the burst continues. After four minutes without another increase, QuotaHawk falls back to a longer interval.";
  if (active) method = "Active pace covers the last 30 minutes or the time since a gap of more than five minutes between readings, whichever is shorter.";
  if (forecast?.measured) {
    method = `This projection gives ${pct(100 * forecast.recentWeight)} weight to recent activity and the rest to the longer trend. Each additional point of quota use gives the recent pace more weight.`;
  }
  const selectedPace = forecast?.measured ? "adaptive pace" : paceLabels[forecast?.mode]?.toLowerCase();
  const simulation = forecast && remaining > 0 ? `<section class="detail-section planner">
    <h3>What if your pace changes?</h3>
    <div class="metric-row"><label for="pace-slider">Share of ${selectedPace}</label><output id="pace-factor" for="pace-slider">${factor}%</output></div>
    <input type="range" min="5" max="200" value="${factor}" step="5" id="pace-slider">
    <div class="scale-labels"><span>5%</span><button class="text-button" data-reset-pace>Current pace</button><span>200%</span></div>
    <div class="projection" id="projection" aria-live="polite">${projection(pool, w, factor / 100, basis)}</div>
    <p>${method} ${forecast.tokensPerHour != null ? "The slider scales both rates together, assuming a similar mix of work." : ""}</p>
  </section>` : "";
  return info + stats + choices + trend + simulation;
}

function liveStatus(activity) {
  if (!activity) return null;
  const since = Date.now() / 1000 - activity.last;
  const metered = activity.lastFiveMinutes;
  if (since > 900) return null;
  const current = activity.running && since <= 180;
  return {
    label: current ? "In progress" : activity.quiet ? "Quiet" : "Recent activity",
    context: contextPercent(activity),
    output: metered.output,
    age: ago(activity.last),
    current
  };
}

function liveItems(activity, activities) {
  return (activities?.length ? activities : [activity]).filter(item => liveStatus(item));
}

function liveRow(activity, multiple) {
  const signal = liveStatus(activity);
  const context = signal.context == null ? "" : `<span class="live-context">
    <i class="mini-track"><i style="width:${Math.min(100,signal.context)}%;background:${ink(100 - signal.context)}"></i></i>
    ${pct(signal.context)} context</span>`;
  const output = `<span class="live-output" title="Rolling rate from the last five minutes">${tokenRate(activity.lastFiveMinutes)}</span>`;
  const turnTime = signal.current && activity.started ?
    `<span class="turn-clock">Turn ${timer(Math.max(0,Date.now()-activity.started*1000),true)}</span>` :
    `<span class="live-ago">${html(signal.age)}</span>`;
  const cost = activity.cost;
  const quota = activity.quotaShare;
  const quotaFigure = quota ? `<span class="live-figure" title="Estimated percentage points used by this session in the current quota window">
    <small>${html(windowName("primary",quota.minutes).replace(/ window$/, ""))} share</small>
    <b>${html(quotaPoints(quota))}</b></span>` : "";
  const identity = multiple ? `<span class="live-id">${html(activity.sid.slice(-8))}</span>` : "";
  const name = activity.pending ? "Awaiting usage" : multiple && signal.current ? activity.client : signal.label;
  const title = cost.events ? "Open this session across all dates" : "Waiting for the first metered event";
  return `<button class="live-row${signal.current ? "" : " inactive"}" data-live="${html(activity.sid)}"
      data-focus-key="live-${html(activity.sid)}" title="${title}" ${cost.events ? "" : "disabled"}>
    <span class="live-identity">
      <span class="live-title"><span class="live-label">${multiple ? "" : icon("pulse")}${html(name)}</span><strong>${html(activity.project)}</strong>${identity}</span>
      <span class="live-settings"><span class="model">${html(activity.model)}</span>${modeLabel(activity)}</span>
    </span>
    <span class="live-figures${quota ? " with-quota" : ""}">
      <span class="live-figure"><small>Session active</small><b>${timer(activity.activeMs,signal.current)}</b></span>
      <span class="live-figure"><small>API equivalent</small><b>${apiPrice(cost,true)}</b></span>
      <span class="live-figure"><small>Est. credits</small><b>${creditPrice(cost,true)}</b></span>
      ${quotaFigure}
    </span>
    <span class="live-signals">${context}<span class="live-aux">${turnTime}${output}</span></span>
    ${cost.events ? icon("right") : ""}
  </button>`;
}

function renderLive(activity, activities, expanded=false, folded=false) {
  const items = liveItems(activity,activities);
  const mount = $("live");
  mount.hidden = items.length === 0;
  const multiple = items.length > 1;
  mount.classList.toggle("multiple",multiple);
  const running = items.filter(item => liveStatus(item).current);
  const current = running.length;
  const output = running.reduce((sum,item)=>sum+item.lastFiveMinutes.output,0);
  const quiet = items.length - current;
  const heading = multiple ? `<div class="live-heading">
    <button class="live-toggle" data-fold-live data-focus-key="fold-live" aria-expanded="${!folded}"
      title="${folded ? "Show live sessions" : "Collapse live sessions"}">
      ${icon("pulse")}<strong>${current} in progress</strong>${icon("right")}
    </button>
    ${quiet ? `<span title="No new signal for at least three minutes">${quiet} quiet</span>` : ""}
    ${output ? `<span class="group-output">${short(output)} output tokens · 5m</span>` : ""}
    ${!folded && items.length > 3 ? `<button class="text-button" data-more-live data-focus-key="more-live" aria-expanded="${expanded}">
      ${expanded ? "Show first 3" : "Show all " + items.length} ${icon("right")}</button>` : ""}
    </div>` : "";
  put(mount, heading + (multiple && folded ? "" : items.slice(0,expanded ? items.length : 3)
    .map(item => liveRow(item,multiple)).join("")));
}

function compactSession(activity, multiple) {
  const signal = liveStatus(activity);
  const context = signal.context != null ? `<b>${pct(signal.context)} context</b>` : "";
  const id = multiple ? `<small class="live-id">${html(activity.sid.slice(-8))}</small>` : "";
  return `<div class="compact-session"><span>${html(activity.project)}</span>${id}${context}</div>
    <div class="compact-settings"><span class="compact-model">${html(activity.model)}</span>${modeLabel(activity)}
      <span>${activity.quiet ? "Quiet" : "Active"} ${timer(activity.activeMs,signal.current)}</span></div>
    <div class="compact-prices">${activity.pending ? "Awaiting usage · " : ""}${apiPrice(activity.cost,true)} API equiv. · ${creditPrice(activity.cost,true)} est. credits${activity.quotaShare?.points ? " · " + html(quotaPoints(activity.quotaShare)) : ""}</div>`;
}

function compactMarkup(pool, activity, home, activities) {
  const first = tightest(pool);
  const focus = paceWindow(pool);
  const forecast = focus && currentPace(pool, focus[1]);
  let alert = "";
  if (first?.[1].used === 100) {
    alert = '<div class="compact-alert depleted">Quota depleted</div>';
  } else if (forecast && forecast.emptyAt < focus[1].resets) {
    const reason = forecast.measured ? "Adaptive pace" : forecast.mode === "burst" ? "At burst pace" : "At current pace";
    alert = `<div class="compact-alert warn">${reason} · ${duration(forecast.emptyAt - Date.now()/1000)} until empty</div>`;
  }
  const items = liveItems(activity,activities);
  const summary = items.map(item => compactSession(item,items.length>1)).join("");
  const rates = forecast ? `<div class="compact-rate">${ratePair(forecast)}</div>` :
    pool?.lastHour?.tokensPerHour != null ? `<div class="compact-rate">Last 60 min · ${tokenRate(pool.lastHour)}</div>` : "";
  return `<div class="compact-head">
    <span class="brand"><img src="${location.origin}/quotahawk.svg" alt="">QuotaHawk</span>
    <a class="text-button" href="${location.origin}/" target="_blank" rel="noopener">Dashboard ${icon("arrow")}</a>
  </div>
  ${home?.kind === "sample" ? '<div class="compact-alert warn">Sample data · Fictional quota</div>' :
    home?.kind === "custom" ? `<div class="compact-alert warn">Custom folder · ${html(home.label)}</div>` : ""}
  <div class="compact-metrics"><strong>${first ? pct(100 - first[1].used) : "—"}</strong>
    <span>${first ? "remaining · " + html(windowName(first[0],first[1].minutes)) : "Awaiting current quota"}</span>
  </div>
    ${windows(pool).map(windowRow).join("")}${rates}${alert}${summary}
  <div class="compact-foot">${pool ? `${proWeekly(pool) ? proLabel(pool) + " · Weekly only" : html(pool.name)} · ${html(observed(pool))}` : "Run a Codex turn or check your account in the dashboard."}</div>`;
}

export { renderQuota, paceDetails, currentPace, projection, compactMarkup, renderLive };
