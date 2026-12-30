import { $, html, exact, icon, localDay, localISO, rangeNames, spanLabel, bucketLabel, stamp,
  groupNames, put, setPressed, showDrawer, storage, remember } from "./ui.js";
import { renderVolume, renderChart, chartHint, renderRankings, renderComparison, renderCalendar,
  calendarHint, moveDay, renderAnalysis } from "./charts.js";
import { renderQuota, paceDetails, currentPace, projection, compactMarkup, renderLive } from "./quota.js";
import { table, renderSessions, detailView, turnView } from "./sessions.js";
import { amount, tickClocks, priceGuide } from "./costs.js";
import { openTools } from "./providers.js";
import { openDaily } from "./daily.js";

const tabs = {overview:"Usage overview", analytics:"Usage analytics", sessions:"Session explorer"};
const filters = ["project", "model", "client", "effort", "speed", "q", "bucket", "since", "until"];
const sorts = ["recent", "tokens", "uncached", "output", "events", "active", "api", "credits"];
const compact = location.pathname === "/focus";
const native = navigator.userAgent.includes(" QuotaHawkDesktop/1");
let sessionKey = "";
let locked = false;
let state, report, listing, calendar, timings, pip;
let activePool = storage("quotahawk.pool", "codex");
let metric = storage("quotahawk.metric", "total");
let group = storage("quotahawk.group", "project");
let dimension = "model";
let analysisSort = {key:"total", ascending:false};
let request, refreshTimer, searchTimer, toastTimer, detailRequest;
let sessionParams, sessionLabel, paceSelection;
let turnParams, inspectedTurn;
let accountPending = false;
let expandedLive = false;
let foldedLive = storage("quotahawk.foldLive", "no") === "yes";
let redactCSV = storage("quotahawk.redactCSV", "no") === "yes";
let sessionCheck = null;
let lastNotification;
const metricSort = {total:"tokens",fresh:"uncached",output:"output",api:"api",credits:"credits"};
if (!Object.hasOwn(metricSort,metric)) metric = "total";
if (!Object.hasOwn(groupNames,group)) group = "project";

const pool = () => report?.quotas.find(p => p.pool === activePool) || report?.quotas[0];
const label = () => state.range === "custom" ? spanLabel(state.from, state.to) : rangeNames[state.range];

function query(includeFilters = true, values = state) {
  const p = new URLSearchParams({range:values.range});
  if (values.range === "custom") {
    p.set("from", values.from);
    p.set("to", values.to);
  }
  if (includeFilters) {
    for (const key of filters) if (values[key]) p.set(key,values[key]);
  }
  return p;
}

function hashFor(values) {
  const sessions = values.tab === "sessions";
  const p = query(sessions, values);
  if (values.range === "7d") p.delete("range");
  if (sessions && values.page > 1) p.set("page", values.page);
  if (sessions && values.sort !== "recent") p.set("sort", values.sort);
  return "#" + values.tab + (p.size ? "?" + p : "");
}

function route(next, replace = false) {
  const hash = hashFor({...state,...next});
  if (replace) {
    history.replaceState(null, "", hash);
    activate();
  } else if (location.hash !== hash) {
    location.hash = hash;
  } else {
    activate();
  }
}

function validDay(day) {
  return /^\d{4}-\d{2}-\d{2}$/.test(day) && day >= "1970-01-01" && day <= localISO() && localISO(localDay(day)) === day;
}

function readRoute() {
  const [tab, str] = location.hash.slice(1).split("?");
  const p = new URLSearchParams(str);
  const values = {
    tab:Object.hasOwn(tabs, tab) ? tab : "overview",
    range:Object.hasOwn(rangeNames, p.get("range")) ? p.get("range") : "7d",
    from:p.get("from"), to:p.get("to"),
    page:Math.max(1, parseInt(p.get("page"),10) || 1),
    sort:sorts.includes(p.get("sort")) ? p.get("sort") : "recent"
  };
  if (values.range === "custom" && (!validDay(values.from) || !validDay(values.to) || values.from > values.to)) {
    values.range = "7d";
  }
  for (const key of filters) values[key] = values.tab === "sessions" ? p.get(key) || "" : "";
  return values;
}

function updateExport() {
  const params = query(state.tab === "sessions");
  if (redactCSV) params.set("redact","1");
  $("export").href = "/export.csv?" + params;
  $("export").title = redactCSV ? "Export CSV with workspace and session aliases" : "Export CSV";
  $("export").setAttribute("aria-label",$("export").title);
}

function activate() {
  if (locked) return;
  clearTimeout(searchTimer);
  const previousTab = state?.tab;
  state = readRoute();
  if (previousTab !== state.tab) {
    window.scrollTo(0, 0);
    $("toast").hidden = true;
    if (state.tab === "analytics") $("calendar").dataset.showRecent = "true";
  }
  if ($("drawer").open) $("drawer").close();
  $("dashboard").hidden = compact;
  $("compact").hidden = !compact;
  document.body.classList.toggle("compact-body", compact);
  $("page-title").textContent = tabs[state.tab];
  document.title = compact ? "QuotaHawk · Focus view" : `QuotaHawk · ${tabs[state.tab]}`;
  for (const tab of Object.keys(tabs)) {
    $(tab).hidden = state.tab !== tab;
    const nav = $("nav-" + tab);
    if (tab === state.tab) nav.setAttribute("aria-current","page");
    else nav.removeAttribute("aria-current");
    nav.href = hashFor({...state,tab});
  }
  $("all-sessions").href = $("nav-sessions").href;
  updateExport();
  $("query").value = state.q;
  $("group").value = group;
  setPressed("ranges", "range", state.range);
  updateDateline();
  refresh();
}

