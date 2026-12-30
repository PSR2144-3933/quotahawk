export const $ = (id) => document.getElementById(id);
export const html = (value) => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[c]));
const compactFormat = new Intl.NumberFormat(undefined, {notation: "compact", maximumSignificantDigits: 3});
const exactFormat = new Intl.NumberFormat();
export const short = n => compactFormat.format(n);
export const exact = n => exactFormat.format(n);
export const pct = n => Number(n.toFixed(1)) + "%";
export const cacheHit = row => row.input ? Math.min(100, 100 * row.cached / row.input) : null;
export const ratio = value => value == null ? "—" : pct(value);
export const clock = ts => new Date(ts * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
export const stamp = ts => new Date(ts * 1000).toLocaleString([], {
  month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"
});
export const rangeNames = {"5h": "Last 5 hours", today: "Today", "7d": "Last 7 days", "30d": "Last 30 days", all: "All time", custom: "Custom dates"};
export const groupNames = {project: "Workspace", model: "Model", client: "Client", effort: "Effort", speed: "Speed"};

const icons = {
  tools:'<rect x="3" y="3" width="7" height="7" rx="2"/><rect x="14" y="3" width="7" height="7" rx="2"/><rect x="3" y="14" width="7" height="7" rx="2"/><path d="M17.5 14v7M14 17.5h7"/>',
  bolt:'<path d="M13 2 4 14h7l-1 8 10-13h-8z" fill="currentColor"/>',
  info:'<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 7.5v.5"/>',
  bell:'<path d="M5.5 9a6.5 6.5 0 0 1 13 0c0 5 2.5 6 2.5 8H3c0-2 2.5-3 2.5-8ZM9.5 20a3 3 0 0 0 5 0"/>',
  settings:'<path d="M3 6h9m5 0h4M3 12h4m5 0h9M3 18h10m5 0h3"/><circle cx="14.5" cy="6" r="2.4"/><circle cx="9.5" cy="12" r="2.4"/><circle cx="15.5" cy="18" r="2.4"/>',
  calendar:'<rect x="3" y="5" width="18" height="16" rx="3"/><path d="M8 3v4m8-4v4M3 10h18M7 14h2m3 0h2m-7 3h2"/>',
  pulse:'<path d="M2 12h5l3-8 4 16 3-8h5"/>',
  right:'<path d="m9 6 6 6-6 6"/>',
  sort:'<path d="M8 3v18m-4-4 4 4 4-4M16 21V3m-4 4 4-4 4 4"/>',
  gauge:'<path d="M3 18a9 9 0 1 1 18 0M12 14l4-5"/><circle cx="12" cy="15" r="1.5"/>',
  layers:'<path d="m12 3 9 5-9 5-9-5zM3 12l9 5 9-5M3 16l9 5 9-5"/>',
  activity:'<path d="M3 18v-4m5 4V9m5 9V5m5 13v-7"/>',
  folder:'<path d="M3 7V5a1 1 0 0 1 1-1h5l2 3h9a1 1 0 0 1 1 1v11H3z"/>',
  terminal:'<rect x="3" y="4" width="18" height="16" rx="3"/><path d="m7 9 3 3-3 3m6 0h4"/>',
  focus:'<rect x="3" y="4" width="18" height="16" rx="3"/><rect x="11" y="11" width="7" height="6" rx="1"/>',
  sun:'<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M19 5l-1.5 1.5m-11 11L5 19"/>',
  moon:'<path d="M20 15a8.5 8.5 0 0 1-11-11 8.5 8.5 0 1 0 11 11z"/>',
  refresh:'<path d="M20 7v5h-5M4 17v-5h5m10.8-.5a8 8 0 0 0-14-4M4.2 12.5a8 8 0 0 0 14 4"/>',
  download:'<path d="M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4"/>',
  arrow:'<path d="M4 12h15m-6-6 6 6-6 6"/>', close:'<path d="m6 6 12 12M18 6 6 18"/>',
  search:'<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/>',
  database:'<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v13c0 4 16 4 16 0V5M4 12c0 4 16 4 16 0"/>',
  history:'<path d="M3 6v5h5m-5 0a9 9 0 1 1 1 6m8-11v6l3 2"/>',
  trend:'<path d="m3 17 6-6 4 4 8-10m-6 0h6v6"/>'
};
export const icon = name => `<svg class="ico" width="17" height="17" viewBox="0 0 24 24" aria-hidden="true">${icons[name]}</svg>`;
document.querySelectorAll("[data-icon]").forEach(el => el.innerHTML = icon(el.dataset.icon));

// Keep keyboard focus when live polling changes values around an interactive control.
const previous = new WeakMap();
export function put(element, markup) {
  if (previous.get(element) === markup) return;
  const active = element.ownerDocument.activeElement;
  const focusKey = element.contains(active) ? active?.dataset?.focusKey : null;
  element.innerHTML = markup;
  previous.set(element, markup);
  if (focusKey) {
    const restored = Array.from(element.querySelectorAll("[data-focus-key]"))
      .find(control => control.dataset.focusKey === focusKey);
    restored?.focus({preventScroll: true});
  }
}

export function storage(key, fallback) {
  try {
    const value = localStorage.getItem(key);
    if (value !== null) return value;
    // Import only known display preferences from the private preview.
    const previous = localStorage.getItem(key.replace(/^quotahawk\./,"headroom."));
    if (previous !== null) remember(key,previous);
    return previous ?? fallback;
  } catch {
    return fallback;
  }
}

export function remember(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch {
    // Local monitor controls also work when browser storage is disabled.
  }
}

export function duration(seconds) {
  const minutes = Math.ceil(Math.max(0, seconds) / 60);
  if (minutes < 60) return `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h${minutes % 60 ? " " + minutes % 60 + "m" : ""}`;
  return `${Math.floor(hours / 24)}d${hours % 24 ? " " + hours % 24 + "h" : ""}`;
}
export function ago(ts) {
  const age = Math.max(0, Date.now() / 1000 - ts);
  return age < 60 ? "just now" : `${duration(Math.floor(age / 60) * 60)} ago`;
}
export function windowName(slot, minutes) {
  if (!minutes) return slot === "primary" ? "Primary window" : "Secondary window";
  if (minutes === 10080) return "Weekly window";
  if (minutes % 1440 === 0) return `${minutes / 1440}-day window`;
  return minutes % 60 === 0 ? `${minutes / 60}-hour window` : `${minutes}-minute window`;
}

export function localISO(day = new Date()) {
  return [day.getFullYear(), String(day.getMonth() + 1).padStart(2, "0"), String(day.getDate()).padStart(2, "0")].join("-");
}

export function localDay(iso) {
  const [year, month, day] = iso.split("-").map(Number);
  return new Date(year, month - 1, day || 1, 12);
}

export function formatDay(iso, withYear = false) {
  return localDay(iso).toLocaleDateString(undefined, {
    month: "short", day: "numeric", year: withYear ? "numeric" : undefined
  });
}

export function spanLabel(first, last) {
  if (first === last) return formatDay(first, true);
  const differentYear = first.slice(0, 4) !== last.slice(0, 4);
  return formatDay(first, differentYear) + " – " + formatDay(last, true);
}

export function bucketLabel(key, full = false) {
  if (/^q\d{1,12}$/.test(key)) {
    const start = Number(key.slice(1));
    return full ? `${stamp(start)} – ${clock(start + 900)}` :
      new Date(start*1000).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
  }
  const [day, hour] = key.split(" ");
  if (hour !== undefined) return full ? formatDay(day) + " · " + hour + ":00" : hour + "h";
  if (day.length === 7) return localDay(day).toLocaleDateString(undefined, {month: "short", year: "2-digit"});
  return formatDay(day, full);
}

export function setPressed(id, key, value) {
  $(id).querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset[key] === value)));
}

export function showDrawer(title, symbol, content) {
  $("drawer-label").innerHTML = icon(symbol) + html(title);
  $("detail").innerHTML = content;
  if (!$("drawer").open) $("drawer").showModal();
  $("drawer").scrollTop = 0;
}

export function contextPercent(row) {
  return row.capacity && row.context != null ? 100 * row.context / row.capacity : null;
}

export function ms(value) {
  if (value == null) return "—";
  if (value < 1000) return Math.round(value) + " ms";
  if (value < 60000) return Number((value / 1000).toFixed(1)) + " s";
  const seconds = Math.floor(value / 1000);
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return minutes + "m " + seconds % 60 + "s";
  return Math.floor(minutes / 60) + "h " + minutes % 60 + "m";
}