function updateDateline() {
  if (state.range === "5h") {
    const now = report?.now || Date.now()/1000;
    $("dateline").textContent = `Last 5 hours · ${stamp(now-18000)} – now`;
    return;
  }
  $("dateline").textContent = state.range === "custom" ? label() : new Date().toLocaleDateString(undefined, {
    weekday:"long", month:"long", day:"numeric", year:"numeric"
  });
}

function lockDashboard() {
  locked = true;
  clearTimeout(refreshTimer);
  pip?.close();
  $("drawer").close();
  $("dates").close();
  $("dashboard").hidden = $("compact").hidden = $("toast").hidden = true;
  $("locked").hidden = false;
  document.title = "QuotaHawk · Private dashboard";
}

async function connectDashboard() {
  if (location.hash.startsWith("#join=")) {
    const join = new URLSearchParams(location.hash.slice(1));
    const next = join.get("view") === "notifications" ? "#notifications" : "";
    history.replaceState(null, "", location.pathname + next);
    try {
      const grant = await post("/api/join", {ticket:join.get("join")});
      sessionKey = grant.session;
      try { sessionStorage.setItem("quotahawk.session", sessionKey); } catch { /* tab memory only */ }
    } catch {
      lockDashboard();
      return;
    }
  } else if (!native) {
    try { sessionKey = sessionStorage.getItem("quotahawk.session") || ""; } catch { /* no prior session */ }
  }
  activate();
}

async function api(path, options={}) {
  const headers = {...options.headers};
  if (sessionKey) headers["X-QuotaHawk-Session"] = sessionKey;
  const response = await fetch(path, {...options, headers, mode:"same-origin", credentials:"omit", redirect:"error"});
  if (response.status === 401) lockDashboard();
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "The local monitor could not complete the request.");
  return data;
}

function post(path, body) {
  return api(path, {method:"POST", headers:{"X-QuotaHawk":"local", "Content-Type":"application/json"},
    body:body ? JSON.stringify(body) : undefined});
}

function toast(message) {
  $("toast").textContent = message;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").hidden = true, 6000);
}

function health(data) {
  const idx = data.index;
  const home = data.codexHome;
  const sample = home?.kind === "sample";
  const custom = home?.kind === "custom";
  document.body.classList.toggle("sample",sample);
  $("other-tools").hidden = sample;
  const source = $("source-info");
  source.hidden = !sample && !custom;
  source.textContent = sample ? "Sample data · Quotas and costs are fictional. Open QuotaHawk without --home to see your account." :
    custom ? `Custom Codex folder · ${home.label} · Account checks use this folder’s sign-in.` : "";
  const warning = $("account-warning");
  warning.hidden = sample || !data.checkError;
  warning.querySelector("span").textContent = data.checkError || "";
  const view = compact ? "Focus view" : tabs[state.tab];
  document.title = `QuotaHawk · ${sample ? "Sample data · " : custom ? "Custom folder · " : ""}${view}`;
  const status = $("status");
  const indexing = idx.scanning && (!idx.files || idx.done < idx.files);
  status.className = "status" + (idx.errors ? " off" : indexing ? " busy" : "");
  status.lastElementChild.textContent = idx.errors ? "Index issue" : indexing ? "Indexing" : "Watching";
  status.title = "Local Codex files are checked every 10 seconds";
  const archiveHint = idx.archives ? ` · ${exact(idx.archives)} compressed` : "";
  $("index-info").textContent = indexing ? `Indexing ${exact(idx.done)} of ${exact(idx.files)} rollout files` :
    `${exact(idx.files)} rollout ${idx.files === 1 ? "file" : "files"} indexed${archiveHint} · Refreshes every 10s`;
  let message = "";
  if (idx.zstdMissing) {
    message = "Compressed history needs a Zstandard reader. Use the packaged app or install backports.zstd.";
  } else if (idx.errors || idx.skipped) {
    message = `Index diagnostics · ${idx.errors || 0} read errors · ${idx.skipped || 0} unreadable metadata records`;
  } else if (idx.hasHome === false) {
    message = "Codex home was unavailable. Start a Codex session or set --home to the Codex directory.";
  }
  $("notice").textContent = message;
  $("notice").hidden = !message;
}

function render() {
  health(report);
  updateDateline();
  if (!compact) {
    updateNotifications();
    if (paceSelection && $("drawer").open) refreshPace();
    if (state.tab === "overview") {
      renderQuota(report.quotas, pool(), report.last5h, report.todaySpend);
      renderLive(report.activity,report.activities,expandedLive,foldedLive);
      renderVolume(report, label());
      renderChart(report.series, metric);
      renderRankings(report, group, metric);
      put($("recent"), table(report.recent));
    } else if (state.tab === "analytics") {
      renderComparison(report);
      renderCalendar(calendar, report.period);
      renderAnalysis(report, dimension, analysisSort, timings);
    } else {
      renderSessions(listing, state);
    }
  }
  updateCompact();
}

function updateCompact() {
  if (!compact && (!pip || pip.closed)) return;
  const markup = compactMarkup(pool(), report?.activity, report?.codexHome, report?.activities);
  if (compact) put($("compact"), markup);
  if (pip && !pip.closed) {
    pip.document.documentElement.dataset.theme = document.documentElement.dataset.theme;
    put(pip.document.getElementById("pip-content"), markup);
  }
}

async function openFocus() {
  if (native) {
    window.open("/focus", "_blank", "noopener");
    return;
  }
  if (pip && !pip.closed) {
    pip.focus();
    return;
  }
  if (window.documentPictureInPicture) {
    try {
      pip = await documentPictureInPicture.requestWindow({width:390, height:415});
      pip.document.title = "QuotaHawk · Focus view";
      const style = pip.document.createElement("style");
      // Apply local styles before the first paint of the picture-in-picture document.
      style.textContent = Array.from(document.styleSheets, sheet =>
        Array.from(sheet.cssRules, rule => rule.cssText).join("\n")).join("\n");
      pip.document.head.append(style);
      pip.document.body.className = "compact-body";
      pip.document.body.innerHTML = '<main id="pip-content" class="compact-view"></main>';
      pip.document.addEventListener("click", event => {
        if (event.target.closest(".compact-head a")) {
          event.preventDefault();
          window.focus();
          pip?.close();
        }
      });
      pip.addEventListener("pagehide", () => { pip = null; }, {once:true});
      updateCompact();
      return;
    } catch {
      pip?.close();
      pip = null;
    }
  }
  if (!window.open("/focus", "quotahawk_focus", "popup,width=390,height=415")) location.assign("/focus");
}

function queueRefresh(ms = 10000) {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(() => {
    if (!document.hidden || (pip && !pip.closed)) refresh();
    else queueRefresh();
  }, ms);
}

async function refresh() {
  if (locked) return;
  clearTimeout(refreshTimer);
  request?.abort();
  const controller = request = new AbortController();
  const options = {signal:controller.signal};
  const isSessions = !compact && state.tab === "sessions";
  const path = compact || isSessions ? "/api/quota" : "/api/overview?" + query(false);
  const params = query();
  params.set("page", state.page);
  params.set("sort", state.sort);
  try {
    const results = await Promise.all([
      api(path, options),
      isSessions ? api("/api/sessions?" + params, options) : null,
      !compact && state.tab === "analytics" ? api("/api/calendar", options) : null,
      !compact && state.tab === "analytics" && $("analysis-mode").value === "timing" ?
        api("/api/timing?" + query(false), options) : null
    ]);
    if (request !== controller) return;
    [report, listing, calendar, timings] = results;
    render();
    if ($("drawer").open && sessionParams && !turnParams && $("drawer").scrollTop < 60 &&
        sessionParams.get("turnPage") === "1" && !$("detail").contains(document.activeElement)) {
      loadDetail(1, true);
    }
    queueRefresh(report.index.scanning ? 1000 : 10000);
  } catch (error) {
    if (controller.signal.aborted || locked) return;
    $("status").className = "status off";
    $("status").lastElementChild.textContent = "Disconnected";
    $("notice").textContent = error instanceof TypeError ? "Local monitor disconnected. Retrying in 10 seconds." : error.message;
    $("notice").hidden = false;
    if (compact) put($("compact"), '<div class="empty"><strong>Monitor disconnected</strong>Retrying in 10 seconds.</div>');
    if (pip && !pip.closed) put(pip.document.getElementById("pip-content"), '<div class="empty">Monitor disconnected. Retrying…</div>');
    queueRefresh();
  }
}

function openDetail(id, live = false) {
  turnParams = null;
  sessionParams = live ? new URLSearchParams({range:"all"}) : query(state.tab === "sessions");
  sessionParams.set("id",id);
  sessionParams.set("turnSort","recent");
  sessionLabel = live ? "All time" : state.bucket ? bucketLabel(state.bucket, true) : label();
  if (!live && state.since) sessionLabel = stamp(Number(state.since)) + " – " + stamp(Number(state.until));
  showDrawer("Session details","terminal",'<h2 id="detail-title">Loading session…</h2>');
  loadDetail(1);
}

async function loadDetail(page, poll = false, restoreTurn = "") {
  detailRequest?.abort();
  const request = detailRequest = new AbortController();
  sessionParams.set("turnPage",page);
  try {
    const data = await api("/api/session?" + sessionParams, {signal:request.signal});
    if (request.signal.aborted || !$("drawer").open) return;
    if (poll && $("drawer").scrollTop >= 60) return;
    const restoreSort = document.activeElement === $("turn-sort");
    const opened = Array.from($("detail").querySelectorAll("details[open][data-keep]"), e => e.dataset.keep);
    $("detail").innerHTML = detailView(data, sessionLabel, sessionParams.get("turnSort"));
    for (const item of $("detail").querySelectorAll("details[data-keep]")) {
      item.open = opened.includes(item.dataset.keep);
    }
    showSessionCheck();
    if (restoreSort) $("turn-sort")?.focus({preventScroll:true});
    if (restoreTurn || page !== 1 || (!poll && $("drawer").scrollTop > 0)) {
      $("turn-history")?.scrollIntoView({block:"start"});
    }
    if (restoreTurn) {
      const row = Array.from($("detail").querySelectorAll("[data-turn]")).find(r => r.dataset.turn === restoreTurn);
      row?.querySelector("button")?.focus({preventScroll:true});
    }
  } catch (error) {
    if (!request.signal.aborted && !poll) {
      $("detail").innerHTML = `<h2 id="detail-title">Session unavailable</h2><p class="empty">${html(error.message)}</p>`;
    }
  }
}

function showSessionCheck() {
  if (!$("provider-result") || sessionCheck?.id !== sessionParams?.get("id")) return;
  $("provider-result").textContent = sessionCheck.message;
  $("check-session").disabled = sessionCheck.pending;
}

async function checkSession() {
  const id = sessionParams?.get("id");
  if (!id || sessionCheck?.pending) return;
  const check = sessionCheck = {id, pending:true, message:"Asking Codex for this whole session…"};
  showSessionCheck();
  try {
    const result = await post("/api/session/check", {id});
    const values = [];
    if (result.credits != null) values.push(amount(result.credits) + " estimated credits");
    if (result.estimatedUsd != null) values.push(amount(result.estimatedUsd,true) + " estimated USD");
    if (result.nativeUsd != null) values.push(amount(result.nativeUsd,true) + " native USD usage");
    check.message = "Codex · Whole session · " + values.join(" · ");
  } catch (error) {
    check.message = error.message;
    if (sessionCheck !== check) return;
    try {
      const local = await api("/api/session?" + new URLSearchParams({range:"all",id}));
      check.message += ` Local whole-session estimate · ${amount(local.apiUsd,true)} API equiv. · ${amount(local.credits)} credits.`;
    } catch {
      // The original lookup error is the most useful message if both sources are unavailable.
    }
  } finally {
    check.pending = false;
    if (sessionCheck === check) showSessionCheck();
  }
}

function openPriceGuide() {
  if (report?.totals) showDrawer("Estimate details", "info", priceGuide(report));
}

async function loadTurn(page, open = false) {
  detailRequest?.abort();
  const controller = detailRequest = new AbortController();
  turnParams.set("eventPage",page);
  try {
    const data = await api("/api/turn?" + turnParams, {signal:controller.signal});
    if (controller.signal.aborted || !$("drawer").open) return;
    inspectedTurn = data;
    // Freeze the cutoff while paging through a turn that may still be running.
    turnParams.set("range","all");
    turnParams.set("since",data.start);
    turnParams.set("until",data.cutoff);
    const content = turnView(data,turnParams);
    if (open) {
      showDrawer("Turn details","activity",content);
      $("detail").querySelector("[data-back-session]").focus({preventScroll:true});
    } else {
      $("detail").innerHTML = content;
      $("detail").querySelector(".event-list").scrollIntoView({block:"start"});
    }
  } catch (error) {
    if (controller.signal.aborted) return;
    $("detail").innerHTML = `<button class="text-button" data-back-session>Back to session</button>
      <p class="empty">${html(error.message)}</p>`;
  }
}

function backToSession() {
  const turn = turnParams.get("turn");
  turnParams = inspectedTurn = null;
  showDrawer("Session details","terminal",'<div class="empty">Loading session…</div>');
  loadDetail(Number(sessionParams.get("turnPage")),false,turn);
}

function openPace(slot) {
  const selected = pool();
  if (!selected?.windows[slot]) return;
  paceSelection = {selected, slot, basis:"auto"};
  showDrawer("Pace details","trend",'<div id="pace-content"></div>');
  refreshPace();
}

function refreshPace() {
  const selected = pool();
  const {slot} = paceSelection;
  const window = selected?.windows[slot];
  if (!window || selected.pool !== paceSelection.selected.pool) {
    $("drawer").close();
    return;
  }
  if ($("pace-slider")?.matches(":active")) return;
  const active = document.activeElement;
  const factor = Number($("pace-slider")?.value || 100);
  const scroll = $("drawer").scrollTop;
  paceSelection.selected = selected;
  if (!window.forecast?.trend) paceSelection.basis = "auto";
  const content = paceDetails(selected,slot,factor,paceSelection.basis);
  put($("pace-content"), content);
  if (active.id === "pace-slider") $("pace-slider")?.focus({preventScroll:true});
  if (active.dataset.basis) {
    $("detail").querySelector(`[data-basis="${active.dataset.basis}"]`)?.focus({preventScroll:true});
  }
  $("drawer").scrollTop = scroll;
}

function updatePlan(factor) {
  const {selected, slot, basis} = paceSelection;
  $("pace-factor").textContent = factor + "%";
  $("projection").innerHTML = projection(selected,selected.windows[slot],factor/100,basis);
}

function notificationList() {
  const items = report.notices || [];
  if (!items.length) {
    return '<li class="empty"><strong>No quota changes yet</strong>Depletion warnings, resets and recoveries will appear here.</li>';
  }
  const symbols = {depleted:"gauge", warning:"trend", low:"gauge", restored:"refresh", reset:"refresh", due:"history"};
  return items.map(item => `<li class="notice-item ${html(item.kind)}">
    <span class="notice-symbol">${icon(symbols[item.kind] || "bell")}</span>
    <div><strong>${html(item.title)}</strong>
      <p>${html(item.message)}</p>
      <time datetime="${new Date(item.ts * 1000).toISOString()}">${html(stamp(item.ts))}</time>
    </div>
  </li>`).join("");
}

function openNotifications() {
  if (!report) return;
  showDrawer("Quota notifications","bell",`
    <div class="notifications-heading"><h2>Quota history</h2>
      <button class="text-button" data-alert-settings>${icon("settings")}Alert settings</button></div>
    <ol id="notification-list"></ol>`);
  updateNotifications();
}

function updateNotifications() {
  if (location.hash === "#notifications") {
    history.replaceState(null,"",hashFor(state));
    openNotifications();
    return;
  }
  const latest = (report.notices || []).find(item => item.live);
  const list = $("notification-list");
  const reading = list && $("drawer").open;
  if (reading) {
    put(list,notificationList());
    if (latest) remember("quotahawk.lastRead", String(latest.id));
  }
  const unread = latest && Number(storage("quotahawk.lastRead","0")) < latest.id;
  $("notifications").querySelector("i").hidden = !unread;
  $("notifications").title = unread ? latest.title : "Quota notifications";
  if (latest && !reading && lastNotification != null && latest.id > lastNotification &&
      Date.now()/1000 - latest.ts < 300 && unread) {
    toast(`${latest.title} · ${latest.message}`);
  }
  lastNotification = Math.max(lastNotification || 0,latest?.id || 0);
}

function chooseDates() {
  const today = localISO();
  const week = new Date();
  week.setDate(week.getDate() - 6);
  const first = $("date-from"), last = $("date-to");
  first.max = last.max = today;
  first.value = state.range === "custom" ? state.from : report?.period?.first || localISO(week);
  last.value = state.range === "custom" ? state.to : today;
  last.setCustomValidity("");
  $("dates").showModal();
}

function supportSummary() {
  const idx = report.index;
  const windows = Object.values(pool()?.windows || {}).map(w => w.minutes).filter(Number.isFinite).sort((a,b)=>a-b);
  const source = report.codexHome?.kind || "unknown";
  const live = report.activities?.filter(item => item.running).length || 0;
  // Only include fixed categories and counts. No paths, identifiers, balances,
  // model names, commands, provider output or user-controlled error strings.
  return [
    `QuotaHawk ${report.version} · ${navigator.userAgent.includes(" QuotaHawkDesktop/1") ? "Desktop" : "Browser"}`,
    `Source: ${source} · Tray: ${report.trayReady ? "ready" : "off"}`,
    `Index: ${idx.scanning ? "scanning" : "idle"} · ${idx.files} files · ${idx.archives || 0} compressed`,
    `Read errors: ${idx.errors} · Skipped records: ${idx.skipped}`,
    `Live sessions: ${live}`,
    `Quota windows (minutes): ${windows.join(", ") || "none"}`,
    `Account check: ${report.checkError ? "failed" : report.lastCheck ? "succeeded" : "not run"}`
  ].join("\n");
}

async function copySummary() {
  const field = $("support-summary");
  const status = $("copy-status");
  try {
    await navigator.clipboard.writeText(field.value);
    status.textContent = "Copied.";
  } catch {
    field.focus();
    field.select();
    status.textContent = "Text selected. Use your copy shortcut.";
  }
}

function openSettings() {
  if (!report) {
    toast("Waiting for the local monitor.");
    return;
  }
  const prefs = report.preferences;
  const thresholds = [5,10,15,20,25,30].map(n => `<option value="${n}">${n}% remaining</option>`).join("");
  const warnings = [5,10,15,30,60].map(n => `<option value="${n}">${n} minutes before</option>`).join("");
  const intervals = [5,15,30,60].map(n => `<option value="${n}">Every ${n} minutes</option>`).join("");
  const trayInfo = report.trayReady ? "QuotaHawk sends these alerts to your Windows tray and dashboard." :
    "Alerts appear on the dashboard. Launch the desktop tray for Windows notifications.";
  const home = report.codexHome;
  const homeLabel = home?.kind === "sample" ? "Sample data" : home?.kind === "custom" ?
    `Custom · ${html(home.label)}` : "~/.codex";
  const lastCheck = report.lastCheck ? `<p>Last account check · ${html(stamp(report.lastCheck))} · ${report.checkError ? "Failed" : "Succeeded"}</p>` : "";
  const failed = report.checkError ? `<p class="warn">${html(report.checkError)}</p>` : "";
  const startup = report.startup;
  const windows = startup ? `<section class="detail-section">
        <h3>Windows</h3>
        <label class="setting-row">Start in tray at sign-in
          <input type="checkbox" id="start-in-tray" aria-describedby="startup-help"
            ${startup.enabled ? "checked" : ""} ${startup.error ? "disabled" : ""}>
        </label>
        <p id="startup-help">${startup.error ? html(startup.error) :
          "Start monitoring in the background when you sign in. Closing a window keeps the tray running. Choose Quit QuotaHawk from the tray to stop."}</p>
      </section>` : "";
  showDrawer("Monitor settings", "settings", `
    <h2>Preferences</h2>
    <form id="preferences">
      ${windows}
      <section class="detail-section account-options">
        <h3>Account checks</h3>
        <div class="break-row"><span>Codex folder</span><b class="home-label">${homeLabel}</b></div>
        <label class="setting-row">When Codex is idle
            <select id="idle-minutes"><option value="0">Manual only</option>
              <option value="depleted">At 0% · every 5 min</option>${intervals}</select>
        </label>
          <p id="idle-help"></p>
        ${lastCheck}${failed}
      </section>
      <section class="detail-section alert-options">
          <h3>Quota notifications</h3>
          <p>${trayInfo}</p>
          ${report.trayReady ? `<div class="alert-test">
            <button type="button" id="test-alert" class="text-button">${icon("bell")}Test Windows notification</button>
            <span role="status" id="test-status"></span></div>` : ""}
          <label class="setting-row">Predicted depletion<select id="warning-minutes"><option value="0">Off</option>${warnings}</select></label>
          <label class="setting-row">Quota reaches 0%<input id="notify-depleted" type="checkbox"></label>
          <label class="setting-row">Scheduled reset<input id="notify-reset" type="checkbox"></label>
          <label class="setting-row">Unexpected quota recovery<input id="notify-restored" type="checkbox"></label>
          <p>Reset times are reminders. A new reading confirms the balance. Brief fluctuations are filtered out.</p>
          <label class="setting-row">Low quota reminder<input id="alert-enabled" type="checkbox"></label>
          <label class="setting-row">Reminder threshold<select id="threshold">${thresholds}</select></label>
      </section>
      <section class="detail-section">
        <h3>Local data</h3>
        <div class="break-row"><span>QuotaHawk</span><b>${html(report.version)} · MIT</b></div>
        ${home?.kind !== "sample" ? `<p>For Antigravity, Gemini CLI, Claude Code, Kimi Code or OpenCode, use the Other tools button in the top bar.</p>` : ""}
        ${home?.kind === "sample" ? "<p>Sample data · Account checks, alerts and automatic startup are disabled.</p>" : ""}
        <div class="break-row"><span>Rollout files</span><b>${exact(report.index.files)}</b></div>
        ${report.index.archives ? `<div class="break-row"><span>Compressed files</span><b>${exact(report.index.archives)}</b></div>` : ""}
        <div class="break-row"><span>Last scan</span><b>${report.index.finished ? html(stamp(report.index.finished)) : "Scanning…"}</b></div>
        <p>Usage history stays on this computer. The index contains metering and session metadata. Account checks use the Codex app-server.</p>
        ${home?.kind === "sample" ? "" : `<label class="setting-row">Use aliases in CSV exports
          <input type="checkbox" id="redact-csv" ${redactCSV ? "checked" : ""} aria-describedby="export-help">
        </label>
        <p id="export-help">Replace workspace names, session IDs and turn IDs for each export in this browser. Timestamps, clients, models and usage remain visible.</p>`}
        <details class="support-details"><summary>Diagnostics for a bug report</summary>
          <p>Review the summary before copying it. QuotaHawk never submits it.</p>
          <textarea id="support-summary" readonly rows="7" aria-label="Diagnostic summary">${html(supportSummary())}</textarea>
          <div class="alert-test"><button type="button" id="copy-summary" class="text-button">Copy summary</button>
            <span id="copy-status" role="status"></span></div>
        </details>
      </section>
      <div class="settings-actions">
        <div id="settings-error" role="alert" class="warn"></div>
        <button type="submit" class="button primary">Save settings</button>
      </div>
    </form>`);
  $("idle-minutes").value = prefs.watchDepleted && !prefs.idleMinutes ? "depleted" : prefs.idleMinutes;
  $("idle-minutes").onchange = updateIdleHelp;
  updateIdleHelp();
  $("threshold").value = prefs.threshold;
  $("alert-enabled").checked = prefs.alerts;
  $("warning-minutes").value = prefs.warningMinutes;
  $("notify-depleted").checked = prefs.notifyDepleted;
  $("notify-reset").checked = prefs.notifyReset;
  $("notify-restored").checked = prefs.notifyRestored;
  if ($("test-alert")) $("test-alert").onclick = testAlert;
  $("copy-summary").onclick = copySummary;
  $("preferences").onsubmit = saveSettings;
}

async function testAlert(event) {
  const button = event.currentTarget;
  const message = $("test-status");
  button.disabled = true;
  message.textContent = "Sending…";
  try {
    await post("/api/notifications/test");
    message.textContent = "Sent to Windows.";
  } catch (error) {
    message.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

function updateIdleHelp() {
  const interval = $("idle-minutes").value;
  let help = "QuotaHawk checks your signed-in Codex CLI when local quota readings go quiet.";
  if (interval === "0") help = "A refill becomes visible after new Codex activity or an account check. Choose the 0% option to watch for refills while idle.";
  if (interval === "depleted") help = "At 0% remaining, QuotaHawk checks your signed-in CLI every five idle minutes. Checks stop when quota returns.";
  $("idle-help").textContent = help;
}

async function saveSettings(event) {
  event.preventDefault();
  const submit = event.target.querySelector("[type=submit]");
  const startup = $("start-in-tray");
  const changeStartup = startup && !startup.disabled && startup.checked !== startup.defaultChecked;
  const message = event.target.querySelector("#settings-error");
  message.textContent = "";
  submit.disabled = true;
  if (changeStartup) startup.disabled = true;
  let saved = false;
  try {
    const interval = $("idle-minutes").value;
    report.preferences = await post("/api/preferences", {
      idleMinutes:interval === "depleted" ? 0 : Number(interval), watchDepleted:interval === "depleted",
      alerts:$("alert-enabled").checked, threshold:Number($("threshold").value),
      warningMinutes:Number($("warning-minutes").value), notifyDepleted:$("notify-depleted").checked,
      notifyReset:$("notify-reset").checked, notifyRestored:$("notify-restored").checked
    });
    saved = true;
    if (changeStartup) report.startup = await post("/api/startup", {enabled:startup.checked});
    const redact = event.target.querySelector("#redact-csv");
    if (redact) {
      redactCSV = redact.checked;
      remember("quotahawk.redactCSV",redactCSV ? "yes" : "no");
      updateExport();
    }
    if ($("preferences") === event.target) $("drawer").close();
    toast(changeStartup ? (startup.checked ? "QuotaHawk will start in the tray at sign-in." :
      "Start at sign-in turned off.") : "Monitor settings saved.");
    refresh();
  } catch (error) {
    message.textContent = (saved ? "Other preferences saved. " : "") + error.message;
    if (changeStartup) startup.disabled = false;
    submit.disabled = false;
  }
}

function theme(value) {
  document.documentElement.dataset.theme = value;
  const light = value === "light";
  $("theme").innerHTML = icon(light ? "moon" : "sun");
  $("theme").setAttribute("aria-label",`Switch to ${light ? "dark" : "light"} theme`);
  remember("quotahawk.theme",value);
  updateCompact();
}

async function checkAccount() {
  if (accountPending || report?.codexHome?.kind === "sample") return;
  accountPending = true;
  const button = $("check-account");
  $("retry-account").disabled = true;
  button.disabled = true;
  button.lastElementChild.textContent = "Checking…";
  try {
    const previousNotice = lastNotification;
    await post("/api/account");
    await refresh();
    if (lastNotification === previousNotice) toast("Account limits updated.");
  } catch (error) {
    await refresh();
    if (error.message !== report?.checkError) toast(error.message);
  } finally {
    accountPending = false;
    $("retry-account").disabled = false;
    button.disabled = false;
    button.lastElementChild.textContent = "Check account";
  }
}

$("theme").onclick = () => theme(document.documentElement.dataset.theme === "light" ? "dark" : "light");
$("focus-button").onclick = openFocus;
$("compact").onclick = event => {
  if (!native && event.target.closest(".compact-head a")) {
    event.preventDefault();
    location.assign("/");
  }
};
$("export").onclick = async event => {
  event.preventDefault();
  try {
    const query = new URL($("export").href).search.slice(1);
    const {ticket} = await post("/api/export-ticket", {query});
    const link = document.createElement("a");
    link.href = "/export.csv?download=" + encodeURIComponent(ticket);
    link.download = "quotahawk-usage.csv";
    link.click();
  } catch (error) {
    if (!locked) toast(error.message);
  }
};
$("other-tools").onclick = () => openTools(post);
$("settings").onclick = openSettings;
$("price-guide").onclick = openPriceGuide;
$("notifications").onclick = openNotifications;
$("check-account").onclick = checkAccount;
$("daily-use").onclick = () => openDaily(api, post, report?.codexHome?.kind === "sample");
$("retry-account").onclick = checkAccount;
$("pool").onchange = e => {
  activePool = e.target.value;
  remember("quotahawk.pool",activePool);
  renderQuota(report.quotas, pool(), report.last5h, report.todaySpend);
  updateCompact();
};
$("ranges").onclick = event => {
  const button = event.target.closest("[data-range]");
  if (!button) return;
  if (button.dataset.range === "custom") chooseDates();
    else route({range:button.dataset.range, bucket:"", since:"", until:"", page:1});
};
$("cancel-dates").onclick = () => $("dates").close();
$("date-form").oninput = () => $("date-to").setCustomValidity("");
$("date-form").onsubmit = event => {
  event.preventDefault();
  const from = $("date-from").value, to = $("date-to").value;
  if (from > to) {
    $("date-to").setCustomValidity("Choose an end date on or after the start date.");
    $("date-to").reportValidity();
    return;
  }
  $("dates").close();
  route({range:"custom",from,to,bucket:"",since:"",until:"",page:1});
};
$("group").onchange = e => {
  group = e.target.value;
  remember("quotahawk.group",group);
  if (report?.groups) renderRankings(report,group,metric);
};
$("metrics").onclick = event => {
  const button = event.target.closest("[data-metric]");
  if (!button || !report?.series) return;
  metric = button.dataset.metric;
  remember("quotahawk.metric",metric);
  renderChart(report.series,metric);
  renderRankings(report,group,metric);
};
$("activity").onclick = e => {
  const b = e.target.closest("[data-bucket]");
  if (b && !b.hasAttribute("aria-disabled")) {
    route({tab:"sessions", bucket:b.dataset.bucket, page:1, sort:metricSort[metric]});
  }
};
function showHint(e) {
  if (report?.series) chartHint(e.target.closest("[data-bucket]"), report.series, metric);
}
$("activity").onmouseover = $("activity").onfocusin = showHint;
$("activity").onmouseleave = $("activity").onfocusout = () => chartHint(null,[],metric);
$("volume").onclick = e => {
  if (e.target.closest("[data-compare]")) route({tab:"analytics"});
  if (e.target.closest("[data-price-guide]")) openPriceGuide();
};
$("analysis-mode").onchange = () => {
  const key = {tokens:"total", timing:"first", cost:"api"}[$("analysis-mode").value];
  analysisSort = {key, ascending:false};
  put($("analysis-table"), '<div class="empty">Reading local records…</div>');
  refresh();
};
$("dimensions").onclick = e => {
  const button = e.target.closest("[data-group]");
  if (!button || !report?.groups) return;
  dimension = button.dataset.group;
  if (Boolean(timings) === ($("analysis-mode").value === "timing")) {
    renderAnalysis(report,dimension,analysisSort,timings);
  }
};
function drillDown(e) {
  const row = e.target.closest("[data-dimension]");
  if (!row) return;
  const sort = state.tab === "overview" ? metricSort[metric] : row.dataset.costSort || "tokens";
  route({tab:"sessions", [row.dataset.dimension]:row.dataset.id, page:1, sort});
}
$("projects").onclick = drillDown;
$("analysis-table").onclick = e => {
  if (e.target.closest("[data-price-guide]")) return openPriceGuide();
  const slow = e.target.closest("[data-slow-id]");
  if (slow) {
    sessionParams = query(false);
    sessionParams.set("id",slow.dataset.slowId);
    sessionParams.set("turnSort","ttft");
    sessionParams.set("turnPage",1);
    sessionLabel = label();
    turnParams = new URLSearchParams(sessionParams);
    turnParams.set("turn",slow.dataset.slowTurn);
    showDrawer("Turn details","activity",'<div class="empty">Loading turn…</div>');
    loadTurn(1,true);
    return;
  }
  const button = e.target.closest("[data-order]");
  if (!button) return drillDown(e);
  const key = button.dataset.order;
  analysisSort = {key, ascending:analysisSort.key === key ? !analysisSort.ascending : key === "name"};
  renderAnalysis(report, dimension, analysisSort, timings);
};
$("calendar").onkeydown = moveDay;
$("calendar").onmouseover = $("calendar").onfocusin = e => calendarHint(e.target.closest("[data-day]"),calendar);
$("calendar").onmouseleave = $("calendar").onfocusout = () => calendarHint(null,calendar);
$("calendar").onclick = event => {
  const day = event.target.closest("[data-day]")?.dataset.day;
  if (day) route({tab:"sessions",range:"custom",from:day,to:day,page:1,sort:"tokens"});
};
$("query").oninput = e => {
  const value = e.target.value;
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => route({q:value,page:1},true), 220);
};
for (const [id,key] of [["workspace-filter","project"],["model-filter","model"],["client-filter","client"],
                        ["effort-filter","effort"],["speed-filter","speed"],["sort-filter","sort"]]) {
  $(id).onchange = e => route({[key]:e.target.value, q:$("query").value, page:1});
}
$("clear-filters").onclick = () => route({project:"",model:"",client:"",effort:"",speed:"",q:"",bucket:"",since:"",until:"",page:1});
$("prev").onclick = () => route({page:listing.page - 1});
$("next").onclick = () => route({page:listing.page + 1});
for (const id of ["recent","session-table"]) {
  $(id).onclick = e => {
    const row = e.target.closest("[data-session]");
    if (row) openDetail(row.dataset.session);
  };
}
$("live").onclick = e => {
  if (e.target.closest("[data-more-live], [data-fold-live]")) {
    if (e.target.closest("[data-fold-live]")) {
      foldedLive = !foldedLive;
      remember("quotahawk.foldLive",foldedLive ? "yes" : "no");
    } else expandedLive = !expandedLive;
    renderLive(report.activity,report.activities,expandedLive,foldedLive);
    return;
  }
  const button = e.target.closest("[data-live]");
  if (button) openDetail(button.dataset.live,true);
};
$("quota").onclick = e => {
  if (e.target.closest("[data-daily]")) return $("daily-use").click();
  if (e.target.closest("[data-five-hours]")) {
    route({range:"5h",bucket:"",since:"",until:"",page:1});
    return;
  }
  const button = e.target.closest("[data-pace]");
  if (button) openPace(button.dataset.pace);
};
$("close-detail").onclick = () => $("drawer").close();
$("drawer").onclose = () => {
  sessionParams = null;
  sessionCheck = null;
  turnParams = inspectedTurn = null;
  paceSelection = null;
  detailRequest?.abort();
};
$("drawer").oncancel = event => {
  if (turnParams) {
    event.preventDefault();
    backToSession();
  }
};
$("drawer").onclick = event => {
  if (event.target === $("drawer") && event.clientX < $("drawer").getBoundingClientRect().left) $("drawer").close();
  const row = event.target.closest("[data-turn]");
  if (row) {
    turnParams = new URLSearchParams(sessionParams);
    turnParams.delete("turnSort");
    turnParams.delete("turnPage");
    turnParams.set("turn",row.dataset.turn);
    loadTurn(1,true);
    return;
  }
  const button = event.target.closest("button");
  if (!button) return;
  if (button.id === "check-session") return checkSession();
  if (button.hasAttribute("data-back-session")) return backToSession();
  if (button.hasAttribute("data-alert-settings")) return openSettings();
  if (button.dataset.basis) {
    paceSelection.basis = button.dataset.basis;
    refreshPace();
    return;
  }
  if (button.dataset.eventPage) return loadTurn(Number(button.dataset.eventPage));
  if (button.classList.contains("trace-jump") && inspectedTurn) {
    const fraction = Math.max(0, Math.min(1,event.offsetX / button.clientWidth));
    const eventIndex = Math.round((1 - fraction) * (inspectedTurn.events - 1));
    return loadTurn(1 + Math.floor(eventIndex / inspectedTurn.pageSize));
  }
  if (button.dataset.turnPage) loadDetail(Number(button.dataset.turnPage));
  if (button.dataset.slot) openPace(button.dataset.slot);
  if (button.hasAttribute("data-pace-sessions")) {
    const {selected, slot, basis} = paceSelection;
    const forecast = currentPace(selected,selected.windows[slot],basis);
    if (!forecast) return refreshPace();
    const since = forecast.startAt;
    route({tab:"sessions", range:"all", since, until:selected.ts, page:1, sort:"uncached"});
  }
  if (button.hasAttribute("data-reset-pace")) {
    $("pace-slider").value = 100;
    updatePlan(100);
  }
};
$("detail").oninput = event => {
  if (event.target.id === "pace-slider") updatePlan(Number(event.target.value));
};
$("detail").onchange = event => {
  if (event.target.id === "turn-sort") {
    sessionParams.set("turnSort",event.target.value);
    loadDetail(1);
  }
};
window.addEventListener("hashchange",activate);
window.addEventListener("resize", () => {
  if (report?.series && state.tab === "overview") renderChart(report.series,metric);
});
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
setInterval(() => {
  if (!document.hidden) tickClocks(document);
  if (pip && !pip.closed) tickClocks(pip.document);
}, 1000);
theme(storage("quotahawk.theme","dark"));
await connectDashboard();
