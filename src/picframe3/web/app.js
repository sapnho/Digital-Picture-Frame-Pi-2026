/* picframe3 web UI — no build step, no framework, no external requests. */
"use strict";

const $ = (sel) => document.querySelector(sel);
const api = async (path, options) => {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return res.status === 204 ? null : res.json();
};
let send = (action, payload = {}) =>
  api("/api/command", { method: "POST", body: JSON.stringify({ action, ...payload }) });

let state = null;
let currentId = null;
let dragging = false;

/* ---------------------------------------------------------------- tabs */
document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((t) => t.classList.remove("is-active"));
    document.querySelectorAll(".view").forEach((v) => v.classList.remove("is-active"));
    tab.classList.add("is-active");
    $(`#view-${tab.dataset.view}`).classList.add("is-active");
    if (tab.dataset.view === "library") { loadLibrary(); loadUploadInfo(); refreshFolderLists(); }
    if (tab.dataset.view === "removed") loadRemoved();
    if (tab.dataset.view === "settings") loadSettings();
  });
});

/* ------------------------------------------------------------- controls */
$("#prev").onclick = () => send("previous");
$("#next").onclick = () => send("next");
$("#pause").onclick = () => send("toggle_pause");
$("#power").onclick = () => send("display_toggle");
/* Both halves of one button: reveal the caption for viewer.peek_seconds, or
   take it away again now. A frame configured with `text_seconds: 0` writes
   nothing until this is pressed. */
$("#caption").onclick = () => send(state?.show_info ? "info_hide" : "info_show");
$("#del").onclick = async () => {
  if (!confirm("Move this picture out of the library?")) return;
  try {
    await send("delete");
  } catch (err) {
    // The one action the owner can switch off for the network (http.allow_delete).
    // Saying so beats a button that appears to do nothing.
    $("#saved").textContent =
      "Removing pictures over the network is switched off — see Settings, " +
      "Web interface, “Remove pictures from the network”.";
  }
};
$("#rescan").onclick = () => send("rescan");

/* The frame has no desktop and so no screenshot tool; it reads its own
   framebuffer back instead. Useful when something looks wrong on the wall. */
let liveUrl = null;
/* The preview box takes the shape of whatever is in it -- the thumbnail or a
   live screenshot -- and an upright picture gets the smaller portrait size. */
$("#preview").addEventListener("load", (e) => {
  const { naturalWidth: w, naturalHeight: h } = e.target;
  if (!w || !h) return;
  const stage = e.target.closest(".stage");
  stage.style.setProperty("--ar", (w / h).toFixed(4));
  stage.classList.toggle("is-portrait", h > w);
});

$("#shot").onclick = async () => {
  const button = $("#shot");
  if (liveUrl) return showThumbnail();
  button.disabled = true;
  button.textContent = "Capturing…";
  try {
    const res = await fetch("/api/screenshot", { cache: "no-store" });
    if (!res.ok) throw new Error(await res.text());
    liveUrl = URL.createObjectURL(await res.blob());
    const img = $("#preview");
    img.src = liveUrl;
    img.hidden = false;
    $("#preview-empty").hidden = true;
    $("#live-badge").hidden = false;
    button.textContent = "Show thumbnail";
  } catch (err) {
    button.textContent = "Screenshot failed";
    setTimeout(() => (button.textContent = "Screenshot"), 2500);
  } finally {
    button.disabled = false;
  }
};

function showThumbnail() {
  if (liveUrl) URL.revokeObjectURL(liveUrl);
  liveUrl = null;
  currentId = null;              // force render() to reload the thumbnail
  $("#live-badge").hidden = true;
  $("#shot").textContent = "Screenshot";
  if (state) render(state);
}

const brightness = $("#brightness");
brightness.oninput = () => ($("#brightness-out").textContent = `${brightness.value}%`);
brightness.onchange = () => send("brightness", { value: brightness.value / 100 });

const interval = $("#interval");
interval.oninput = () => ($("#interval-out").textContent = interval.value);
interval.onchange = () =>
  send("set_config", { key: "slideshow.interval", value: Number(interval.value) });

document.addEventListener("keydown", (e) => {
  if (/^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
  const map = { ArrowRight: "next", ArrowLeft: "previous", " ": "toggle_pause", p: "toggle_pause" };
  if (map[e.key]) { e.preventDefault(); send(map[e.key]); }
});

/* A thumbnail URL that changes when the picture behind it does.  Ids are
   SQLite rowids: reindex the library and id 59 is a different photograph, so
   a URL of `/photo/59/thumb` alone is cached by the browser for a day and
   then drawn beside the caption of whatever holds that id now.  The file's
   mtime in the query string is what makes the cached copy safe. */
function thumbKey(p) {
  return `${p.id}:${Math.round(p.mtime || 0)}`;
}

function thumbUrl(p) {
  return `/api/library/photo/${p.id}/thumb?v=${Math.round(p.mtime || 0)}`;
}

/* ---------------------------------------------------------------- state */
function render(next) {
  state = next;
  $("#live").classList.toggle("on", !!state.running);
  const d = state.display || {};
  // The frame's own name, so that several frames (or tabs) can be told apart.
  const brand = d.hostname || "Picture Frame";
  if ($("#brand-name").textContent !== brand) {
    $("#brand-name").textContent = brand;
    document.title = d.hostname ? `${d.hostname} \u00b7 Picture Frame` : "Picture Frame";
  }
  $("#display-info").textContent = d.width
    ? `${d.screen ? `Screen ${d.screen} · ` : ""}${d.width}×${d.height} · ${d.refresh_hz}Hz · ${d.backend}`
    : "";
  // Two screens on one Pi: each page links to the other one's.
  const other = $("#other-screen");
  if (d.screen && d.other_port) {
    other.href = `${location.protocol}//${location.hostname}:${d.other_port}/`;
    other.textContent = `Screen ${d.screen === 1 ? 2 : 1} →`;
    other.hidden = false;
  } else {
    other.hidden = true;
  }

  const cur = state.current || {};
  if (liveUrl) {
    // a captured frame is on display; leave it alone until dismissed
  } else if (cur.id && thumbKey(cur) !== currentId) {
    // Keyed on the file, not on the id: an id is a SQLite rowid and a rescan
    // hands it to a different picture, which the browser would then answer
    // from its own cache -- yesterday's photograph under today's caption.
    currentId = thumbKey(cur);
    const img = $("#preview");
    img.src = thumbUrl(cur);
    img.hidden = false;
    $("#preview-empty").hidden = true;
  } else if (!cur.id && !liveUrl) {
    $("#preview").hidden = true;
    $("#preview-empty").hidden = false;
    currentId = null;
    const stage = $("#preview").closest(".stage");
    stage.style.removeProperty("--ar");
    stage.classList.remove("is-portrait");
  }

  $("#title").textContent = cur.title || cur.basename || "—";
  const bits = [];
  if (cur.taken_at) bits.push(new Date(cur.taken_at * 1000).toLocaleDateString(undefined,
    { day: "numeric", month: "long", year: "numeric" }));
  if (cur.location) bits.push(cur.location);
  if (cur.folder) bits.push(cur.folder.split("/").pop());
  $("#subtitle").textContent = bits.join("  ·  ");

  const FIT_WORDS = {
    cover: "cropped to fill the screen",
    contain: "whole, on a plain background",
    blur: "whole, on a blurred background",
    mat: "whole, in a mat",
    pan: "whole, moving from edge to edge",
  };
  const chips = [];
  if (cur.shown_as) chips.push(`Shown ${FIT_WORDS[cur.shown_as] || cur.shown_as}`);
  if (cur.caption) chips.push(cur.caption);
  // Pixel size, because "why was this cropped?" is nearly always answered by
  // comparing the picture's shape with the panel's.
  if (cur.width && cur.height) chips.push(`${fmt(cur.width)} × ${fmt(cur.height)}`);
  if (cur.model) chips.push([cur.make, cur.model].filter(Boolean).join(" ").replace(/^(\S+) \1/, "$1"));
  if (cur.f_number) chips.push(`f/${cur.f_number}`);
  if (cur.exposure_time) chips.push(cur.exposure_time);
  if (cur.iso) chips.push(`ISO ${cur.iso}`);
  if (cur.focal_length) chips.push(`${cur.focal_length}mm`);
  (cur.tags || []).forEach((t) => chips.push(`#${t}`));
  /* AI tags come after the file's own, marked, each with a way to take a
     wrong one off: an assistant's guess should never look like something the
     owner wrote into the photograph. */
  const aiChips = (cur.ai_tags || []).map((t) =>
    `<li class="ai-tag" title="Tagged by an AI assistant">✦ ${escapeHtml(t.name)}` +
    `<button type="button" data-ai-tag="${Number(t.id)}" aria-label="Not in this picture: ` +
    `take ${escapeHtml(t.name)} off" title="Not in this picture: take this AI tag off">×</button></li>`);
  $("#exif").innerHTML = chips.map((c) => `<li>${escapeHtml(c)}</li>`).join("") +
    aiChips.join("");
  $("#exif").querySelectorAll("[data-ai-tag]").forEach((button) => {
    button.onclick = async () => {
      button.closest("li").remove();
      await api("/api/ai-tags/remove", { method: "POST",
        body: JSON.stringify({ id: cur.id, tag: Number(button.dataset.aiTag) }) });
    };
  });

  $("#pause").textContent = state.paused ? "Resume" : "Pause";
  $("#power").textContent = state.display_on ? "Screen off" : "Screen on";
  $("#caption").textContent = state.show_info ? "Hide caption" : "Show caption";

  if (!dragging) {
    brightness.value = Math.round((state.brightness ?? 1) * 100);
    $("#brightness-out").textContent = `${brightness.value}%`;
    interval.value = Math.round(state.interval ?? 180);
    $("#interval-out").textContent = interval.value;
  }

  drawProgress();
  if (SCHEMA) preview();

  renderRestartNotice();
  if (openJob === "motion") drawMotion();
  // No systemd, no power-off: a button that could only ever report a failure
  // is worse than no button.
  $("#shutdown").hidden = state.can_shutdown === false;
  renderUpdate();

  const filters = state.filters || {};
  if (filterHasLanded(filters)) {
    previewing = false;
    if (gridWaiting) { gridWaiting = false; loadLibrary(); }
  }
  const pill = $("#filter-count");
  if (pill && !previewing) {
    const total = (state.library || {}).files || 0;
    pill.textContent = filters.active
      ? `${fmt(state.playlist_size)} of ${fmt(total)} pictures`
      : `all ${fmt(total)} pictures`;
    pill.className = filters.active ? "pill is-filtered" : "pill";
  }
  showFilter(filters);

  const lib = state.library || {};
  const gone = state.removed || {};
  $("#stats").innerHTML = [
    ["Pictures", fmt(lib.files)],
    ["Videos", fmt(lib.videos)],
    ...(gone.count ? [["Removed", fmt(gone.count)]] : []),
    ["In playlist", fmt(state.playlist_size)],
    ["Round", `${fmt(state.playlist_round)} · ${fmt(state.playlist_remaining)} left`],
    ["Times shown", lib.shown_max === lib.shown_min
      ? fmt(lib.shown_min) : `${fmt(lib.shown_min)}–${fmt(lib.shown_max)}`],
    ["Next in", state.paused ? "paused" : `${Math.round(state.next_change_in || 0)}s`],
    ["Frame rate", `${state.fps ?? 0}/s`],
    ["Uptime", duration(state.uptime)],
    ...healthTiles(state.health || {}),
  ].map(([k, v, cls]) => `<div${cls ? ` class="${cls}"` : ""}><dt>${k}</dt><dd>${v}</dd></div>`)
    .join("");
}

/* How the Pi itself is doing.  Every reading is optional: a machine that
   cannot measure its own temperature shows no temperature tile rather than a
   tile reading "—", and the row simply gets shorter. */
function healthTiles(h) {
  const tiles = [];
  if (h.cpu_temp != null)
    tiles.push(["CPU temperature", `${h.cpu_temp.toFixed(1)} °C`,
                h.cpu_temp >= 80 ? "warn" : ""]);
  if (h.cpu_percent != null) tiles.push(["CPU load", `${h.cpu_percent}%`]);
  if (h.memory_percent != null) tiles.push(["Memory used", `${h.memory_percent}%`]);
  if (h.disk_free != null)
    tiles.push(["Free space", `${(h.disk_free / 1073741824).toFixed(1)} GiB`,
                h.disk_free < 536870912 ? "warn" : ""]);
  // Worth its own tile only when there is something to say: an undervoltage
  // flag the firmware set at 3am is the whole reason for measuring at all.
  if (h.undervoltage || h.undervoltage_since_boot)
    tiles.push(["Power supply", h.undervoltage ? "undervoltage" : "dip recorded",
                "warn"]);
  return tiles;
}

[brightness, interval].forEach((el) => {
  el.addEventListener("pointerdown", () => (dragging = true));
  el.addEventListener("pointerup", () => setTimeout(() => (dragging = false), 400));
});

/* ------------------------------------------------------------ streaming */
function connect() {
  const es = new EventSource("/api/events");
  es.onmessage = (e) => { try { render(JSON.parse(e.data)); } catch (_) {} };
  es.onerror = () => {
    $("#live").classList.remove("on");
    es.close();
    setTimeout(connect, 3000);
  };
}
connect();
api("/api/state").then(render).catch(() => {});
api("/api/config/schema").then(drawKeys).catch(() => {});

/* -------------------------------------------------------------- keys */
/* Which key does what, read from the frame's own keymap, so a changed key
   shows up here too (issue #2). Hidden when the keyboard is switched off. */
const KEY_ACTIONS = {
  next: "next", previous: "previous", pause: "pause / carry on",
  toggle_pause: "pause / carry on", resume: "carry on",
  display_toggle: "screen on/off", info_toggle: "caption",
  clock_toggle: "clock", delete: "remove picture", quit: "quit",
};
const KEY_NAMES = {
  RIGHT: "→", LEFT: "←", UP: "↑", DOWN: "↓", SPACE: "Space",
  DELETE: "Del", ESC: "Esc", ENTER: "Enter", BACKSPACE: "⌫",
};
function schemaValue(schema, key) {
  for (const section of (schema && schema.sections) || []) {
    for (const field of section.fields || []) {
      if (field.key === key) return field.value;
    }
  }
  return undefined;
}
function drawKeys(schema) {
  const box = $("#keys");
  const keymap = schemaValue(schema, "input.keymap");
  if (schemaValue(schema, "input.keyboard") === false || !keymap) {
    box.hidden = true;
    return;
  }
  const parts = Object.entries(keymap).map(([action, keys]) => {
    const names = (Array.isArray(keys) ? keys : [keys]).map((k) => {
      const name = String(k).toUpperCase().replace(/^KEY_/, "");
      return `<kbd>${escapeHtml(KEY_NAMES[name] || name)}</kbd>`;
    });
    return `<span>${names.join(" ")} ${escapeHtml(KEY_ACTIONS[action] || action)}</span>`;
  });
  box.innerHTML = `<span class="keys-head">Keyboard</span> ${parts.join("")}`;
  box.hidden = parts.length === 0;
}
/* The bar measures the time left against the slide's own length -- the
   interval for a photograph, the film's length for a video -- not always
   against the interval (issue #15). Between pushes from the frame it counts
   down by itself, but not for a video: a film that plays slower than real
   time reports its own time left, and counting down past that made the bar
   creep forward and jump back on every update. */
function slideLength() {
  return state.slide_length > 0 ? state.slide_length : state.interval;
}
function drawProgress() {
  const length = slideLength();
  const pct = length > 0
    ? 100 * (1 - Math.min(1, Math.max(0, state.next_change_in || 0) / length)) : 0;
  $("#progress-bar").style.width = `${pct}%`;
}
setInterval(() => {
  if (!state || state.paused || (state.video && state.video.playing)) return;
  state.next_change_in = Math.max(0, (state.next_change_in || 0) - 1);
  drawProgress();
}, 1000);

/* --------------------------------------------------------------- filter */
/* Everything in this panel changes what the frame shows, not what the grid
   shows.  Typing counts (a preview, cheap, applies nothing); leaving a box or
   picking from a dropdown applies.  Applying mid-keystroke would send the
   picture on the wall somewhere new on every letter. */

const FILTER_FIELDS = () => document.querySelectorAll("[data-filter]");
let filterTimer = null;
let filterKnown = false;      // the option lists are fetched once
let previewing = false;       // an edit that has not been applied yet
let gridWaiting = false;      // a grid reload waiting for the frame to catch up

function filterPatch() {
  const patch = {};
  FILTER_FIELDS().forEach((el) => {
    patch[el.dataset.filter] = el.type === "checkbox" ? el.checked : el.value.trim();
  });
  return patch;
}

async function applyFilter(patch) {
  clearTimeout(filterTimer);
  previewing = false;
  // Both flags before the request, not after it: the frame usually publishes
  // the new state before the POST has even been read back here, and a flag
  // set after that would never be looked at again.  The grid is then
  // reloaded when the state says the filter has landed, rather than after a
  // guessed delay -- a race the slow case always loses.
  gridWaiting = true;
  // Narrowing the slideshow and then browsing the whole library is not what
  // anyone means; "show everything" puts the grid back too.
  $("#only-selected").checked = !(patch && patch.reset);
  await api("/api/filters", {
    method: "POST",
    body: JSON.stringify(patch || filterPatch()),
  });
}

/* Has the frame caught up with what the panel is asking for? */
function filterHasLanded(f) {
  const panel = filterPatch();
  const folderMatches = f.folder_choice === "(other)"
    ? true : (f.subfolder || "") === panel.folder;
  return folderMatches
    && (f.tags_text || "") === panel.tags
    && !!f.tags_match_all === panel.tags_match_all
    && (f.location_contains || "") === panel.location
    && (f.date_from_text || "") === panel.date_from
    && (f.date_to_text || "") === panel.date_to;
}

async function previewFilter() {
  const pill = $("#filter-count");
  // Nothing to preview when the frame is already showing exactly this: the
  // applied count is the better thing to be looking at.
  if (state && filterHasLanded(state.filters || {})) return;
  try {
    const { matching } = await api("/api/filters/preview", {
      method: "POST", body: JSON.stringify(filterPatch()),
    });
    previewing = true;
    pill.textContent = `${fmt(matching)} would be showing`;
    pill.className = "pill is-preview";
  } catch (_) { /* the applied count comes back on the next state anyway */ }
}

FILTER_FIELDS().forEach((el) => {
  el.addEventListener("change", () => applyFilter());
  if (el.type === "text") {
    el.addEventListener("input", () => {
      clearTimeout(filterTimer);
      filterTimer = setTimeout(previewFilter, 300);
    });
  }
});

/* The rolling date windows.  The buttons send the rule -- "the last 7 days" --
   and never the two dates it happens to resolve to today, which is what keeps
   the filter honest a month later. */
async function loadDateWindows() {
  const holder = $("#f-windows");
  if (!holder || holder.dataset.filled) return;
  holder.dataset.filled = "1";
  let windows = [];
  try {
    windows = await api("/api/date-windows");
  } catch (_) { return; }
  windows.forEach((w) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn";
    button.dataset.window = w.name;
    button.textContent = w.label;
    button.onclick = () => applyFilter({ date_window: w.name });
    holder.appendChild(button);
  });
}

function showDateWindow(active) {
  document.querySelectorAll("#f-windows [data-window]").forEach((button) => {
    const on = button.dataset.window === (active || "all");
    button.classList.toggle("is-on", on);
    button.setAttribute("aria-pressed", on ? "true" : "false");
  });
}
$("#f-reset").onclick = () => applyFilter({ reset: true });
$("#only-selected").addEventListener("change", loadLibrary);
$("#more").addEventListener("click", () => loadLibrary(true));

function drawLibraryCount() {
  if (!state) return;
  const total = (state.library && state.library.files) || 0;
  const showing = state.playlist_size || 0;
  const filtered = !!(state.filters && state.filters.active);
  $("#library-count").textContent =
    `${fmt(libraryOffset)} shown here · ${fmt(total)} in the library · ` +
    (filtered ? `the frame is showing ${fmt(showing)} of them (a filter is set)`
              : "the frame is showing all of them");
}

/* The folder lists are filled when the Library opens, and a folder that comes
   into being later -- the first upload, the first picture mailed in -- was not
   in them until the page was reloaded.  This reads both again and keeps what
   is chosen. */
function fillFilterFolders(rows) {
  const target = $("#f-folder");
  const chosen = target.value;
  while (target.options.length > 1) target.remove(1);
  rows.forEach((row) => {
    const option = document.createElement("option");
    option.value = row.name;
    option.textContent = `${row.name} (${fmt(row.count)})`;
    target.appendChild(option);
  });
  target.value = chosen;
}
async function fillGridFolders() {
  const target = $("#folder");
  const chosen = target.value;
  const folders = await api("/api/library/folders");
  while (target.options.length > 1) target.remove(1);
  folders.forEach((f) => {
    const opt = document.createElement("option");
    opt.value = f.path;
    opt.textContent = `${f.path.split("/").slice(-2).join("/")} (${f.count})`;
    target.appendChild(opt);
  });
  target.value = chosen;
}
async function refreshFolderLists() {
  try {
    await fillGridFolders();
    if (filterKnown) fillFilterFolders((await api("/api/filters")).folders);
  } catch (err) { /* the lists stay as they were */ }
}

/* The panel's own contents: the folders, tags and places that exist. */
async function loadFilterOptions() {
  if (filterKnown) return;
  filterKnown = true;
  const body = await api("/api/filters");
  const fill = (selector, rows, asOption) => {
    const target = $(selector);
    rows.forEach((row) => {
      const option = document.createElement("option");
      option.value = row.name;
      if (asOption) option.textContent = `${row.name} (${fmt(row.count)})`;
      target.appendChild(option);
    });
  };
  loadDateWindows();
  fillFilterFolders(body.folders);
  fill("#f-tag-list", body.tags, false);
  fill("#f-place-list", body.locations, false);
  showFilter(body.filters);
}

/* Filters can also be changed from Home Assistant, a key press or another
   browser, so the panel follows the state document rather than only its own
   last edit.  A box being typed into is left alone. */
function showFilter(f) {
  if (!f) return;
  const set = (selector, value) => {
    const el = $(selector);
    if (el && document.activeElement !== el) el.value = value ?? "";
  };
  set("#f-folder", f.folder_choice === "(other)" ? "" : f.subfolder);
  set("#f-tags", f.tags_text);
  set("#f-place", f.location_contains);
  set("#f-from", f.date_from_text);
  set("#f-to", f.date_to_text);
  const all = $("#f-tags-all");
  if (all && document.activeElement !== all) all.checked = !!f.tags_match_all;
  showDateWindow(f.date_window);
  $("#filter").classList.toggle("is-active", !!f.active);
}

/* -------------------------------------------------------------- library */
let libraryTimer = null;
$("#search").addEventListener("input", () => {
  clearTimeout(libraryTimer);
  libraryTimer = setTimeout(() => loadLibrary(), 250);
});
$("#folder").addEventListener("change", () => loadLibrary());

const LIBRARY_PAGE = 120;
let libraryOffset = 0;

/* One page at a time, newest first, with "Show more" for the next; a count
   says how many there are, and whether the frame is showing all of them --
   with no filter set, "only the ones the frame is showing" is everything, so
   ticking it changes nothing on purpose (issue #5). */
async function loadLibrary(more) {
  if (more !== true) libraryOffset = 0;
  loadFilterOptions();
  const q = $("#search").value.trim();
  const folder = $("#folder").value;
  const onlySelected = $("#only-selected").checked;
  const params = new URLSearchParams({ limit: LIBRARY_PAGE, offset: libraryOffset, q });
  if (onlySelected) params.set("selected", "1");
  if (folder) params.set("folder", folder);
  const photos = await api(`/api/library/photos?${params}`);
  const grid = $("#grid");
  if (libraryOffset === 0) grid.innerHTML = "";
  libraryOffset += photos.length;
  $("#grid-empty").hidden = libraryOffset > 0;
  for (const p of photos) {
    const card = document.createElement("figure");
    card.className = "card";
    card.title = p.path;
    card.innerHTML =
      `<img loading="lazy" src="${thumbUrl(p)}" alt="">` +
      (p.is_video ? `<span class="badge">video</span>` : "") +
      `<figcaption>${escapeHtml(p.title || p.basename)}</figcaption>`;
    card.querySelector("img").onload = (e) => e.target.classList.add("ready");
    const aiNames = (p.ai_tags || []).map((t) => t.name).join(", ");
    card.title = `${p.path}\n` + (aiNames ? `AI tags: ${aiNames}\n` : "") +
      "Click to show it now; the slideshow then carries on as before.";
    card.onclick = () => send("jump", { id: p.id });
    grid.appendChild(card);
  }
  // A search reads one page and no more; everything else pages.
  $("#more").hidden = q !== "" || photos.length < LIBRARY_PAGE;
  drawLibraryCount();
  if ($("#folder").options.length <= 1) await fillGridFolders();
}

/* ------------------------------------------------------------ duplicates */
/* Identical files, found by the frame in a thread of its own: the page starts
   the check and asks again each second until it says it is done. Settling a
   group moves the extra copies to the Removed tab -- nothing is deleted here. */
let dupesTimer = null;

function dupesClose() {
  clearTimeout(dupesTimer);
  dupesTimer = null;
  $("#dupes").hidden = true;
}
$("#dupes-close").onclick = dupesClose;

$("#dupes-open").onclick = async () => {
  $("#dupes").hidden = false;
  $("#dupes-list").innerHTML = "";
  $("#dupes-all").hidden = true;
  $("#dupes-status").textContent = "Starting…";
  try {
    await api("/api/duplicates/scan", { method: "POST" });
  } catch (err) {
    $("#dupes-status").textContent = `Could not start the check: ${err.message}`;
    return;
  }
  dupesPoll();
};

async function dupesPoll() {
  clearTimeout(dupesTimer);
  let found;
  try {
    found = await api("/api/duplicates");
  } catch (err) {
    $("#dupes-status").textContent = `Could not read the result: ${err.message}`;
    return;
  }
  if ($("#dupes").hidden) return;
  drawDuplicates(found);
  if (found.state === "running") dupesTimer = setTimeout(dupesPoll, 1000);
}

function drawDuplicates(found) {
  const status = $("#dupes-status");
  const all = $("#dupes-all");
  const list = $("#dupes-list");
  all.hidden = true;
  if (found.state === "running") {
    status.textContent = found.total
      ? `Reading ${fmt(found.done)} of ${fmt(found.total)} files that could be copies…`
      : "Looking…";
    return;
  }
  if (found.state === "failed") {
    status.textContent = `The check failed: ${found.error || "unknown error"}`;
    return;
  }
  if (found.state !== "done") {
    status.textContent = "";
    return;
  }
  list.innerHTML = "";
  if (!found.group_count) {
    status.textContent = "No duplicates: every file in the library is different.";
    return;
  }
  const n = found.group_count;
  status.textContent =
    `${fmt(n)} picture${n === 1 ? " exists" : "s exist"} more than once: ` +
    `${fmt(found.extra_files)} extra cop${found.extra_files === 1 ? "y" : "ies"}, ` +
    `${bytes(found.wasted_bytes)} in all.` +
    (found.groups.length < n ? ` Showing the first ${fmt(found.groups.length)}.` : "") +
    (found.unreadable ? ` ${fmt(found.unreadable)} could not be read and were skipped.` : "");

  all.hidden = false;
  all.textContent = `Remove all ${fmt(found.extra_files)} extra cop${
    found.extra_files === 1 ? "y" : "ies"}`;
  all.title = "In every group the first copy stays, the way it is chosen below.";
  all.onclick = async () => {
    if (!confirm(
      `Keep one copy of each of the ${fmt(n)} pictures and move the other ` +
      `${fmt(found.extra_files)} to the Removed tab?\n\n` +
      "The copy that is selected in each group stays. You can put the others " +
      "back, or delete them for good, from the Removed tab.")) return;
    await dupesSettle({ all: true }, all);
  };

  found.groups.forEach((group, i) => list.appendChild(dupeRow(group, i)));
}

function dupeRow(group, i) {
  const row = document.createElement("article");
  row.className = "dupe";
  const first = group[0];
  const copies = group.map((f) =>
    `<label class="copy" title="${escapeHtml(f.path)}">` +
      `<input type="radio" name="dupe-${i}" value="${f.id}"${f.keep ? " checked" : ""}>` +
      `<span class="path">${escapeHtml(f.path)}</span>` +
      `<span class="when">${escapeHtml(new Date(f.mtime * 1000).toLocaleDateString())}</span>` +
    `</label>`).join("");
  row.innerHTML =
    `<span class="shot"><img loading="lazy" alt="" src="${thumbUrl(first)}"></span>` +
    `<div class="what">` +
      `<strong>${escapeHtml(first.basename)}</strong>` +
      `<div class="line">${group.length} copies, ${bytes(first.size)} each` +
        `${first.is_video ? " · video" : ""} · keep:</div>` +
      copies +
    `</div>` +
    `<div class="actions"></div>`;
  row.querySelector("img").onload = (e) => e.target.classList.add("ready");
  const button = document.createElement("button");
  button.className = "btn";
  button.type = "button";
  button.textContent = "Remove the others";
  button.title = "Keep the selected copy; move the rest to the Removed tab.";
  button.onclick = async () => {
    const keep = Number(row.querySelector("input:checked").value);
    const remove = group.map((f) => f.id).filter((id) => id !== keep);
    await dupesSettle({ groups: [{ keep, remove }] }, button);
  };
  row.querySelector(".actions").appendChild(button);
  return row;
}

async function dupesSettle(body, button) {
  const label = button.textContent;
  button.disabled = true;
  button.textContent = "Removing…";
  try {
    const result = await api("/api/duplicates/remove",
                             { method: "POST", body: JSON.stringify(body) });
    if (result.skipped && result.skipped.length) {
      const why = [...new Set(result.skipped.map((s) => s.why))].join("; ");
      alert(`${result.removed} moved, ${result.skipped.length} left where they are: ${why}.`);
    }
  } catch (err) {
    alert(`Could not remove them: ${err.message}. ` +
          "(403 means removal over the network is switched off in the settings.)");
  }
  button.disabled = false;
  button.textContent = label;
  dupesPoll();
  loadLibrary();
}

/* --------------------------------------------------------------- upload */
/* Pictures and folders dropped on the page, or chosen with a button, go to the
   frame one file per request: PUT /api/upload with the file as the body.  That
   is what gives each file its own progress and lets the rest carry on when one
   is refused.  Two at a time -- the frame is also drawing a slideshow.  The
   frame decides what is a picture, who may, and whether it is there already;
   the page only keeps out what could never be one, such as .DS_Store, so a
   dropped folder does not fill the list with refusals. */
const UPLOAD_PARALLEL = 2;
const UPLOAD_ROWS_KEPT = 50;
let uploadInfo = null;
let uploadInfoAt = 0;
let uploadQueue = [];
let uploadRunning = 0;
let uploadActive = new Set();
const uploadTotals = { saved: 0, duplicate: 0, refused: 0, skipped: 0, all: 0 };

async function loadUploadInfo() {
  try { uploadInfo = await api("/api/upload"); } catch { uploadInfo = null; }
  uploadInfoAt = Date.now();
  drawUploadBox();
}
const uploadOn = () => !!(uploadInfo && uploadInfo.enabled && !uploadInfo.error);
const extOf = (name) => { const i = name.lastIndexOf("."); return i < 0 ? "" : name.slice(i).toLowerCase(); };
const fmtMB = (n) => n >= 1048576 ? `${(n / 1048576).toFixed(n >= 10485760 ? 0 : 1)} MB`
                                  : `${Math.max(1, Math.round(n / 1024))} KB`;

function drawUploadBox() {
  const off = $("#upload-off");
  const zone = $("#dropzone");
  if (!uploadInfo) { off.hidden = true; zone.hidden = true; return; }
  if (uploadInfo.enabled && uploadInfo.error) {
    off.textContent = `Adding pictures from this page cannot be used: ${uploadInfo.error}`;
    off.hidden = false; zone.hidden = true; return;
  }
  if (!uploadInfo.enabled) {
    off.innerHTML = "Adding pictures from this page is switched off. " +
      `<button class="linkish" id="upload-settings" type="button">Switch it on in Settings</button>`;
    $("#upload-settings").onclick = () => {
      document.querySelector('.tab[data-view="settings"]').click();
      const q = $("#q");
      q.value = "upload";
      q.dispatchEvent(new Event("input", { bubbles: true }));
    };
    off.hidden = false; zone.hidden = true; return;
  }
  off.hidden = true; zone.hidden = false;
  $("#dz-note").textContent =
    `They go to ${uploadInfo.folder || "the picture folder"} on the frame, up to ` +
    `${uploadInfo.max_file_mb} MB a file. Whatever the frame has already is left out.`;
  $("#file-input").accept = "image/*," + (uploadInfo.videos ? "video/*," : "") + ".heic,.heif,.avif";
}

/* What was dropped, as {file, folder}.  The entries must be taken from the
   event before anything is awaited: the browser empties it afterwards. */
async function readEntry(entry, path, out) {
  if (entry.isFile) {
    const file = await new Promise((ok, no) => entry.file(ok, no)).catch(() => null);
    if (file) out.push({ file, folder: path });
  } else if (entry.isDirectory) {
    const here = path ? `${path}/${entry.name}` : entry.name;
    const reader = entry.createReader();
    for (;;) {                       // readEntries hands out at most 100 at a time
      const batch = await new Promise((ok, no) => reader.readEntries(ok, no)).catch(() => []);
      if (!batch.length) break;
      for (const child of batch) await readEntry(child, here, out);
    }
  }
}
async function collectDrop(dt) {
  const out = [];
  const entries = [];
  for (const item of dt.items || []) {
    const entry = item.kind === "file" && item.webkitGetAsEntry ? item.webkitGetAsEntry() : null;
    if (entry) entries.push(entry);
  }
  if (entries.length) { for (const entry of entries) await readEntry(entry, "", out); }
  else for (const file of dt.files) out.push({ file, folder: "" });
  return out;
}

function addUploads(found) {
  if (!uploadOn() || !found.length) return;
  const wanted = new Set(uploadInfo.extensions);
  const limit = uploadInfo.max_file_mb * 1048576;
  for (const { file, folder } of found) {
    if (!wanted.has(extOf(file.name))) { uploadTotals.skipped++; continue; }
    uploadTotals.all++;
    const item = { file, folder, row: null, bar: null };
    if (file.size === 0) { refuseUpload(item, "The file is empty."); continue; }
    if (file.size > limit) {
      refuseUpload(item, `${fmtMB(file.size)} is more than the ${uploadInfo.max_file_mb} MB the frame takes.`);
      continue;
    }
    uploadQueue.push(item);
  }
  $("#uplist").hidden = false;
  drawUploadSummary();
  pumpUploads();
}

function uploadRow(item) {
  if (item.row) return item.row;
  const list = $("#upitems");
  if (list.children.length >= UPLOAD_ROWS_KEPT && !item.active) return null;
  const li = document.createElement("li");
  const name = item.folder ? `${item.folder}/${item.file.name}` : item.file.name;
  li.innerHTML = `<span class="up-name"></span><span class="up-size"></span>` +
    `<span class="up-state"></span><span class="up-bar"><i></i></span>`;
  li.querySelector(".up-name").textContent = name;
  li.querySelector(".up-name").title = name;
  li.querySelector(".up-size").textContent = fmtMB(item.file.size);
  list.appendChild(li);
  item.row = li;
  item.bar = li.querySelector(".up-bar i");
  return li;
}
function upState(item, text, cls) {
  const li = uploadRow(item);
  if (!li) return;
  li.className = cls || "";
  li.querySelector(".up-state").textContent = text;
}
function refuseUpload(item, message) {
  uploadTotals.refused++;
  upState(item, message, "is-refused");
  drawUploadSummary();
}
function drawUploadSummary() {
  const t = uploadTotals;
  const finished = t.saved + t.duplicate + t.refused;
  const busy = uploadRunning > 0 || uploadQueue.length > 0;
  const bits = [];
  if (busy) {
    bits.push(`Sending ${Math.min(finished + 1, t.all)} of ${t.all}`);
  }
  const parts = [];
  if (t.saved) parts.push(`${t.saved} new`);
  if (t.duplicate) parts.push(`${t.duplicate} already on the frame`);
  if (t.refused) parts.push(`${t.refused} not used`);
  if (t.skipped) parts.push(`${t.skipped} other file${t.skipped === 1 ? "" : "s"} left out`);
  if (parts.length) bits.push(parts.join(", "));
  $("#upsummary").textContent = bits.join(" · ") || "Nothing to send";
  $("#upstop").hidden = !busy;
  $("#upclear").hidden = busy;
}

function sendUpload(item) {
  return new Promise((done) => {
    const xhr = new XMLHttpRequest();
    uploadActive.add(xhr);
    item.active = true;
    const q = new URLSearchParams({ name: item.file.name, folder: item.folder });
    upState(item, "0%", "is-sending");
    xhr.open("PUT", `/api/upload?${q}`);
    xhr.upload.onprogress = (e) => {
      if (!e.lengthComputable || !item.bar) return;
      const pct = Math.round((100 * e.loaded) / e.total);
      item.bar.style.width = `${pct}%`;
      item.row.querySelector(".up-state").textContent = `${pct}%`;
    };
    const finish = () => { uploadActive.delete(xhr); item.active = false; done(); };
    xhr.onload = () => {
      let reply = {};
      try { reply = JSON.parse(xhr.responseText); } catch { /* not JSON */ }
      if (xhr.status === 200 && reply.status === "saved") {
        uploadTotals.saved++;
        upState(item, "On the frame", "is-done");
        setTimeout(() => item.row && item.row.remove(), 1500);
      } else if (xhr.status === 200 && reply.status === "duplicate") {
        uploadTotals.duplicate++;
        upState(item, "Already on the frame", "is-done");
        setTimeout(() => item.row && item.row.remove(), 1500);
      } else {
        const why = typeof reply.detail === "string" ? reply.detail
          : `The frame answered ${xhr.status}.`;
        if (xhr.status === 403 && /switched off/.test(why)) {
          uploadQueue.forEach((rest) => { uploadTotals.refused++; upState(rest, "Uploads are switched off.", "is-refused"); });
          uploadQueue = [];
          loadUploadInfo();
        }
        refuseUpload(item, why);
      }
      finish();
    };
    xhr.onerror = () => { refuseUpload(item, "The connection to the frame was lost."); finish(); };
    xhr.onabort = () => { refuseUpload(item, "Stopped."); finish(); };
    xhr.send(item.file);
  });
}

function pumpUploads() {
  while (uploadRunning < UPLOAD_PARALLEL && uploadQueue.length) {
    const item = uploadQueue.shift();
    uploadRunning++;
    sendUpload(item).then(() => {
      uploadRunning--;
      drawUploadSummary();
      pumpUploads();
    });
  }
  drawUploadSummary();
  if (!uploadRunning && !uploadQueue.length && uploadTotals.saved) {
    // The scanner needs a moment to find them.
    setTimeout(() => { loadLibrary(); refreshFolderLists(); }, 4000);
  }
}

$("#upstop").onclick = () => {
  for (const item of uploadQueue) refuseUpload(item, "Stopped.");
  uploadQueue = [];
  uploadActive.forEach((xhr) => xhr.abort());
};
$("#upclear").onclick = () => {
  $("#upitems").innerHTML = "";
  $("#uplist").hidden = true;
  Object.assign(uploadTotals, { saved: 0, duplicate: 0, refused: 0, skipped: 0, all: 0 });
};
$("#pick-files").onclick = () => $("#file-input").click();
$("#pick-folder").onclick = () => $("#folder-input").click();
$("#file-input").onchange = (e) => {
  addUploads([...e.target.files].map((file) => ({ file, folder: "" })));
  e.target.value = "";
};
$("#folder-input").onchange = (e) => {
  addUploads([...e.target.files].map((file) => {
    const parts = (file.webkitRelativePath || "").split("/");
    return { file, folder: parts.slice(0, -1).join("/") };
  }));
  e.target.value = "";
};

/* Dropping anywhere on the page.  A browser that is handed a picture it was
   not asked to open navigates to it and the page is gone, so every drop of
   files is taken here, whether uploads are on or not. */
let dragDepth = 0;
const dragHasFiles = (e) => e.dataTransfer && [...e.dataTransfer.types].includes("Files");
function showVeil() {
  if (!uploadInfo || Date.now() - uploadInfoAt > 15000) loadUploadInfo();
  $("#veil-text").textContent = uploadOn() ? "Drop to put these on the frame"
    : "Adding pictures from this page is switched off";
  $("#veil-note").textContent = uploadOn()
    ? `They go to ${uploadInfo.folder || "the picture folder"}; a folder keeps its name.`
    : "Switch it on under Settings, Upload from the browser.";
  $("#drop-veil").hidden = false;
}
window.addEventListener("dragenter", (e) => {
  if (!dragHasFiles(e)) return;
  e.preventDefault();
  dragDepth++;
  showVeil();
});
window.addEventListener("dragover", (e) => {
  if (!dragHasFiles(e)) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = uploadOn() ? "copy" : "none";
});
window.addEventListener("dragleave", (e) => {
  if (!dragHasFiles(e)) return;
  dragDepth = Math.max(0, dragDepth - 1);
  if (!dragDepth) $("#drop-veil").hidden = true;
});
window.addEventListener("drop", async (e) => {
  if (!dragHasFiles(e)) return;
  e.preventDefault();
  dragDepth = 0;
  $("#drop-veil").hidden = true;
  if (!uploadOn()) return;
  document.querySelector('.tab[data-view="library"]').click();
  addUploads(await collectDrop(e.dataTransfer));
});
window.addEventListener("beforeunload", (e) => {
  if (uploadRunning || uploadQueue.length) { e.preventDefault(); e.returnValue = ""; }
});
loadUploadInfo();

/* -------------------------------------------------------------- removed */
/* Removing moves a picture aside and writes a line about it; this page reads
   those lines back, which is the whole point — a folder of loose JPEGs cannot
   tell you why any of them is there.  Emptying the trash is the one thing here
   that does delete, and it deletes the file only: the line stays, marked, so
   the answer to "what happened to that photograph?" outlives the JPEG. */
let removedTimer = null;
$("#removed-search").addEventListener("input", () => {
  clearTimeout(removedTimer);
  removedTimer = setTimeout(loadRemoved, 250);
});
$("#removed-restored").addEventListener("change", loadRemoved);
$("#removed-purged").addEventListener("change", loadRemoved);
$("#trash-empty").addEventListener("click", emptyTrash);

async function loadRemoved() {
  const withRestored = $("#removed-restored").checked;
  const withPurged = $("#removed-purged").checked;
  const query = $("#removed-search").value.trim().toLowerCase();
  let rows = await api(
    `/api/removed?include_restored=${withRestored}&include_purged=${withPurged}`);
  if (query) {
    rows = rows.filter((r) =>
      [r.basename, r.title, r.caption, r.location, r.folder, (r.tags || []).join(" ")]
        .join(" ").toLowerCase().includes(query));
  }
  /* The button says how much it would delete, and is off when that is
     nothing — a destructive button that does nothing when pressed teaches
     people to press destructive buttons. */
  const summary = await api("/api/removed/summary");
  showCameBack(summary.came_back || 0);
  const waiting = summary.count || 0;
  const button = $("#trash-empty");
  button.disabled = waiting === 0;
  button.textContent = waiting
    ? `Empty the trash (${fmt(waiting)})`
    : "The trash is empty";

  const list = $("#removed-list");
  list.innerHTML = "";
  $("#removed-empty").hidden = rows.length > 0;
  $("#removed-empty").textContent = query
    ? "Nothing removed matches that."
    : "Nothing has been removed.";
  for (const r of rows) list.appendChild(removalRow(r));
}

/* A Unix timestamp as the ISO string when_text() reads.  The journal speaks
   ISO, the held-out list speaks seconds; the page should not care. */
function isoOf(stamp) {
  try {
    return new Date(stamp * 1000).toISOString();
  } catch {
    return "";
  }
}

/* The count of removed pictures that are back on the disk, on the tab itself
   and above the list.  Zero hides both: a badge that is always there stops
   being read. */
function showCameBack(n) {
  const badge = $("#removed-badge");
  if (badge) {
    badge.hidden = !n;
    badge.textContent = n || "";
  }
  const note = $("#came-back-note");
  if (note) {
    note.hidden = !n;
    note.textContent = n
      ? `${n} removed picture${n === 1 ? " is" : "s are"} on the disk again. `
        + "They are held out of the slideshow until you say otherwise — "
        + "a folder that syncs both ways is the usual reason. "
        + (n === 1 ? "It is" : "They are") + " at the top of the list, "
        + "where Stop holding it out lets one back in."
      : "";
  }
}

function removalRow(r) {
  const row = document.createElement("article");
  row.className = "removal" + (r.restored_at ? " is-restored" : "")
    + (r.purged_at ? " is-purged" : "");

  /* A file the scan moved because it was broken has no picture to show:
     asking for its thumbnail only earns a broken-image icon. */
  const shot = r.on_disk && r.reason
    ? `<span class="shot"><span class="gone">damaged</span></span>`
    : r.on_disk
    ? `<span class="shot"><img loading="lazy" alt=""
         src="/api/removed/${encodeURIComponent(r.stored_as)}/thumb?v=${
           Math.round(r.removed_at || 0)}"></span>`
    : `<span class="shot"><span class="gone">${
         r.purged_at ? "deleted" : "file gone"}</span></span>`;

  /* What it was, then when it went, then where it belongs. Tags and place are
     the two that make a picture recognisable months later, so they come before
     the technical detail. */
  const said = [r.title, r.location, (r.tags || []).join(", ")].filter(Boolean).join(" · ");
  const when = r.removed_iso ? when_text(r.removed_iso) : "";
  const by = r.source ? ` from the ${sourceName(r.source)}` : "";
  const taken = r.taken_iso ? `taken ${r.taken_iso.slice(0, 10)}` : "date unknown";

  row.innerHTML =
    shot +
    `<div class="what">` +
      `<strong>${escapeHtml(r.title || r.basename)}</strong>` +
      `<div class="line">${escapeHtml(said || taken)}${
        said ? ` · ${escapeHtml(taken)}` : ""}${r.is_video ? " · video" : ""}</div>` +
      `<div class="line">Removed ${escapeHtml(when)}${escapeHtml(by)}</div>` +
      (r.reason
        ? `<div class="line">Could not be read: ${escapeHtml(r.reason)}</div>`
        : "") +
      (r.duplicate_of
        ? `<div class="line" title="${escapeHtml(r.duplicate_of)}">Same file as ${
            escapeHtml(r.duplicate_of)}, which stays</div>`
        : "") +
      `<div class="line from" title="${escapeHtml(r.original_path)}">${
        escapeHtml(r.original_path)}</div>` +
      (r.restored_at
        ? `<div class="line back">Put back ${escapeHtml(when_text(r.restored_iso))}${
            r.restored_to !== r.original_path && r.restored_to
              ? ` as ${escapeHtml(r.restored_to.split("/").pop())}`
              : ""}</div>`
        : "") +
      (r.purged_at
        ? `<div class="line for-good">File deleted for good ${
            escapeHtml(when_text(r.purged_iso))} — this note is what is left</div>`
        : "") +
      /* The line that explains a picture you removed and keep not seeing.
         Without it, a two-way sync that re-copies the file every time looks
         exactly like the frame having quietly ignored you.  Only when it has
         actually happened: every removal is held out, so saying so on every
         row is a sentence the eye learns to skip, and it drowns the one row
         where something really did come back.  The rule itself is stated once,
         at the top of the tab. */
      (r.came_back
        ? `<div class="line came-back">Turned up again${
            r.seen_at ? ` ${escapeHtml(when_text(isoOf(r.seen_at)))}` : ""} at <span
            class="from">${escapeHtml(r.seen_path)}</span> — still held out${
            r.seen_count > 1 ? ` (${r.seen_count}×)` : ""}</div>`
        : "") +
    `</div>` +
    `<div class="actions"></div>`;

  const img = row.querySelector("img");
  if (img) img.onload = (e) => e.target.classList.add("ready");

  if (!r.restored_at && !r.purged_at) {
    const forGood = document.createElement("button");
    forGood.className = "btn btn-danger";
    forGood.textContent = "Delete for good";
    forGood.title = `Delete ${r.stored_as} from the disk. The note stays.`;
    forGood.onclick = async () => {
      if (!confirm(
        `Delete ${r.basename} from the disk for good?\n\n` +
        "It cannot be put back afterwards. The journal keeps what it was, " +
        "when it went and where it came from.")) return;
      forGood.disabled = true;
      forGood.textContent = "Deleting…";
      try {
        await api(`/api/removed/${encodeURIComponent(r.stored_as)}/purge`,
                  { method: "POST" });
      } catch (err) {
        alert(`Could not delete it: ${err.message}`);
      }
      /* The stats row and its Removed tile redraw themselves: the frame
         pushes a new state document because the count changed. */
      loadRemoved();
    };
    row.querySelector(".actions").appendChild(forGood);
  }

  /* The only thing that lets a removed picture back into the playlist -- and
     offered only on a row where it changes something, which means a row whose
     file has turned up on the disk again.  It used to sit on every held row,
     where it read as a second, quieter "Put it back" and did nothing visible
     when pressed: the file was still in the trash, and the trash is not
     indexed.  Two buttons that sound alike and do different things is what
     made this tab hard to read.  For a picture still in the trash, "Put it
     back" is the whole answer -- it releases the hold as well. */
  if (r.came_back) {
    const allow = document.createElement("button");
    allow.className = "btn";
    allow.textContent = "Stop holding it out";
    allow.title = `Let ${r.basename} into the slideshow again. The copy at `
      + `${r.seen_path} is on the disk, so it is shown from now on.`;
    allow.onclick = async () => {
      allow.disabled = true;
      allow.textContent = "Releasing…";
      try {
        await api(`/api/removed/${encodeURIComponent(r.stored_as)}/allow`,
                  { method: "POST" });
      } catch (err) {
        alert(`Could not release it: ${err.message}`);
      }
      loadRemoved();
    };
    row.querySelector(".actions").appendChild(allow);
  }

  if (!r.restored_at && !r.purged_at && r.on_disk) {
    const button = document.createElement("button");
    button.className = "btn";
    button.textContent = "Put it back";
    button.title = `Move it back to ${r.original_path}`;
    button.onclick = async () => {
      button.disabled = true;
      button.textContent = "Putting back…";
      try {
        const res = await api(
          `/api/removed/${encodeURIComponent(r.stored_as)}/restore`,
          { method: "POST" });
        /* It can land under a different name if something has taken the old
           one since; saying so beats a silent surprise in the folder. */
        if (res.moved) alert(`The original name was taken, so it went back as\n${res.path}`);
      } catch (err) {
        alert(`Could not put it back: ${err.message}`);
      }
      loadRemoved();
    };
    row.querySelector(".actions").appendChild(button);
  }
  return row;
}

/* Two sentences and a count before anything is unlinked.  The second one is
   the one that matters: the pictures go, the record of them does not. */
async function emptyTrash() {
  const summary = await api("/api/removed/summary");
  const waiting = summary.count || 0;
  if (!waiting) return;
  if (!confirm(
    `Delete ${waiting} picture${waiting === 1 ? "" : "s"} from the disk for good?\n\n` +
    "They cannot be put back afterwards. The journal keeps every line: what " +
    "each one was, when it went and where it came from.")) return;
  const button = $("#trash-empty");
  button.disabled = true;
  button.textContent = "Emptying…";
  try {
    const res = await api("/api/removed/empty", { method: "POST" });
    const parts = [`${fmt(res.deleted)} deleted`];
    if (res.freed) parts.push(`${bytes(res.freed)} freed`);
    if (res.missing) parts.push(`${fmt(res.missing)} already gone`);
    if (res.left_alone) {
      parts.push(`${fmt(res.left_alone)} file${res.left_alone === 1 ? "" : "s"} ` +
                 "the frame did not put there left alone");
    }
    const failed = Object.keys(res.failed || {}).length;
    if (failed) parts.push(`${fmt(failed)} could not be deleted`);
    alert(`Trash emptied: ${parts.join(", ")}.`);
  } catch (err) {
    alert(`Could not empty the trash: ${err.message}`);
  }
  loadRemoved();
}

function sourceName(source) {
  return { http: "web page", mqtt: "Home Assistant", keyboard: "keyboard",
           gpio: "button", touch: "screen", internal: "frame",
           scan: "picframe3 scan", duplicates: "duplicate check" }[source] || source;
}

/* "Yesterday at 14:03" beats an ISO timestamp for the question actually being
   asked, which is "was that me, last week?" */
function when_text(iso) {
  if (!iso) return "";
  const then = new Date(iso);
  if (isNaN(then)) return iso;
  /* Calendar days, not 24-hour blocks.  Dividing the elapsed milliseconds
     called yesterday evening "today at 19:24" for the whole of the following
     morning -- the small lie that makes a journal useless, because the one
     thing a reader wants from it is which day a thing happened on. */
  const midnight = new Date();
  midnight.setHours(0, 0, 0, 0);
  const thenDay = new Date(then);
  thenDay.setHours(0, 0, 0, 0);
  const days = Math.round((midnight - thenDay) / 86400000);
  const clock = then.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (days <= 0) return `today at ${clock}`;
  if (days === 1) return `yesterday at ${clock}`;
  if (days < 7) return `${days} days ago at ${clock}`;
  return then.toLocaleDateString([], { year: "numeric", month: "short", day: "numeric" });
}

/* ------------------------------------------------------------- settings */
/* The whole page is generated from /api/config/schema, which is generated from
   the config dataclasses.  A hand-written list here is how a settings page ends
   up missing exactly the settings nobody thought about. */

let SCHEMA = null;
let openJob = null;          // the job whose page is on screen, if any

/* ---- the settings page ---------------------------------------------------
   A sidebar of jobs and sections, one page per job, every setting a card with
   what it does on the left and its control on the right, a preview of what
   the settings do, and a list of what is still waiting to be written to the
   config file.

   The frame hears about every change as it is made, as it always has; "Save
   changes" is what writes them into the config file, and "Undo all" reads the
   file again.  SAVED is what the file held when this page last looked, so the
   page can say what differs. */
let ALL = [], byKey = {}, secByName = {}, jobByName = {}, JOBS = [], OTHER = [];
let OTHERSET = new Set(), LEFT = [], OWNER = {}, EXTRA = {};
let SAVED = {};
let view = (location.hash || "").slice(1) || "pacing";
let viewQuery = "", showAdv = false, prevView = "pacing", asked = false, night = false;
let changelogOpenedFor = false;

const clone = (v) => (v === undefined ? undefined : JSON.parse(JSON.stringify(v)));

const ICONS = {
  all: '<rect x="3" y="3" width="7" height="7"/><rect x="14" y="3" width="7" height="7"/><rect x="3" y="14" width="7" height="7"/><rect x="14" y="14" width="7" height="7"/>',
  pacing: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  framing: '<rect x="3" y="4" width="18" height="16"/><rect x="7" y="8" width="10" height="8"/>',
  captions: '<rect x="3" y="4" width="18" height="16"/><path d="M7 15h10M9 11h6"/>',
  library: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  sync: '<path d="M20 8H6l3-3M4 16h14l-3 3"/>',
  mail: '<rect x="3" y="5" width="18" height="14"/><path d="M3 7l9 6 9-6"/>',
  video: '<rect x="3" y="5" width="18" height="14"/><path d="M10 9l5 3-5 3z"/>',
  sleep: '<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/>',
  motion: '<circle cx="12" cy="5" r="2"/><path d="M12 8v6m0 0l-3 6m3-6l3 6M8 11h8"/>',
  screen: '<rect x="3" y="4" width="18" height="12"/><path d="M8 20h8M12 16v4"/>',
  places: '<path d="M12 21s7-6.2 7-11a7 7 0 0 0-14 0c0 4.8 7 11 7 11z"/><circle cx="12" cy="10" r="2.5"/>',
  ha: '<path d="M3 11l9-8 9 8M5 10v10h14V10"/>',
  buttons: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="3.5"/>',
  web: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18"/>',
  logging: '<path d="M5 6h14M5 10h14M5 14h9M5 18h6"/>',
  health: '<path d="M14 14.8V5a2 2 0 0 0-4 0v9.8a4 4 0 1 0 4 0z"/>',
  net: '<path d="M2 9a15 15 0 0 1 20 0M5 12.5a10 10 0 0 1 14 0M8.5 16a5 5 0 0 1 7 0"/><circle cx="12" cy="19.5" r="1"/>',
  updates: '<path d="M12 3v12m0 0l-4-4m4 4l4-4M4 20h16"/>',
  upload: '<path d="M12 16V4m0 0L8 8m4-4l4 4M4 20h16"/>',
  backup: '<rect x="7" y="9" width="10" height="12" rx="1.5"/><path d="M9 9V3h6v6M11 6h.01M13 6h.01"/>',
  guest: '<rect x="6.5" y="2.5" width="11" height="19" rx="2.5"/><path d="M12 15V8.5m0 0L9.5 11m2.5-2.5l2.5 2.5"/>',
  mcp: '<rect x="5" y="8" width="14" height="11"/><path d="M12 8V4M9 13h.01M15 13h.01M9 16h6"/>',
};
const SEC_ICON = { display: "screen", slideshow: "pacing", viewer: "framing", library: "library",
  sync: "sync", mail: "mail", geo: "places", mqtt: "ha", http: "web", input: "buttons",
  power: "sleep", motion: "motion", health: "health", network: "net", updates: "updates",
  mcp: "mcp", logging: "logging" };
function icon(id, size = 20) {
  const p = ICONS[id] || ICONS[SEC_ICON[id]] || "";
  return `<svg aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" ` +
    `stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" ` +
    `style="flex:none">${p}</svg>`;
}

/* How the schema's names are shown on this page. */
const LABEL_OVERRIDE = { updates: "Updates & what’s new" };

/* Everything the sidebar and the pages need, worked out from the schema: the
   jobs name settings, the sections own them, and what no job claims is shown
   under the job that owns its section, or as a page of its own. */
function indexSchema() {
  ALL = []; byKey = {}; secByName = {}; jobByName = {};
  for (const s of SCHEMA.sections) {
    secByName[s.name] = s;
    for (const f of s.fields) { f.sec = s.name; f.secLabel = s.label; ALL.push(f); byKey[f.key] = f; }
  }
  JOBS = (SCHEMA.jobs || []).map((j) => ({ ...j, keys: j.fields.slice() }));
  JOBS.forEach((j) => { jobByName[j.name] = j; });
  const claimed = new Set(JOBS.map((j) => j.section));
  const jobKeys = new Set(JOBS.flatMap((j) => j.keys));
  OTHER = SCHEMA.sections.filter((x) => !claimed.has(x.name));
  OTHERSET = new Set(OTHER.map((x) => x.name));
  LEFT = ALL.filter((f) => !jobKeys.has(f.key) && !OTHERSET.has(f.sec));
  OWNER = {};
  JOBS.forEach((j) => { if (!OWNER[j.section]) OWNER[j.section] = j.name; });
  EXTRA = {};
  JOBS.forEach((j) => {
    EXTRA[j.name] = OWNER[j.section] === j.name ? LEFT.filter((f) => f.sec === j.section) : [];
  });
  if (!jobByName[view] && !OTHERSET.has(view) && view !== "search") view = JOBS[0] ? JOBS[0].name : "pacing";
}
const pageKeys = (j) => j.keys.concat(EXTRA[j.name].map((f) => f.key));
const take = () => { SAVED = {}; ALL.forEach((f) => { SAVED[f.key] = clone(f.value); }); };

async function loadSettings() {
  SCHEMA = await api("/api/config/schema");
  drawKeys(SCHEMA);
  const first = !ALL.length;
  indexSchema();
  if (first) take();
  renderMain();
  refreshChrome();
}

/* The schema again, after something outside the page changed a setting (the
   Syncthing switch does): the values follow, what counts as saved does not. */
async function afterSchemaChange() {
  SCHEMA = await api("/api/config/schema");
  const keep = SAVED;
  indexSchema();
  SAVED = keep;
  renderMain();
  refreshChrome();
}

function fieldsByKey() { return byKey; }
function settingCount() { return ALL.length; }

/* ---- comparing and showing values ----------------------------------- */
function norm(f, v) {
  if (v === null || v === undefined) {
    if (f.kind === "number" || f.kind === "int") return "";
    if (["csv", "numbers", "pick", "tiers"].includes(f.kind)) return [];
    if (f.kind === "json") return {};
    if (f.kind === "bool") return false;
    return "";
  }
  if (["select", "pick-string", "text", "datalist", "secret"].includes(f.kind)) return String(v);
  return v;
}
const same = (f, a, b) => JSON.stringify(norm(f, a)) === JSON.stringify(norm(f, b));
function optList(f) {
  if (f.choices) return f.choices.map((c) => [String(c), String(c)]);
  return (optionList(f.options) || []).map((x) => [x.name, x.label]);
}
function showVal(f, v) {
  v = norm(f, v);
  if (EDITORS[f.key]) return sumEditor(f.key, v);
  switch (f.kind) {
    case "bool": return v ? "on" : "off";
    case "secret": return v ? "••••••" : "empty";
    case "select": case "pick-string": {
      const o = optList(f).find((x) => x[0] === v);
      return o ? o[1].split(" — ")[0] : (v === "" ? "empty" : v);
    }
    case "pick": {
      const L = optList(f);
      return v.length ? v.map((x) => (L.find((o) => o[0] === x) || [x, x])[1]).join(", ") : "none";
    }
    case "csv": case "numbers": return v.length ? v.join(", ") : "empty";
    case "json": { const s = JSON.stringify(v); return s.length > 46 ? s.slice(0, 44) + "…" : s; }
    case "tiers": return `${v.length} tiers`;
    default: return v === "" ? "empty" : String(v);
  }
}
const changedFields = () => ALL.filter((f) => !same(f, f.value, SAVED[f.key]));
const nChanged = (keys) => keys.filter((k) => byKey[k] && !same(byKey[k], byKey[k].value, SAVED[k])).length;

/* A setting the frame was just told about: remember the value here too, so the
   page agrees with the frame without asking it again. */
function settingCommitted(key, value) {
  const f = byKey[key];
  if (!f) return;
  f.value = clone(value);
  refreshChrome();
}

/* ---- the sidebar ---------------------------------------------------------- */
function renderJobs() {
  const el = $("#jobs");
  if (!el) return;
  el.innerHTML = "";
  const add = (id, label, n, ic, alert) => {
    const b = document.createElement("button");
    b.type = "button";
    b.setAttribute("aria-current", id === view ? "true" : "false");
    b.innerHTML = `<span class="jobs-name">${icon(ic, 20)}<span>${escapeHtml(label)}</span></span>` +
      (n ? `<span class="badge">${n} changed</span>` : "") +
      (alert ? `<span class="badge badge-alert">look here</span>` : "");
    b.onclick = () => go(id);
    el.appendChild(b);
  };
  const jobSections = new Set();
  JOBS.forEach((j) => add(j.name, j.kicker, nChanged(pageKeys(j)), j.name, j.alert));
  OTHER.forEach((x) => add(x.name, LABEL_OVERRIDE[x.name] || x.label,
    nChanged(x.fields.map((f) => f.key)), x.name));
}

function go(id) {
  viewQuery = ""; const qb = $("#q"); if (qb) qb.value = "";
  view = id;
  try { history.replaceState(null, "", "#" + id); } catch (e) { /* a sandboxed frame */ }
  renderMain(); refreshChrome();
  window.scrollTo({ top: 0 });
}

/* ---- the pages ------------------------------------------------------------- */
function advChip(n) {
  return n ? `<div class="chips flt"><button type="button" data-adv="1" aria-pressed="${showAdv}">` +
    `Show advanced (${n})</button></div>` : "";
}
function hiddenNote(n) {
  return n ? `<p class="fnote">${n} advanced setting${n > 1 ? "s" : ""} hidden.</p>` : "";
}

function stashParts() {
  const stash = $("#stash");
  for (const id of ["sheet-extra", "all-extra", "updates-panel", "history-panel", "log-panel"]) {
    const el = document.getElementById(id);
    if (el && el.parentNode !== stash) stash.appendChild(el);
  }
}

function claimedBy(f) {
  const j = JOBS.find((x) => x.keys.includes(f.key));
  return j ? j.name : (OTHERSET.has(f.sec) ? f.sec : OWNER[f.sec]);
}

function renderMain() {
  if (!SCHEMA) return;
  stashParts();
  stopSyncPolling();
  openJob = null;
  const page = $("#page");
  const rows = []; // the cards, appended after the head so they can be real nodes
  let head = "", tail = "", slots = "";
  let rowsOf = [];           // [{field, showSec}]
  let extraFor = null;       // "sheet" | "updates" | "ai"

  if (view === "search") {
    head = `<p class="crumb">Settings / Search</p><h1>${icon("all", 34)}<span>Search results</span></h1>`;
    const toks = viewQuery.toLowerCase().split(/\s+/).filter(Boolean);
    const list = ALL.filter((f) => {
      const hay = `${f.label} ${f.note} ${f.key} ${f.secLabel}`.toLowerCase();
      return toks.every((t) => hay.includes(t));
    });
    head += `<p class="fnote">${list.length} of ${ALL.length} settings match “${escapeHtml(viewQuery)}”, ` +
      `advanced ones included.</p>`;
    let last = "";
    page.innerHTML = head;
    for (const f of list) {
      if (f.sec !== last) {
        last = f.sec;
        page.insertAdjacentHTML("beforeend",
          `<h2 class="gh">${icon(SEC_ICON[f.sec], 24)}${escapeHtml(f.secLabel)}</h2>`);
      }
      page.appendChild(fieldControl(f, { row: true, showSec: true }));
    }
    if (!list.length) page.insertAdjacentHTML("beforeend",
      `<p class="intro">No setting matches that. Try fewer or different words.</p>`);
    wireIn(page);
    return;
  }

  if (OTHERSET.has(view)) {
    const x = secByName[view];
    const label = LABEL_OVERRIDE[x.name] || x.label;
    page.innerHTML =
      `<p class="crumb">Settings / ${escapeHtml(label)}</p>` +
      `<h1>${icon(x.name, 34)}<span>${escapeHtml(label)}</span></h1>` +
      `<p class="intro">${escapeHtml(x.prose)}</p><div id="slot"></div>` +
      advChip(x.fields.filter((f) => f.advanced).length) + `<div id="rows"></div>` +
      hiddenNote(x.fields.filter((f) => !showAdv && f.advanced).length);
    const slot = $("#slot");
    if (x.name === "updates") { slot.replaceWith($("#updates-panel")); openUpdatesPanel(); }
    else if (x.name === "mcp") { slot.replaceWith($("#all-extra")); drawAiTagNote(true); }
    else if (x.name === "logging") { slot.replaceWith($("#log-panel")); closeFrameLog(); }
    else slot.remove();
    const box = $("#rows");
    x.fields.filter((f) => showAdv || !f.advanced)
      .forEach((f) => box.appendChild(fieldControl(f, { row: true })));
    wireIn(box);
    if (x.name === "updates") page.appendChild($("#history-panel"));
    return;
  }

  const job = jobByName[view];
  if (!job) return;
  const s = secByName[job.section];
  const own = OWNER[job.section] === job.name;
  const restElsewhere = !own && job.keys.length && LEFT.some((f) => f.sec === job.section);
  const extra = EXTRA[job.name];
  const vis = extra.filter((f) => showAdv || !f.advanced);
  const na = extra.filter((f) => f.advanced).length;
  page.innerHTML =
    `<p class="crumb">Settings / ${escapeHtml(job.kicker)}</p>` +
    `<h1>${icon(job.name, 34)}<span>${escapeHtml(job.title)}</span></h1>` +
    `<p class="intro">${job.keys.length ? `${job.keys.length} settings for this job. ` : ""}` +
    `${escapeHtml(job.prose || (s ? s.prose : ""))}</p>` +
    `<div id="slot"></div><div id="rows"></div>` +
    (extra.length
      ? `<h2 class="gh more-h">More in “${escapeHtml(s.label)}” (${extra.length})</h2>` +
        `<p class="fnote">The rest of this section’s settings.</p>` +
        advChip(na) + `<div id="rows-extra"></div>` + hiddenNote(extra.length - vis.length)
      : "") +
    (restElsewhere
      ? `<p class="more"><button type="button" data-open="${escapeHtml(OWNER[job.section])}">` +
        `The rest of “${escapeHtml(s.label)}” is under ` +
        `${escapeHtml(jobByName[OWNER[job.section]].kicker)} →</button></p>` : "");

  if (["sync", "mail", "motion", "guest", "backup"].includes(job.name)) {
    $("#slot").replaceWith($("#sheet-extra"));
    openJob = job.name;
    drawSheetExtra(job);
  } else {
    $("#slot").remove();
    drawSheetExtra(null);
  }
  const box = $("#rows");
  job.keys.forEach((k) => { if (byKey[k]) box.appendChild(fieldControl(byKey[k], { row: true })); });
  wireIn(box);
  const ex = $("#rows-extra");
  if (ex) {
    vis.forEach((f) => ex.appendChild(fieldControl(f, { row: true })));
    wireIn(ex);
  }
}

function wireIn(root) {
  root.querySelectorAll("[data-key]").forEach(wireControl);
  root.querySelectorAll("[data-pick-list]").forEach(wirePickList);
  root.querySelectorAll("[data-tiers]").forEach(wireTiers);
  root.querySelectorAll("[data-editor]").forEach(wireEditor);
}

/* The updates page is the version line and the release history that used to be
   behind a link; the history is fetched when the page opens. */
function openUpdatesPanel() {
  if ($("#changelog").hidden) toggleChangelog();
  const v = $("#verbtn");
  if (v) v.setAttribute("aria-current", "true");
}

/* What the page shows that depends on values: which cards changed, how many
   changes each job has, the preview, and what is waiting to be saved. */
function refreshChrome() {
  if (!SCHEMA) return;
  document.querySelectorAll("#page .row[data-row]").forEach((r) => {
    const f = byKey[r.dataset.row];
    if (!f) return;
    const ch = !same(f, f.value, SAVED[f.key]);
    r.classList.toggle("changed", ch);
    const c = r.querySelector(".ch"); if (c) c.hidden = !ch;
    const rs = r.querySelector(".rs"); if (rs) rs.hidden = same(f, f.value, f.default);
  });
  renderJobs();
  preview();
  const ch = changedFields();
  $("#diff").innerHTML = ch.length
    ? ch.map((f) => `<span class="k">${escapeHtml(f.label)}</span>` +
        `<span class="old">${escapeHtml(showVal(f, SAVED[f.key]))}</span> &nbsp;→&nbsp; ` +
        `<span class="new">${escapeHtml(showVal(f, f.value))}</span>`).join("")
    : `<em>Nothing waiting. The frame matches the config file.</em>`;
  const rs = ch.filter((f) => !f.live);
  $("#rst").textContent = rs.length
    ? "Restart needed for: " + rs.slice(0, 4).map((f) => f.label.toLowerCase()).join(", ") +
      (rs.length > 4 ? ` and ${rs.length - 4} more` : "") + "."
    : "Restart needed: none.";
}

/* The one sidebar search: typing leaves the page for the results, and
   emptying the box goes back to where you were. */
const searchBox = $("#q");
searchBox.addEventListener("input", () => {
  if (!SCHEMA) return;
  searchBox.placeholder = `Search ${ALL.length} settings`;
  viewQuery = searchBox.value;
  if (!viewQuery.trim()) { if (view === "search") go(prevView); return; }
  if (view !== "search") { prevView = view; view = "search"; renderMain(); }
  else renderMain();
  refreshChrome();
});

$("#verbtn").onclick = () => go("updates");

/* One set of listeners for the whole page: the cards are drawn again whenever
   the page changes, so nothing is wired to a single card but its own control. */
const pageEl = $("#page");
pageEl.addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.det) {
    const c = b.parentNode.querySelector(".kk"); c.hidden = !c.hidden;
    b.textContent = c.hidden ? "Details" : "Hide details";
    return;
  }
  if (b.dataset.open) { go(b.dataset.open); return; }
  if (b.dataset.adv) { showAdv = !showAdv; renderMain(); refreshChrome(); return; }
  if (b.dataset.reset) {
    const f = byKey[b.dataset.reset];
    commitValue(f.key, clone(f.default));
    renderMain(); refreshChrome();
  }
});
pageEl.addEventListener("change", (e) => {
  const t = e.target;
  if (t.matches && t.matches(".chk input")) {
    const s = t.parentNode.querySelector("span"); if (s) s.textContent = t.checked ? "On" : "Off";
  }
});

/* A value the page itself decided (a reset): tell the frame. */
function commitValue(key, value) {
  settingCommitted(key, value);
  send("set_config", { key, value }).catch(() => {});
}

/* ---- the preview ------------------------------------------------------------
   What the settings on screen do, drawn small: the mat, the captions, the
   brightness, the sleep schedule and the timing of a picture.  It is a
   drawing, not the frame's own picture. */
const SCENE = '<i style="left:0;right:0;bottom:0;height:42%;background:#5d7a52"></i>' +
  '<i style="left:55%;bottom:30%;width:34%;height:34%;background:#7f9a6f;border-radius:50% 50% 0 0"></i>' +
  '<i style="left:12%;top:14%;width:9%;aspect-ratio:1;background:#f3e3a4;border-radius:50%"></i>';
const CAPTXT = { title: "Evening on the river", caption: "Dinner by the Tagus",
  date: "12 August 2024", location: "Lisbon, Portugal" };

$("#ask").onclick = () => { asked = !asked; $("#ask").setAttribute("aria-pressed", asked); preview(); };
$("#night").onclick = () => { night = !night; $("#night").setAttribute("aria-pressed", night); preview(); };

/* The picture on the wall right now, in place of the drawn scene; the scene
   stays for a frame that has not shown anything yet. */
let previewShown = null;
function paintPreviewPicture(cur) {
  const key = cur && cur.id ? thumbKey(cur) : "scene";
  if (key === previewShown) return;
  previewShown = key;
  const photo = $("#photo"), bgc = $("#bgc");
  if (key === "scene") {
    photo.innerHTML = SCENE; bgc.innerHTML = SCENE;
    photo.style.background = "#a9c3cf"; bgc.style.background = "#a9c3cf";
    return;
  }
  const img = `<img alt="" src="${escapeHtml(thumbUrl(cur))}" ` +
    `style="width:100%;height:100%;object-fit:cover;display:block">`;
  photo.innerHTML = img; bgc.innerHTML = img;
  photo.style.background = "var(--stage-bg)"; bgc.style.background = "var(--stage-bg)";
}

function preview() {
  const cur = (state && state.current) || {};
  paintPreviewPicture(cur);
  const real = !!cur.id;
  if (real) {
    const iso = cur.taken_at ? new Date(cur.taken_at * 1000).toLocaleDateString(undefined,
      { day: "numeric", month: "long", year: "numeric" }) : "";
    CAPTXT.title = cur.title || cur.basename || CAPTXT.title;
    CAPTXT.caption = cur.caption || CAPTXT.title;
    CAPTXT.date = iso || CAPTXT.date;
    CAPTXT.location = cur.location || CAPTXT.location;
  }
  const ratio = real && cur.width && cur.height ? `${cur.width} / ${cur.height}` : "4 / 3";
  const g = (k) => (byKey[k] ? byKey[k].value : undefined);
  const fit = g("viewer.fit"), px = Number(g("viewer.mat_outer_border")) || 0;
  const grain = g("viewer.mat_texture"), col = g("viewer.mat_outer_color");
  const board = $("#board"), photo = $("#photo"), bgc = $("#bgc");
  const matted = (fit === "mat" || fit === "auto");
  bgc.hidden = fit !== "blur";
  if (fit === "cover") {
    board.style.padding = "0"; board.style.background = "#000"; board.style.backgroundImage = "none";
    photo.style.position = "absolute"; photo.style.inset = "0"; photo.style.height = "auto";
    photo.style.width = "100%"; photo.style.aspectRatio = "auto";
  } else {
    board.style.padding = (matted ? 4 + px * 0.18 : 0) + "px";
    board.style.background = matted
      ? ((Array.isArray(col) && col.length === 3) ? `rgb(${col.join(",")})` : "#e3e6d8") : "#000";
    if (matted && grain) {
      board.style.backgroundImage = "radial-gradient(rgba(0,0,0,.07) 1px,transparent 1px)";
      board.style.backgroundSize = "4px 4px";
    } else board.style.backgroundImage = "none";
    photo.style.position = "relative"; photo.style.inset = "auto"; photo.style.height = "100%";
    photo.style.width = "auto"; photo.style.aspectRatio = ratio;
  }
  photo.style.animation = g("slideshow.kenburns") ? "kb 9s ease-in-out infinite alternate" : "none";
  photo.style.setProperty("--z", g("slideshow.kenburns_zoom") || 1.12);

  let br = Number(g("display.brightness")); if (isNaN(br)) br = 1;
  let off = false;
  const sch = g("power.schedule") || {}, dim = g("power.dim_schedule") || {};
  if (night && g("power.enabled")) {
    if (Object.keys(sch).length) off = true;
    else { const v = Object.values(dim).find((x) => typeof x === "number"); if (v !== undefined) br *= v; }
  }
  $("#screen").style.filter = `brightness(${Math.round(br * 100)}%)`;
  $("#off").hidden = !off;

  const parts = g("viewer.show_text") || [], secs = Number(g("viewer.text_seconds")) || 0;
  const cap = $("#cap"), show = parts.length && (secs > 0 || asked);
  cap.hidden = !show;
  if (show) {
    cap.textContent = parts.map((p) => CAPTXT[p] || p).join(" · ");
    cap.style.fontSize = (5 + (Number(g("viewer.text_size")) || 34) * 0.2) + "px";
    const j = g("viewer.text_justify");
    cap.style.left = j === "L" ? "4%" : j === "R" ? "auto" : "50%";
    cap.style.right = j === "R" ? "4%" : "auto";
    cap.style.transform = j === "C" ? "translateX(-50%)" : "none";
    cap.style.bottom = "4%";
  }
  const dark = Math.max(0, Math.min(1, Number(g("viewer.text_scrim")) || 0));
  const boxed = g("viewer.text_background") === "box";
  const band = $("#capband");
  band.hidden = !show || boxed || !dark;
  cap.style.background = boxed && dark ? `rgba(0,0,0,${dark})` : "none";
  if (!band.hidden) {
    band.style.opacity = dark;
    band.style.height = `calc(8% + ${cap.offsetHeight}px)`;   // the words in the middle of it
  }
  const notes = {
    auto: `Automatic: ${real && cur.height > cur.width ? "this portrait picture" : "this picture"} on a 16:9 screen goes on a board if the shapes differ.`,
    mat: `The picture sits in a mat, ${px} px of board.`,
    cover: "The picture is cropped to cover the whole screen.",
    contain: "The whole picture is shown with black bars.",
    blur: "The whole picture sits on a blurred copy of itself.",
  };
  let n = notes[fit] || "";
  n += !parts.length ? " No captions." : (secs > 0 ? ` The caption stays up ${secs} s after each change.`
    : (asked ? " The caption was asked for." : " Captions appear only when asked for."));
  if (night) n += off ? " It is 23:30: the screen is off."
    : (br < Number(g("display.brightness")) ? " It is 23:30: the screen is dimmed."
      : " It is 23:30: no sleep schedule is set, so the screen stays on.");
  $("#pnote").textContent = n;

  let t = Number(g("slideshow.interval")); if (!(t > 0)) t = 1;
  const fd = Math.min(Number(g("slideshow.transition_time")) || 0, t);
  const nxt = g("slideshow.order") === "shuffle" ? "a picture not yet shown this round"
    : "any picture, repeats possible";
  $("#tl").innerHTML = `<i style="width:${(t - fd) / t * 100}%;background:var(--text)"></i>` +
    `<i style="width:${fd / t * 100}%;background:var(--accent)"></i>`;
  $("#tlnote").textContent = `Each picture stays ${t} s, the last ${fd} s as a ` +
    `${g("slideshow.transition")} change. Next: ${nxt}.`;
}

window.addEventListener("hashchange", () => {
  const h = location.hash.slice(1);
  if (SCHEMA && (jobByName[h] || OTHERSET.has(h)) && h !== view) { view = h; renderMain(); refreshChrome(); }
});


function sumEditor(key, v) {
  const n = (x) => Object.keys(x || {}).length;
  if (key === "power.schedule") return n(v) ? `${[].concat(...Object.values(v)).length} times` : "never off";
  if (key === "power.dim_schedule") return n(v) ? `${n(v)} times` : "never dimmed";
  if (key === "input.gpio_buttons") return n(v) ? `${n(v)} buttons` : "none";
  return n(v) ? `${n(v)} actions` : "none";
}

/* Every change the frame is told about goes through send(); the page keeps
   its copy of the values in step so "Changed" and the diff are always right. */
const _send = send;
send = (action, payload = {}) => {
  if (action === "set_config" && payload.key && byKey[payload.key]) {
    const f = byKey[payload.key];
    f.value = f.kind === "secret" ? (payload.value ? "set" : "") : clone(payload.value);
    if (f.kind === "secret") f.is_set = !!payload.value;
    queueMicrotask(refreshChrome);
  }
  return _send(action, payload);
};

/* ---- AI tags --------------------------------------------------------------
   On the assistants' page, how far tagging has got and the one thing to do
   about it here: forget the lot.  The tagging itself happens in the assistant,
   which is where somebody asks for it. */
async function drawAiTagNote(show) {
  const box = $("#all-extra");
  box.hidden = !show;
  if (!show) return;
  let s;
  try {
    s = await api("/api/ai-tags");
  } catch {
    box.hidden = true;
    return;
  }
  const looked = (s.tagged || 0) + (s.unreadable || 0);
  box.innerHTML =
    `<h2>AI tags</h2>` +
    `<p>${looked
      ? `${fmt(s.tagged)} of ${fmt(s.pictures)} pictures have AI tags, ` +
        `${fmt(s.tags)} different ones. ${fmt(s.untagged)} still waiting.`
      : `No picture has AI tags yet. With an assistant connected, ask it to ` +
        `\u201ctag the new pictures on my frame\u201d.`}</p>` +
    (s.vocabulary && s.vocabulary.length
      ? `<p class="muted">Most used: ${escapeHtml(s.vocabulary.slice(0, 20)
          .map((v) => v.name).join(", "))}</p>`
      : "") +
    (looked
      ? `<button id="ai-forget" class="btn btn-danger" type="button">` +
        `Forget all AI tags</button>`
      : "");
  const forget = $("#ai-forget");
  if (forget) {
    forget.onclick = async () => {
      if (!confirm("Forget every AI tag?\n\nThe tags written in your photo files " +
                   "are not touched. An assistant can tag the pictures again.")) return;
      await api("/api/ai-tags/forget", { method: "POST" });
      drawAiTagNote(true);
    };
  }
}

document.addEventListener("keydown", () => {});



/* ---- Motion sensor ------------------------------------------------------
   What the sensor sees, live, so it can be aimed by waving at it rather than
   by logging in and running a test script. The frame pushes a fresh state the
   moment the reading changes, and render() redraws this while the card is
   open. */
function aboutTime(sec) {
  sec = Math.max(0, Math.round(sec || 0));
  if (sec < 60) return `${sec} second${sec === 1 ? "" : "s"}`;
  const m = Math.round(sec / 60);
  return `${m} minute${m === 1 ? "" : "s"}`;
}

function drawMotion() {
  const box = $("#sheet-extra");
  const m = (state && state.motion) || {};
  const rows = [];
  if (m.pin === undefined) {
    rows.push(`<p class="muted">The sensor is off. Tick “Use a motion sensor”
      and what it sees appears here.</p>`);
  } else if (m.error) {
    rows.push(`<p class="sync-error">${escapeHtml(m.error)}</p>`);
  } else {
    rows.push(`<p class="motion-now${m.detected ? " seen" : ""}">
      <span class="motion-dot"></span>
      <strong>${m.detected ? "Somebody is there" : "Nobody seen"}</strong>
      <span class="muted">GPIO ${escapeHtml(String(m.pin))}</span></p>`);
    rows.push(`<p class="muted">${m.last_seen_ago == null
      ? "Nobody seen since the frame started."
      : m.detected ? "Wave at the sensor: this changes as it does."
      : `Last seen ${aboutTime(m.last_seen_ago)} ago.`}</p>`);
    if (m.hold > 0) {
      rows.push(`<p class="muted">The screen was switched by hand, so the sensor
        leaves it alone for another ${aboutTime(m.hold)}.</p>`);
    } else if (state.display_on && m.off_in != null) {
      rows.push(`<p class="muted">The screen goes off in ${aboutTime(m.off_in)}
        unless somebody comes.</p>`);
    } else if (!state.display_on) {
      rows.push(`<p class="muted">The screen is off. It comes on when somebody
        walks in, except during a sleep period.</p>`);
    }
  }
  const html = `<div class="panel">${rows.join("")}</div>`;
  if (box.dataset.drawn === html) return;
  box.innerHTML = html;
  box.dataset.drawn = html;
}


/* ---- Syncthing ----------------------------------------------------------
   The one card that is about another program. Settings alone cannot answer
   the questions somebody has here — is it installed, is it running, who is it
   paired with, what is it doing right now — so the card carries a panel that
   asks the frame, and the frame asks Syncthing.

   Everything root-shaped (installing it, running it at boot) goes through the
   frame's /api/sync/switch, which is the same path as the switch below it;
   pairing and the folder go through Syncthing's own API on the frame. This
   page never pretends to be Syncthing's interface — it links to it. */
let syncTimer = null;

function stopSyncPolling() {
  if (syncTimer) clearInterval(syncTimer);
  syncTimer = null;
}

function drawSheetExtra(job) {
  const box = $("#sheet-extra");
  stopSyncPolling();
  delete box.dataset.drawn;          // whatever drawSync last drew is gone now
  if (job && job.name === "motion") {
    box.hidden = false;
    drawMotion();
    return;
  }
  if (job && job.name === "backup") {
    box.hidden = false;
    box.innerHTML = `<div class="panel"><p class="muted">Looking for a USB stick…</p></div>`;
    refreshBackup();
    // A stick that is plugged in while the page is open appears by itself.
    syncTimer = setInterval(refreshBackup, 2000);
    return;
  }
  if (job && job.name === "guest") {
    box.hidden = false;
    box.innerHTML = `<div class="panel"><p class="muted">Asking the frame…</p></div>`;
    refreshGuest();
    // Switching it on below is a change the panel should follow.
    syncTimer = setInterval(refreshGuest, 4000);
    return;
  }
  if (job && job.name === "mail") {
    box.hidden = false;
    box.innerHTML = `<div class="panel"><p class="muted">Asking the frame…</p></div>`;
    refreshMail();
    // The frame looks a few seconds after a setting here changes, so the
    // panel keeps asking while it is open and shows the answer as it comes.
    syncTimer = setInterval(refreshMail, 4000);
    return;
  }
  if (!job || job.name !== "sync") {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  box.hidden = false;
  box.innerHTML = `<div class="panel"><p class="muted">Asking Syncthing…</p></div>`;
  refreshSync();
  // While something is being installed the answer changes underneath us, so
  // the panel keeps asking for as long as it is on screen.
  syncTimer = setInterval(refreshSync, 4000);
}

async function refreshSync() {
  if (openJob !== "sync") return stopSyncPolling();
  try {
    drawSync(await api("/api/sync"));
  } catch (err) {
    delete $("#sheet-extra").dataset.drawn;
    $("#sheet-extra").innerHTML =
      `<div class="panel"><p class="muted">The frame could not be asked about ` +
      `Syncthing just now.</p></div>`;
  }
}

/* ---- Photos from guests ----------------------------------------------------
   The code guests scan, and the card to print with it on.  The frame draws
   both (picframe3/phone.py). */
async function refreshGuest() {
  if (openJob !== "guest") return stopSyncPolling();
  try {
    drawGuest(await api("/api/guest"));
  } catch (err) {
    delete $("#sheet-extra").dataset.drawn;
    $("#sheet-extra").innerHTML =
      `<div class="panel"><p class="muted">The frame could not be asked about ` +
      `the page for guests just now.</p></div>`;
  }
}

function drawGuest(g) {
  const box = $("#sheet-extra");
  const rows = [];
  if (!g.enabled) {
    rows.push(`<p class="muted">Off. Tick “Let guests add photos” below, and the
      code for your guests appears here.</p>`);
  } else if (!g.url) {
    rows.push(`<p class="sync-error">The frame has no address on the network that a
      phone could reach, so there is no code to scan.</p>`);
  } else {
    if (g.qr) rows.push(`<div class="guest-qr">${g.qr}</div>`);
    rows.push(`<p>Guests scan this code, choose a photo, and see it on the frame.
      Their phone has to be on your Wi-Fi.</p>`);
    rows.push(`<p class="muted"><a href="${escapeHtml(g.url)}" target="_blank"
      rel="noopener">${escapeHtml(g.url)}</a></p>`);
    if (g.qr) rows.push(`<p><a class="btn btn-primary" href="/api/guest/card"
      target="_blank" rel="noopener">Print a card</a></p>`);
    if (!g.password) rows.push(`<p class="muted">This page here has no password, so a guest
      who shortens the address can open your settings. Set one under Web interface if
      that matters to you. Guests can still add photos without it.</p>`);
  }
  const html = `<div class="panel">${rows.join("")}</div>`;
  if (box.dataset.drawn === html) return;
  box.innerHTML = html;
  box.dataset.drawn = html;
}

/* ---- The backup --------------------------------------------------------------
   No settings, three panels: a USB stick, Syncthing for a frame whose ports are
   out of reach, and the way back from a file (picframe3/backup.py and
   backup_sync.py). */
let backupPick = "";            // the day chosen for a restore
let backupDevice = "";          // the computer chosen for Syncthing
let backupInput = null;         // the file dialog, kept alive while it is open
let backupSending = false;
let backupSaid = "";            // why the last click did not work

async function refreshBackup() {
  if (openJob !== "backup") return stopSyncPolling();
  try {
    drawBackup(await api("/api/backup"));
  } catch (err) {
    delete $("#sheet-extra").dataset.drawn;
    $("#sheet-extra").innerHTML =
      `<div class="panel"><p class="muted">The frame does not answer just now. After a ` +
      `restore it restarts, which takes about a minute.</p></div>`;
  }
}

const gb = (n) => n >= 1e9 ? `${(n / 1e9).toFixed(n >= 1e10 ? 0 : 1)} GB`
  : `${Math.max(1, Math.round((n || 0) / 1e6))} MB`;
const countOf = (n, one, many) => `${(n || 0).toLocaleString("en")} ${n === 1 ? one : many}`;

function longDay(day) {
  const d = new Date(`${day}T12:00:00`);
  return isNaN(d) ? day : d.toLocaleDateString("en-GB",
    { day: "numeric", month: "long", year: "numeric" });
}

function backupRestoreRow(st) {
  const list = st.backups || [];
  if (!list.length) return "";
  if (!list.some((b) => b.name === backupPick)) backupPick = list[0].name;
  return `<p class="sync-row"><select id="backup-day" aria-label="Which backup">${
    list.map((b) => `<option value="${escapeHtml(b.name)}"${
      b.name === backupPick ? " selected" : ""}>${escapeHtml(longDay(b.day))}</option>`).join("")
    }</select>
    <button class="btn" data-backup="restore" type="button">Restore this backup</button></p>`;
}

function drawBackup(b) {
  const box = $("#sheet-extra");
  const rows = [];
  const st = b.stick || {};
  const last = b.last;
  if (b.running && b.running !== "sync") {
    const p = b.progress || {};
    rows.push(`<p><strong>${b.running === "restore" ? "Restoring" : "Backing up"}…</strong></p>`);
    if (p.what === "pictures" && p.total) {
      const share = p.bytes_total ? Math.min(100, 100 * p.bytes / p.bytes_total) : 100;
      rows.push(`<p>${countOf(p.done, "file", "files")} of ${p.total.toLocaleString("en")},
        ${gb(p.bytes)} of ${gb(p.bytes_total)}</p>
        <div class="backup-bar" role="progressbar" aria-valuemin="0" aria-valuemax="100"
          aria-valuenow="${Math.round(share)}"><span style="width:${share.toFixed(1)}%"></span></div>`);
    } else {
      rows.push(`<p class="muted">${p.what === "settings" ? "Settings and tags"
        : "Looking at what is there already"}…</p>`);
    }
    rows.push(`<p class="muted">Please leave the stick in. ${b.running === "restore"
      ? "The frame restarts when it is done." : "The slideshow carries on meanwhile."}</p>`);
  } else {
    if (b.error) rows.push(`<p class="sync-error">${escapeHtml(b.error)}</p>`);
    if (b.stale) {
      rows.push(`<p class="sync-error">The last backup was ${escapeHtml(last.when)}.
        Plug the backup stick in.</p>`);
    }
    if (last && last.problem) rows.push(`<p class="sync-error">${escapeHtml(last.problem)}</p>`);
    if (b.on && last) {
      rows.push(`<p><strong>Last backup: ${escapeHtml(last.when)}</strong>, with
        ${countOf(last.pictures, "file", "files")} (${gb(last.size)})</p>`);
      for (const line of last.skipped || []) {
        rows.push(`<p class="sync-error">${escapeHtml(line)}</p>`);
      }
      for (const line of last.notes || []) rows.push(`<p class="muted">${escapeHtml(line)}</p>`);
    }
    if (st.kind === "none") {
      rows.push(b.on
        ? `<p>The backup stick is not in the frame. Plug it in now and then, and the next
            backup starts by itself.</p>`
        : `<p>Plug a USB stick into the frame. It appears here after a few seconds.</p>
           <p class="muted">Your pictures need about ${gb(b.size)}. The stick has to be formatted
             as exFAT or FAT32, as most are.</p>`);
    } else if (st.locked) {
      rows.push(`<p class="sync-error">There is a stick in the frame, but the frame may not
        write to it. Is it write-protected?</p>`);
    } else if (st.kind === "new" || (st.kind === "ours" && !b.on)) {
      rows.push(`<p>There is a USB stick in the frame with ${gb(st.free)} free. Your pictures
        need about ${gb(b.size)}.</p>
        <p class="muted">What is on the stick already stays there. The backup contains the
          frame’s passwords, so keep the stick in a safe place.</p>
        <p><button class="btn btn-primary" data-backup="use" type="button">Use this stick for
          backups</button></p>`);
    } else if (st.kind === "ours") {
      rows.push(`<p>The backup stick is in, with ${gb(st.free)} free. The frame backs up once a
        day while it is, and you can take it out at any time.</p>
        <p><button class="btn btn-primary" data-backup="start" type="button">Back up now</button>
          <button class="btn" data-backup="stop" type="button">Stop backups</button></p>`);
    } else if (st.kind === "other") {
      const newest = (st.backups || [])[0];
      rows.push(`<p>This stick holds a backup of ${st.host
        ? `the frame “${escapeHtml(st.host)}”` : "another frame"}${newest
        ? ` from ${escapeHtml(longDay(newest.day))}` : ""}.</p>`);
      rows.push(backupRestoreRow(st));
      rows.push(`<p class="muted">Or use the stick for this frame. The other backup stays on it,
        in a folder of its own.</p>
        <p><button class="btn" data-backup="use" type="button">Use it for this frame</button></p>`);
    }
    if (st.kind === "ours" && (st.backups || []).length) {
      rows.push(`<p class="sync-head">Go back to an earlier day</p>`);
      rows.push(backupRestoreRow(st));
    }
    if (!(last && last.notes && last.notes.length)) {
      for (const path of b.network || []) {
        rows.push(`<p class="muted">${escapeHtml(path)} is on a network drive, so it is not in
          the backup.</p>`);
      }
    }
  }
  const busy = b.running && b.running !== "sync";
  const html = (backupSaid ? `<div class="panel"><p class="sync-error">${
      escapeHtml(backupSaid)}</p></div>` : "") +
    `<div class="panel"><h2 class="backup-h">On a USB stick</h2>${rows.join("")}</div>` +
    (busy ? "" : `<div class="panel"><h2 class="backup-h">Through Syncthing</h2>${
      backupSyncRows(b)}</div><div class="panel"><h2 class="backup-h">Restore from a file</h2>${
      backupFileRows(b)}</div>`);
  if (box.dataset.drawn === html) return;
  const active = document.activeElement;
  if (active && ["backup-day", "backup-device"].includes(active.id)) return;
  box.innerHTML = html;
  box.dataset.drawn = html;
  const pick = $("#backup-day");
  if (pick) pick.onchange = () => { backupPick = pick.value; pick.blur(); };
  const device = $("#backup-device");
  if (device) device.onchange = () => { backupDevice = device.value; device.blur(); refreshBackup(); };
  box.querySelectorAll("[data-go]").forEach((el) => { el.onclick = () => go(el.dataset.go); });
  box.querySelectorAll("[data-backup]").forEach((el) => { el.onclick = () => backupAction(el); });
}

/* Syncthing carries the pictures already; this adds the small file with the
   rest. Greyed out, with the reason, where the frame has no Syncthing. */
function backupSyncRows(b) {
  const s = b.sync || {};
  const what = `<p>For a frame whose USB ports are hard to reach. Syncthing keeps your pictures
    on your computer already. This adds a small file once a day, with your settings and tags.</p>`;
  const choose = (devices, off) => `<p class="sync-row"><select id="backup-device"
      aria-label="Which computer"${off ? " disabled" : ""}>${devices.length
      ? devices.map((d) => `<option value="${escapeHtml(d.device_id)}"${
          d.device_id === backupDevice ? " selected" : ""}>${escapeHtml(d.name)}</option>`).join("")
      : "<option>No computer yet</option>"}</select>
    <button class="btn${off ? "" : " btn-primary"}" data-backup="sync/use" type="button"${
      off ? " disabled" : ""}>Send backups to it</button></p>`;
  if (s.needs) {
    const why = {
      syncthing: ["This frame does not use Syncthing yet.", "Set up Syncthing"],
      answer: ["Syncthing does not answer just now.", "Look at Syncthing"],
      device: ["No computer is paired with this frame yet.", "Pair a computer"],
    }[s.needs];
    return `<div class="backup-off" aria-disabled="true">${what}${choose([], true)}</div>
      <p>${why[0]} <button class="btn" data-go="sync" type="button">${why[1]}</button></p>`;
  }
  const rows = [];
  const lines = (list) => (list || []).forEach((line) =>
    rows.push(`<p class="sync-error">${escapeHtml(line)}</p>`));
  if (s.error) lines([s.error]);
  if (s.on && s.device_name) {
    const name = escapeHtml(s.device_name);
    if (b.running === "sync") {
      rows.push(`<p><strong>Writing today’s file…</strong></p>`);
    } else if (s.last) {
      rows.push(`<p><strong>Last backup: ${escapeHtml(s.last.when)}</strong>, for ${name}</p>`);
      if (s.foreign || s.in_pictures !== null) {
        rows.push(backupWrongFolder(s, name));
      } else if (!s.accepted) {
        rows.push(`<p>${s.connected ? `<strong>Not finished yet.</strong> ${name} still has to
          accept the folder:` : `${name} is not connected just now. When it is, accept the folder
          there, unless you have done so already:`}</p>
          <ol class="steps">
            <li>Open Syncthing on ${name}. It says that this frame wants to share the folder
              “Picture Frame backup”. Click <strong>Add</strong>.
              <p class="muted">It does not say so? Click <strong>Add Folder</strong>, enter the
                <strong>Folder ID</strong> <code>${escapeHtml(s.folder_id)}</code>, and tick this
                frame under <strong>Sharing</strong>.</p></li>
            <li>Under <strong>General</strong>, change the <strong>Folder Path</strong> to a
              <strong>new, empty folder</strong>, for example
              <code>~/Picture Frame Backup</code>.
              <p class="sync-error"><strong>Do not choose your Pictures folder itself</strong>,
                or any other folder that has files in it. Syncthing would go through all of them,
                which can take hours. A new folder inside Pictures is fine.</p></li>
            <li>Under <strong>Advanced</strong>, set the <strong>Folder Type</strong> to
              <strong>Receive Only</strong>.</li>
            <li>Click <strong>Save</strong>. After a minute the new folder has a
              <code>frame-….zip</code> in it.</li>
          </ol>
          <p class="muted">Keep the new folder out of the folder that you share with the frame.
            The zip contains the frame’s passwords, and would go to every device that gets your
            pictures.</p>`);
      } else {
        rows.push(`<p class="muted">${s.complete ? `${name} has everything.`
          : `${name} gets the rest when it is connected.`}</p>`);
      }
    } else {
      rows.push(`<p>The first file for ${name} is written in a few minutes.</p>`);
    }
    lines(s.warnings);
    rows.push(`<p><button class="btn" data-backup="sync/start" type="button"${
      b.running ? " disabled" : ""}>Back up now</button>
      <button class="btn" data-backup="sync/stop" type="button">Stop these backups</button></p>`);
    return rows.join("");
  }
  const list = s.devices || [];
  if (!list.some((d) => d.device_id === backupDevice)) backupDevice = list[0].device_id;
  const picked = list.find((d) => d.device_id === backupDevice);
  rows.push(what);
  rows.push(choose(list, false));
  lines(picked.warnings);
  rows.push(`<p class="muted">The file contains the frame’s passwords, so choose a computer of your
    own. A picture deleted on the frame is deleted there too. Only a USB stick keeps it.</p>`);
  return rows.join("");
}

/* Accepted with a folder that is full already, or inside the shared pictures.
   Syncthing itself says "up to date" in both cases. */
function backupWrongFolder(s, name) {
  const where = s.in_pictures ? `, in “${escapeHtml(s.in_pictures)}”` : "";
  const said = [];
  if (s.foreign) {
    said.push(`<p class="sync-error"><strong>Wrong folder on ${name}.</strong> There are ${
      countOf(s.foreign, "file or folder", "files and folders")} in it that are not from this
      frame. The backup needs a new, empty folder of its own.</p>
      <p class="sync-error"><strong>Do not click “Override Changes”</strong> in Syncthing on this
        frame. It would delete those files on ${name}.</p>`);
  }
  if (s.in_pictures !== null) {
    said.push(`<p class="sync-error"><strong>The backup is among your shared
      pictures</strong>${where}. It contains the frame’s passwords, and every device that gets
      your pictures gets them too.</p>`);
  }
  return `${said.join("")}
    <p>To put it right:</p>
    <ol class="steps">
      <li>Open Syncthing on ${name} and open the folder “Picture Frame backup”. Click
        <strong>Edit</strong>, then <strong>Remove</strong>. This deletes no files.</li>
      ${s.in_pictures === null ? "" : `<li>Delete the <code>frame-….zip</code> files from your
        shared pictures${where}.</li>`}
      <li>Come back to this page. It then shows how to add the folder again.</li>
    </ol>`;
}

function backupFileRows(b) {
  const f = b.file;
  if (backupSending) return `<p class="muted">Sending the file to the frame…</p>`;
  if (!f) {
    return `<p>Choose a <code>frame-….zip</code> on this computer, from the Syncthing folder or
        from a stick. It brings back the settings and tags, not the pictures.</p>
      <p><button class="btn" data-backup="file" type="button">Choose a file</button></p>`;
  }
  const missing = f.pictures - f.here;
  return `<p><strong>Backup of “${escapeHtml(f.host || "a frame")}” from ${
      escapeHtml(longDay(f.day))}</strong></p>
    <p class="${missing ? "sync-error" : "muted"}">${missing
      ? `${f.here ? `Only ${f.here.toLocaleString("en")}` : "None"} of its ${
         countOf(f.pictures, "picture", "pictures")} are on this frame. If Syncthing is still bringing them back, wait until it has finished and
         choose the file again.`
      : `All of its ${countOf(f.pictures, "picture", "pictures")} are on this frame.`}</p>
    <p><button class="btn${missing ? "" : " btn-primary"}" data-backup="file/restore"
        type="button">${missing ? "Restore anyway" : "Restore"}</button>
      <button class="btn" data-backup="file/drop" type="button">Cancel</button></p>`;
}

function backupChooseFile() {
  backupInput = document.createElement("input");
  backupInput.type = "file";
  backupInput.accept = ".zip,application/zip";
  backupInput.onchange = async () => {
    const file = backupInput.files && backupInput.files[0];
    if (!file) return;
    backupSaid = "";
    backupSending = true;
    refreshBackup();
    try {
      const res = await fetch("/api/backup/file", { method: "PUT", body: file });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "");
    } catch (err) {
      backupSaid = (err && err.message) || "The file could not be sent.";
    }
    backupSending = false;
    refreshBackup();
  };
  backupInput.click();
}

async function backupAction(el) {
  const what = el.dataset.backup;
  if (what === "file") return backupChooseFile();
  if (what === "file/restore" && !confirm(
    "Restore this backup?\n\nThe settings and tags of this frame are replaced by the ones in " +
    "the file. Your pictures stay as they are. The frame restarts afterwards.")) return;
  if (what === "sync/stop" && !confirm(
    "Stop these backups? The files already on your computer stay there.")) return;
  if (what === "restore" && !confirm(
    "Restore this backup?\n\nThe settings and tags of this frame are replaced by the ones " +
    "in the backup. Missing pictures are added, and no picture is deleted. The frame restarts " +
    "afterwards.")) return;
  if (what === "stop" && !confirm("Stop backups? What is on the stick stays there.")) return;
  el.disabled = true;
  backupSaid = "";
  try {
    const res = await fetch(`/api/backup/${what}`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(what === "restore" ? { name: backupPick }
        : what === "sync/use" ? { device_id: backupDevice } : {}) });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "");
    if (openJob === "backup") drawBackup(data);
  } catch (err) {
    backupSaid = (err && err.message) || "That did not work.";
    delete $("#sheet-extra").dataset.drawn;
    refreshBackup();
  }
}

/* ---- Photographs by mail ---------------------------------------------------
   When the frame last looked into the mailbox and what it found, and a button
   to look now. The frame writes every sentence here (picframe3/mail.py), so
   the terminal command and this panel say the same thing. */
async function refreshMail() {
  if (openJob !== "mail") return stopSyncPolling();
  try {
    drawMail(await api("/api/mail"));
  } catch (err) {
    delete $("#sheet-extra").dataset.drawn;
    $("#sheet-extra").innerHTML =
      `<div class="panel"><p class="muted">The frame could not be asked about ` +
      `the mailbox just now.</p></div>`;
  }
}

function drawMail(m) {
  const box = $("#sheet-extra");
  const rows = [];
  if (!m.enabled) {
    rows.push(`<p class="muted">Off. Fill in the mailbox below and tick
      “Fetch pictures from a mailbox”. “Look now” tries the settings first.</p>`);
  }
  if (m.missing && m.missing.length) {
    rows.push(`<p class="muted">Still missing: ${escapeHtml(m.missing.join(", "))}.</p>`);
  }
  if (m.checking) {
    rows.push(`<p><strong>Looking into the mailbox…</strong></p>`);
  } else if (m.last_check_ago != null) {
    rows.push(`<p class="${m.ok ? "" : "sync-error"}">Looked ${aboutTime(m.last_check_ago)}
      ago: ${escapeHtml(m.summary)}</p>`);
  } else {
    rows.push(`<p class="muted">The frame has not looked into the mailbox yet.</p>`);
  }
  for (const note of m.notes || []) {
    rows.push(`<p class="muted">${escapeHtml(note)}</p>`);
  }
  if (m.enabled && !m.checking && m.next_check_in != null) {
    rows.push(`<p class="muted">Next look in ${aboutTime(m.next_check_in)}.</p>`);
  }
  if (m.folder) {
    rows.push(`<p class="muted">Pictures go to <code>${escapeHtml(m.folder)}</code>.</p>`);
  }
  if (m.recent && m.recent.length) {
    rows.push(`<p class="sync-head">Arrived since the frame started</p>` +
      m.recent.map((name) => `<p class="sync-row">${escapeHtml(name)}</p>`).join(""));
  }
  rows.push(`<p><button class="btn btn-primary" data-mail="check" type="button"
    ${m.checking ? "disabled" : ""}>Look now</button></p>`);
  const html = `<div class="panel">${rows.join("")}</div>`;
  if (box.dataset.drawn === html) return;
  box.innerHTML = html;
  box.dataset.drawn = html;
  const button = box.querySelector("[data-mail=check]");
  if (button) button.onclick = () => mailCheck(button);
}

async function mailCheck(button) {
  button.disabled = true;
  button.textContent = "Looking…";
  try {
    const m = await api("/api/mail/check", { method: "POST", body: "{}" });
    if (openJob === "mail") drawMail(m);
  } catch (err) {
    button.textContent = "That did not work";
    setTimeout(() => { button.disabled = false; button.textContent = "Look now"; }, 2500);
  }
}

function syncGuiUrl(s) {
  return `http://${location.hostname}:${s.gui_port}/`;
}

function drawSync(s) {
  const box = $("#sheet-extra");
  const rows = [];

  if (s.busy) {
    rows.push(`<p><strong>Working on it…</strong></p>
      <p class="muted">Installing Syncthing and starting it. On a Pi this is a
      minute or two; this panel keeps itself up to date.</p>`);
  } else if (!s.installed) {
    rows.push(`<p><strong>Syncthing is not installed on this frame.</strong></p>
      <p class="muted">Switching it on installs it, starts it with the Pi and
      offers ${escapeHtml(s.folder_path)} to your other machines.</p>
      <p><button class="btn btn-primary" data-sync="on" type="button">Install and switch on</button></p>`);
  } else if (!s.running) {
    rows.push(`<p><strong>Installed, not running.</strong></p>
      <p><button class="btn btn-primary" data-sync="on" type="button">Switch on</button></p>`);
  } else {
    const folder = s.folder || null;
    rows.push(`<p><strong>Running${s.version ? " · " + escapeHtml(s.version) : ""}</strong>
      ${folder ? `· ${fmt(folder.files)} files, ${bytes(folder.bytes)}
        ${folder.need_bytes ? `· ${bytes(folder.need_bytes)} still to come` : "· up to date"}`
        : s.answering ? "· the frame's folder is not set up yet"
          : "· but it does not answer the frame just now"}</p>`);
    // No answer is not "no folder": offering to set it up would be a guess.
    if (!folder && s.answering) {
      rows.push(`<p><button class="btn btn-primary" data-sync="folder" type="button">
        Keep ${escapeHtml(s.folder_path)} in step</button></p>`);
    }
    if (s.device_id) {
      rows.push(`<p class="sync-id"><span class="muted">This frame is</span>
        <code>${escapeHtml(s.device_id)}</code>
        <button class="btn" data-sync="copy" type="button">Copy</button></p>`);
    }
    // The actions are always here; only the link to Syncthing's own page
    // depends on that page being reachable from anywhere but the frame.
    rows.push(`<p>${s.gui_local_only ? "" :
      `<a class="btn" href="${syncGuiUrl(s)}" target="_blank"
          rel="noopener">Open Syncthing →</a>`}
      <button class="btn" data-sync="folder" type="button">Re-apply the folder</button>
      <button class="btn" data-sync="off" type="button">Switch off</button></p>`);
    if (s.gui_local_only) {
      rows.push(`<p class="muted">Syncthing's own page is only reachable on the
        frame itself. Turn on “Syncthing’s own page on the network” below to
        open it from here.</p>`);
    }

    if (s.pending && s.pending.length) {
      rows.push(`<p class="sync-head">Asking to pair</p>` + s.pending.map((d) =>
        `<p class="sync-row"><strong>${escapeHtml(d.name || d.device_id.slice(0, 7))}</strong>
         <span class="muted">${escapeHtml(d.address || "")}</span>
         <button class="btn btn-primary" data-sync="accept"
           data-id="${escapeHtml(d.device_id)}"
           data-name="${escapeHtml(d.name || "")}" type="button">Pair and share</button></p>`).join(""));
    }
    if (s.devices && s.devices.length) {
      rows.push(`<p class="sync-head">Paired with</p>` + s.devices.map((d) =>
        `<p class="sync-row"><strong>${escapeHtml(d.name)}</strong>
         <span class="muted">${d.connected ? "connected" : "not connected now"}${
           d.shares_the_pictures ? " · has the pictures" : " · not sharing the pictures"}</span>
         <button class="btn btn-danger" data-sync="forget"
           data-id="${escapeHtml(d.device_id)}" type="button">Forget</button></p>`).join(""));
    }
    rows.push(`<p class="sync-head">Add a machine by its id</p>
      <p class="sync-row">
        <input id="sync-id" type="text" autocomplete="off" spellcheck="false"
               placeholder="ABCDEFG-HIJKLMN-…">
        <input id="sync-name" type="text" autocomplete="off" placeholder="name (optional)">
        <button class="btn" data-sync="add" type="button">Add</button></p>
      <p class="muted">Syncthing shows the id under Actions → Show ID on the
        other machine. Once it is added here, accept the folder there.</p>`);
  }

  if (s.error) {
    rows.push(`<p class="sync-error">${escapeHtml(s.error)}</p>`);
  }
  const html = `<div class="panel">${rows.join("")}</div>`;
  // The panel polls every few seconds. Redrawing it wholesale each time wiped
  // the "Add a machine" boxes while somebody was pasting an id into them
  // (issue #13), so: nothing changed, nothing redrawn; and when it does
  // change, whatever was typed and where the cursor was survive the redraw.
  if (box.dataset.drawn === html) return;
  const typed = {};
  for (const id of ["sync-id", "sync-name"]) {
    const input = document.getElementById(id);
    if (input) typed[id] = input.value;
  }
  const active = document.activeElement;
  const focusId = active && typed.hasOwnProperty(active.id) ? active.id : null;
  const caret = focusId ? [active.selectionStart, active.selectionEnd] : null;
  box.innerHTML = html;
  box.dataset.drawn = html;
  for (const [id, value] of Object.entries(typed)) {
    const input = document.getElementById(id);
    if (input) input.value = value;
  }
  if (focusId) {
    const input = document.getElementById(focusId);
    if (input) { input.focus(); input.setSelectionRange(caret[0], caret[1]); }
  }
  box.querySelectorAll("[data-sync]").forEach((el) => {
    el.onclick = () => syncAction(el);
  });
}

async function syncAction(el) {
  const what = el.dataset.sync;
  if (what === "copy") {
    const id = el.closest(".sync-id")?.querySelector("code")?.textContent || "";
    try { await navigator.clipboard.writeText(id); el.textContent = "Copied"; }
    catch (err) { el.textContent = "Select it by hand"; }
    return;
  }
  if (what === "forget" &&
      !confirm("Stop syncing with this machine? Nothing is deleted.")) return;
  const label = el.textContent;
  el.disabled = true;
  el.textContent = "Working…";
  try {
    if (what === "on" || what === "off") {
      await api("/api/sync/switch", {
        method: "POST", body: JSON.stringify({ on: what === "on" }) });
    } else if (what === "folder") {
      await api("/api/sync/folder", { method: "POST", body: "{}" });
    } else if (what === "accept") {
      await api("/api/sync/device", { method: "POST", body: JSON.stringify(
        { device_id: el.dataset.id, name: el.dataset.name }) });
    } else if (what === "add") {
      await api("/api/sync/device", { method: "POST", body: JSON.stringify(
        { device_id: $("#sync-id").value, name: $("#sync-name").value }) });
    } else if (what === "forget") {
      await api("/api/sync/device/remove", { method: "POST",
        body: JSON.stringify({ device_id: el.dataset.id }) });
    }
  } catch (err) {
    el.textContent = "That did not work";
    setTimeout(() => { el.disabled = false; el.textContent = label; }, 2500);
    return;
  }
  await refreshSync();
  // The card behind the sheet summarises the settings, and switching
  // Syncthing on changed one of them.
  try { await afterSchemaChange(); } catch (e) {}
}

function optionList(name) {
  return (SCHEMA.options && SCHEMA.options[name]) || [];
}

/* Every interpolation below goes through escapeHtml, including the ones whose
   values come from the config schema rather than from a photograph. Those
   lists are hard-coded today, which makes this belt and braces rather than a
   fix — but "safe because of where the data happens to come from" is exactly
   the kind of safety that stops being true when a setting starts carrying a
   folder name or a tag. */
function fieldControl(f, opts = {}) {
  const wrap = document.createElement("div");
  wrap.className = "field";
  const wide = ["pick", "pick-string", "json", "tiers"].includes(f.kind);
  const plain = f.kind === "json" && f.key in EDITORS;
  if (wide) wrap.classList.add("field-wide");

  let control;
  switch (f.kind) {
    case "bool":
      control = `<input type="checkbox" data-key="${escapeHtml(f.key)}" data-kind="bool"` +
                `${f.value ? " checked" : ""}>`;
      break;
    case "int":
    case "number":
      control = `<input type="number" step="${f.kind === "int" ? 1 : "any"}" ` +
                `data-key="${escapeHtml(f.key)}" data-kind="${f.kind}" ` +
                `value="${escapeHtml(f.value ?? "")}">`;
      break;
    case "secret":
      control = `<input type="password" data-key="${escapeHtml(f.key)}" data-kind="text" ` +
                `value="" autocomplete="new-password" ` +
                `placeholder="${f.is_set ? "set — type to replace" : "not set"}">`;
      break;
    case "select": {
      const opts = f.choices
        ? f.choices.map((c) => ({ name: String(c), label: String(c) }))
        : optionList(f.options);
      const current = String(f.value ?? "");
      control = `<select data-key="${escapeHtml(f.key)}" data-kind="select">` +
        opts.map((o) => `<option value="${escapeHtml(o.name)}"` +
          `${o.name === current ? " selected" : ""}>${escapeHtml(o.label)}</option>`).join("") +
        `</select>`;
      break;
    }
    case "pick":
      control = pickList(f.key, f.value || [], optionList(f.options), true, f.ordered);
      break;
    case "pick-string":
      control = pickList(f.key, String(f.value || "").toLowerCase().split(/[\s,]+/)
                                 .filter(Boolean), optionList(f.options), false, false);
      break;
    case "datalist": {
      // A real dropdown of what is actually in the library, but still a text
      // box: a folder's name means that folder, and any other text matches any
      // part of a path, so typing "2024" to catch every folder from that year
      // has to keep working.
      const id = `list-${f.key.replace(/\W/g, "-")}`;
      const opts = optionList(f.options);
      control = `<input type="text" list="${id}" data-key="${escapeHtml(f.key)}" ` +
                `data-kind="text" value="${escapeHtml(f.value ?? "")}" ` +
                `placeholder="${opts.length ? "any folder" : ""}">` +
                `<datalist id="${id}">` +
                opts.map((o) => `<option value="${escapeHtml(o.name)}">` +
                                `${escapeHtml(o.label)}</option>`).join("") +
                `</datalist>`;
      break;
    }
    case "tiers":
      control = tiersEditor(f);
      break;
    case "csv":
      control = `<input type="text" data-key="${escapeHtml(f.key)}" data-kind="csv" ` +
                `value="${escapeHtml((f.value || []).join(", "))}" ` +
                `placeholder="comma separated">`;
      break;
    case "numbers":
      control = `<input type="text" data-key="${escapeHtml(f.key)}" data-kind="numbers" ` +
                `value="${escapeHtml((f.value || []).join(", "))}" ` +
                `placeholder="${f.nullable ? "empty = automatic" : "comma separated"}">`;
      break;
    case "json":
      if (plain) { control = editorBox(f); break; }
      control = `<textarea rows="${jsonRows(f.value)}" data-key="${escapeHtml(f.key)}" ` +
                `data-kind="json" spellcheck="false">` +
                `${escapeHtml(JSON.stringify(f.value ?? null, null, 1))}</textarea>`;
      break;
    default:
      control = `<input type="text" data-key="${escapeHtml(f.key)}" data-kind="text" ` +
                `value="${escapeHtml(f.value ?? "")}">`;
  }

  const note = `<div class="hint">${markdownish(f.note)}</div>`;
  if (opts.row) {
    wrap.className = "row" + (wide ? " is-wide" : "");
    wrap.dataset.row = f.key;
    const def = showVal(f, f.default);
    const where = opts.showSec ? `<span class="where">${escapeHtml(f.secLabel)}</span>` : "";
    wrap.innerHTML =
      `<div class="l"><h3>${escapeHtml(f.label)}</h3>${where}${note}` +
      `<div class="meta"><button type="button" class="lk" data-det="1">Details</button>` +
      `<code class="kk" hidden>${escapeHtml(f.key)}</code>` +
      `<span>Default ${escapeHtml(def)}</span>` +
      `<span>${f.live ? "Applies live" : "Applies on restart"}</span>` +
      (f.advanced ? `<span class="adv">advanced</span>` : "") +
      `<span class="ch" hidden>Changed</span>` +
      `<button type="button" class="lk rs" data-reset="${escapeHtml(f.key)}"` +
      `${same(f, f.value, f.default) ? " hidden" : ""}>Reset to default</button></div></div>` +
      `<div class="r">${control}</div>`;
    return wrap;
  }
  const badge = f.live ? "" : `<span class="badge-restart" ` +
    `title="Saved now; the frame picks it up when it restarts">restart</span>`;
  const explainFirst = f.kind === "tiers";
  wrap.innerHTML = `<label>${escapeHtml(f.label)}${badge}</label>` +
                   (explainFirst ? note : "") + control +
                   (explainFirst ? "" : note) +
                   `<details class="keydetails"><summary>Details</summary>` +
                   `<div class="hint key">${f.key}</div></details>`;
  return wrap;
}

/* ---- plain editors for the settings that are really lists ----------------
   The sleep schedule, the dimming schedule, the push buttons and the keyboard
   keys are dictionaries in the config file.  Nobody should have to read one to
   turn the screen off at night, so each gets rows with a day, a time, a pin or
   a key instead of braces.  What reaches the frame is the same dictionary the
   config file holds; only the way of typing it has changed. */
const DAY_CHOICES = [
  ["all", "Every day"], ["weekday", "Weekdays"], ["weekend", "Weekends"],
  ["monday", "Monday"], ["tuesday", "Tuesday"], ["wednesday", "Wednesday"],
  ["thursday", "Thursday"], ["friday", "Friday"], ["saturday", "Saturday"],
  ["sunday", "Sunday"],
];
const DAY_ALIASES = { daily: "all", "*": "all" };
const ACTION_CHOICES = [
  ["next", "Next picture"], ["previous", "Previous picture"],
  ["pause", "Pause or resume"], ["display_toggle", "Screen on or off"],
  ["info_toggle", "Show or hide the caption"], ["clock_toggle", "Show or hide the clock"],
  ["delete", "Remove the picture"], ["quit", "Quit"],
];
const ACTION_LABELS = Object.fromEntries(ACTION_CHOICES);
const KEY_CHOICES = (() => {
  const named = [
    ["KEY_RIGHT", "Right arrow"], ["KEY_LEFT", "Left arrow"], ["KEY_UP", "Up arrow"],
    ["KEY_DOWN", "Down arrow"], ["KEY_SPACE", "Space"], ["KEY_ENTER", "Enter"],
    ["KEY_ESC", "Esc"], ["KEY_TAB", "Tab"], ["KEY_BACKSPACE", "Backspace"],
    ["KEY_DELETE", "Delete"], ["KEY_HOME", "Home"], ["KEY_END", "End"],
    ["KEY_PAGEUP", "Page up"], ["KEY_PAGEDOWN", "Page down"],
    ["KEY_NEXTSONG", "Media: next"], ["KEY_PREVIOUSSONG", "Media: previous"],
    ["KEY_PLAYPAUSE", "Media: play/pause"],
  ];
  const letters = [..."ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"].map((c) => [`KEY_${c}`, c]);
  const fkeys = Array.from({ length: 12 }, (_, i) => [`KEY_F${i + 1}`, `F${i + 1}`]);
  return named.concat(letters, fkeys);
})();
const KEY_LABELS = Object.fromEntries(KEY_CHOICES);
const keyLabel = (k) => KEY_LABELS[k] || k;

const choiceOptions = (choices, current) => {
  const list = choices.some(([v]) => v === current) ? choices : choices.concat([[current, current]]);
  return list.map(([v, l]) => `<option value="${escapeHtml(v)}"` +
    `${v === current ? " selected" : ""}>${escapeHtml(l)}</option>`).join("");
};
const removeButton = () =>
  `<button type="button" class="ed-remove" data-remove>Remove</button>`;
const RANGE = /^(\d\d:\d\d)-(\d\d:\d\d)$/;

const EDITORS = {
  "power.schedule": {
    rows(value) {
      const rows = [];
      for (const [day, list] of Object.entries(value || {})) {
        for (const item of [].concat(list)) {
          const m = RANGE.exec(String(item));
          rows.push({ day: DAY_ALIASES[day] || day, from: m ? m[1] : "22:30", to: m ? m[2] : "07:00" });
        }
      }
      return rows;
    },
    html(value) {
      const rows = this.rows(value);
      return (rows.length ? rows.map((r) => `<div class="ed-row">
        <label>Days <select data-w="day">${choiceOptions(DAY_CHOICES, r.day)}</select></label>
        <label>Off from <input data-w="from" type="time" value="${r.from}"></label>
        <label>until <input data-w="to" type="time" value="${r.to}"></label>
        ${removeButton()}</div>`).join("")
        : `<p class="ed-empty">The screen never goes off by itself.</p>`) +
        `<button type="button" class="btn ed-add" data-add>Add a time</button>`;
    },
    read(box) {
      const out = {};
      box.querySelectorAll(".ed-row").forEach((row) => {
        const day = row.querySelector('[data-w="day"]').value;
        const from = row.querySelector('[data-w="from"]').value;
        const to = row.querySelector('[data-w="to"]').value;
        if (from && to) (out[day] = out[day] || []).push(`${from}-${to}`);
      });
      return out;
    },
    add(value) {
      const out = JSON.parse(JSON.stringify(value || {}));
      out.all = [].concat(out.all || [], "22:30-07:00");
      return out;
    },
  },
  "power.dim_schedule": {
    rows(value) {
      return Object.entries(value || {}).map(([range, level]) => {
        const m = RANGE.exec(range);
        return { from: m ? m[1] : "19:00", to: m ? m[2] : "22:30",
                 level: Math.round(Number(level) * 100) || 45 };
      });
    },
    html(value) {
      const rows = this.rows(value);
      return (rows.length ? rows.map((r) => `<div class="ed-row">
        <label>Dim from <input data-w="from" type="time" value="${r.from}"></label>
        <label>until <input data-w="to" type="time" value="${r.to}"></label>
        <label class="ed-wide">Brightness
          <span class="ed-level"><input data-w="level" type="range" min="5" max="100" step="5"
            value="${r.level}"><output>${r.level}%</output></span></label>
        ${removeButton()}</div>`).join("")
        : `<p class="ed-empty">The screen is never dimmed.</p>`) +
        `<button type="button" class="btn ed-add" data-add>Add a time</button>`;
    },
    read(box) {
      const out = {};
      box.querySelectorAll(".ed-row").forEach((row) => {
        const from = row.querySelector('[data-w="from"]').value;
        const to = row.querySelector('[data-w="to"]').value;
        const level = Number(row.querySelector('[data-w="level"]').value);
        if (from && to) out[`${from}-${to}`] = Math.round(level) / 100;
      });
      return out;
    },
    add(value) {
      const out = JSON.parse(JSON.stringify(value || {}));
      out["19:00-22:30" in out ? "21:00-23:00" : "19:00-22:30"] = 0.45;
      return out;
    },
  },
  "input.gpio_buttons": {
    rows(value) { return Object.entries(value || {}).map(([action, pin]) => ({ action, pin })); },
    html(value) {
      const rows = this.rows(value);
      const free = ACTION_CHOICES.some(([a]) => !(a in (value || {})));
      return (rows.length ? rows.map((r) => `<div class="ed-row">
        <label>Button for <select data-w="action">${choiceOptions(ACTION_CHOICES, r.action)}</select></label>
        <label>is wired to pin <input data-w="pin" type="number" min="0" max="40" step="1"
          value="${escapeHtml(r.pin)}"></label>${removeButton()}</div>`).join("")
        : `<p class="ed-empty">No push buttons are wired to the frame.</p>`) +
        `<button type="button" class="btn ed-add" data-add${free ? "" : " disabled"}>Add a button</button>`;
    },
    read(box) {
      const out = {};
      box.querySelectorAll(".ed-row").forEach((row) => {
        const action = row.querySelector('[data-w="action"]').value;
        const pin = row.querySelector('[data-w="pin"]').value;
        if (pin !== "") out[action] = Math.round(Number(pin));
      });
      return out;
    },
    add(value) {
      const out = { ...(value || {}) };
      const action = ACTION_CHOICES.map(([a]) => a).find((a) => !(a in out));
      const used = new Set(Object.values(out).map(Number));
      const pin = [17, 27, 22, 23, 24, 25, 5, 6, 12, 13, 16, 19, 20, 21, 26]
        .find((p) => !used.has(p)) ?? 17;
      if (action) out[action] = pin;
      return out;
    },
  },
  "input.keymap": {
    html(value) {
      const map = value || {};
      const actions = ACTION_CHOICES.map(([a]) => a).concat(Object.keys(map).filter((a) => !(a in ACTION_LABELS)));
      return `<p class="ed-hint">Type the key names, separated by commas. Letters, digits, F1\u2013F12, Space, Enter, Esc, Tab and the arrow keys all work.</p>` +
        actions.map((action) => `<div class="ed-row ed-keyrow" data-action="${escapeHtml(action)}">
          <span class="ed-name">${escapeHtml(ACTION_LABELS[action] || action)}</span>
          <input data-w="keys" type="text" spellcheck="false" placeholder="no key"
            aria-label="Keys for ${escapeHtml(ACTION_LABELS[action] || action)}"
            value="${escapeHtml((map[action] || []).map(keyLabel).join(", "))}"></div>`).join("");
    },
    read(box) {
      const out = {};
      const byLabel = Object.fromEntries(KEY_CHOICES.map(([k, l]) => [l.toLowerCase(), k]));
      box.querySelectorAll(".ed-keyrow").forEach((row) => {
        const keys = row.querySelector("[data-w=keys]").value.split(",")
          .map((s) => s.trim()).filter(Boolean).map((s) => {
            if (/^KEY_/i.test(s)) return s.toUpperCase();
            const hit = byLabel[s.toLowerCase()];
            if (hit) return hit;
            return "KEY_" + s.toUpperCase().replace(/\s+/g, "");
          });
        if (keys.length) out[row.dataset.action] = keys;
      });
      return out;
    },
  },
};

function editorBox(f) {
  return `<div class="editor" data-editor data-key="${escapeHtml(f.key)}" data-kind="list"></div>`;
}

function wireEditor(box) {
  const key = box.dataset.key;
  const ed = EDITORS[key];
  const field = fieldsByKey()[key];
  let value = JSON.parse(JSON.stringify(field ? field.value || {} : {}));
  const draw = () => { box.innerHTML = ed.html(value); };
  const commit = () => {
    send("set_config", { key, value });
    unsaved(key);
  };
  draw();

  box.oninput = (e) => {
    // A slider shows its number while it moves; the frame hears about it when
    // it stops.
    if (e.target.type === "range") e.target.nextElementSibling.textContent = `${e.target.value}%`;
  };
  box.onchange = (e) => {
    const t = e.target;
    if (t.matches("[data-pick]")) {
      if (!t.value) return;
      const row = t.closest("[data-action]");
      const act = row.dataset.action;
      value = { ...value, [act]: [...(value[act] || []), t.value] };
      draw(); commit(); return;
    }
    if (!t.matches("[data-w]") || !ed.read) return;
    value = ed.read(box);
    commit();
    if (t.tagName === "SELECT") draw();
  };
  box.onclick = (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.hasAttribute("data-add")) { value = ed.add(value); draw(); commit(); }
    else if (b.hasAttribute("data-remove")) {
      b.closest(".ed-row").remove();
      value = ed.read(box); draw(); commit();
    } else if (b.dataset.drop) {
      const act = b.closest("[data-action]").dataset.action;
      const left = (value[act] || []).filter((k) => k !== b.dataset.drop);
      value = { ...value };
      if (left.length) value[act] = left; else delete value[act];
      draw(); commit();
    }
  };
}

/* What the status line says after a change.  It names the setting the way the
   page does, not the way the config file does. */
function unsaved(key) {
  const f = fieldsByKey()[key];
  $("#saved").textContent = `${f ? f.label : key} changed. Not saved yet.`;
}

/* ---- address tiers -------------------------------------------------------
   geo.key_order is a list of lists, which as raw JSON is unreadable and as a
   row of checkboxes is wrong — the order inside a line is what does the work.
   One line per tier, keys separated by commas, with a live preview of what
   the current picture's own address would come out as. */
function tiersEditor(f) {
  const text = (f.value || []).map((tier) => (tier || []).join(", ")).join("\n");
  const keys = optionList(f.options);
  return `<div data-tiers data-key="${escapeHtml(f.key)}" data-kind="list">
    <textarea rows="${Math.max(3, (f.value || []).length)}" spellcheck="false"
              class="tiers-text">${escapeHtml(text)}</textarea>
    <div class="tiers-preview">
      <span class="tiers-out">…</span>
      <span class="tiers-source muted"></span>
    </div>
    <details class="tiers-keys">
      <summary>Keys you can use</summary>
      <p class="muted">Click one to add it to the last line. Not every address
        has every key — that is why a line lists alternatives.</p>
      <div class="tiers-chips">${keys.map((k) =>
        `<button type="button" data-add="${escapeHtml(k.name)}" title="${escapeHtml(k.label)}"
                 class="${k.available ? "have" : ""}">${escapeHtml(k.name)}</button>`).join("")}</div>
    </details>
  </div>`;
}

function parseTiers(text) {
  return text.split("\n")
    .map((line) => line.split(",").map((k) => k.trim().toLowerCase()).filter(Boolean))
    .filter((tier) => tier.length);
}

function wireTiers(box) {
  const area = box.querySelector(".tiers-text");
  const out = box.querySelector(".tiers-out");
  const source = box.querySelector(".tiers-source");
  let timer = null;

  const preview = async () => {
    try {
      const res = await fetch("/api/geo/preview", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ detail: "custom", key_order: parseTiers(area.value) }),
      });
      if (!res.ok) return;
      const data = await res.json();
      out.textContent = data.text || "(nothing — none of these keys is in the address)";
      source.textContent = `from ${data.source}`;
      // Mark the keys this particular address actually has, so the chips teach
      // rather than just list.
      const have = new Set(data.available || []);
      box.querySelectorAll("[data-add]").forEach((chip) =>
        chip.classList.toggle("have", have.has(chip.dataset.add)));
    } catch (err) { /* the frame is busy or down; the preview is optional */ }
  };

  const commit = () => {
    const value = parseTiers(area.value);
    send("set_config", { key: box.dataset.key, value });
    $("#saved").textContent =
      `${box.dataset.key} = ${value.length} tier${value.length === 1 ? "" : "s"}` +
      "  (not yet written to the config file)";
  };

  area.oninput = () => {
    clearTimeout(timer);
    timer = setTimeout(preview, 250);
  };
  area.onchange = commit;
  box.onclick = (e) => {
    const chip = e.target.closest("[data-add]");
    if (!chip) return;
    const lines = area.value.split("\n");
    const last = lines.length - 1;
    lines[last] = lines[last].trim()
      ? `${lines[last].replace(/,\s*$/, "")}, ${chip.dataset.add}`
      : chip.dataset.add;
    area.value = lines.join("\n");
    commit();
    preview();
  };
  preview();
}

function jsonRows(value) {
  return Math.min(14, Math.max(3, JSON.stringify(value ?? null, null, 1).split("\n").length));
}

/* Only backticks and ** ** — the notes are ours, not user input, but they are
   still escaped first so a stray < in a strftime example cannot inject. */
function markdownish(text) {
  return escapeHtml(text || "")
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
}

function wireControl(el) {
  if (el.dataset.kind === "list") return;          // handled by wirePickList
  const commit = () => {
    let value;
    switch (el.dataset.kind) {
      case "bool": value = el.checked; break;
      case "int": value = Math.round(Number(el.value)); break;
      case "number": value = Number(el.value); break;
      case "csv":
        value = el.value.split(",").map((s) => s.trim()).filter(Boolean);
        break;
      case "numbers": {
        const parts = el.value.split(",").map((s) => s.trim()).filter(Boolean);
        value = parts.length ? parts.map(Number) : null;
        if (value && value.some((n) => Number.isNaN(n))) return note(el, "not a number");
        break;
      }
      case "json":
        try {
          value = JSON.parse(el.value);
        } catch (err) {
          return note(el, `not valid JSON: ${err.message}`);
        }
        break;
      default: value = el.value;
    }
    if (el.type === "password" && el.value === "") return;   // unchanged
    el.classList.remove("bad");
    send("set_config", { key: el.dataset.key, value });
    $("#saved").textContent =
      `${el.dataset.key} = ${el.type === "password" ? "••••••••" : JSON.stringify(value)}` +
      "  (not yet written to the config file)";
  };
  el.onchange = commit;
}

function note(el, message) {
  el.classList.add("bad");
  $("#saved").textContent = `${el.dataset.key}: ${message} — not saved`;
}

/* ---- tick-and-reorder list ----------------------------------------------
   Used for the caption elements, where order is the whole point ("Place ·
   Date" and "Date · Place" are different captions), and for the mat styles
   and transitions, where it is not: ticking several means "choose between
   these".  `asArray` sends a JSON array; otherwise a space-separated string,
   which is the form picframe used and the config still accepts. */
function pickList(key, chosen, available, asArray, reorder) {
  const known = (available.length ? available : chosen)
    .map((f) => (typeof f === "string" ? { name: f, label: f } : f));
  const byName = Object.fromEntries(known.map((f) => [f.name, f.label]));
  const rows = [
    ...chosen.filter((n) => n in byName).map((n) => ({ name: n, on: true })),
    ...known.filter((f) => !chosen.includes(f.name)).map((f) => ({ name: f.name, on: false })),
  ].map(({ name, on }) => `
    <li data-name="${escapeHtml(name)}" class="${on ? "on" : ""}">
      <label><input type="checkbox" ${on ? "checked" : ""}>
        <span>${escapeHtml(byName[name])}</span></label>
      ${reorder ? `<button type="button" data-move="-1" title="Move up">▲</button>
      <button type="button" data-move="1" title="Move down">▼</button>` : ""}
    </li>`).join("");
  return `<ol class="caption-list" data-pick-list data-key="${escapeHtml(key)}" data-kind="list"
              data-array="${asArray ? 1 : 0}"${reorder ? " data-ordered" : ""}>${rows}</ol>`;
}

function wirePickList(list) {
  const asArray = list.dataset.array === "1";
  const commit = () => {
    const names = [...list.querySelectorAll("li")]
      .filter((li) => li.querySelector("input").checked)
      .map((li) => li.dataset.name);
    // A mat style is a string, as picframe had it; the rest are real lists.
    const value = asArray ? names : (names.join(" ") || "single");
    send("set_config", { key: list.dataset.key, value });
    $("#saved").textContent =
      `${list.dataset.key} = ${asArray ? `[${names.join(", ")}]` : value}` +
      "  (not yet written to the config file)";
  };
  list.onclick = (e) => {
    const move = e.target.closest("[data-move]");
    if (!move) return;
    const li = move.closest("li");
    const up = Number(move.dataset.move) < 0;
    const sibling = up ? li.previousElementSibling : li.nextElementSibling;
    if (!sibling) return;
    up ? list.insertBefore(li, sibling) : list.insertBefore(sibling, li);
    commit();
  };
  list.onchange = (e) => {
    if (e.target.type !== "checkbox") return;
    e.target.closest("li").classList.toggle("on", e.target.checked);
    commit();
  };
}

/* ------------------------------------------------------------------ theme */
/* The choice lives in this browser, not in the frame's configuration: the
   phone in a dark room and the laptop at the desk are looking at the same
   frame and want different answers. */
const themePicker = $("#theme");
try {
  themePicker.value = localStorage.getItem("picframe3-theme") || "auto";
} catch (err) { themePicker.value = "auto"; }
themePicker.onchange = () => {
  const choice = themePicker.value;
  if (choice === "auto") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = choice;
  try { localStorage.setItem("picframe3-theme", choice); } catch (err) { /* private window */ }
};
const markThemePills = () => document.querySelectorAll("[data-theme-pick]").forEach((b) =>
  b.setAttribute("aria-pressed", String(b.dataset.themePick === themePicker.value)));
document.querySelectorAll("[data-theme-pick]").forEach((b) => {
  b.onclick = () => { themePicker.value = b.dataset.themePick; themePicker.onchange(); markThemePills(); };
});
markThemePills();

/* A confirmation, not a permanent fixture: it says what happened and then
   goes away by itself, unless something else has written to the line since. */
let flashTimer = null;
function flashStatus(text, ms = 4000) {
  const el = $("#saved");
  el.textContent = text;
  clearTimeout(flashTimer);
  flashTimer = setTimeout(() => {
    if (el.textContent === text) el.textContent = "";
  }, ms);
}

$("#save").onclick = async () => {
  const btn = $("#save"), label = btn.textContent;
  if (btn.disabled) return;
  /* Show that something is happening: a spinner and "Saving…" for at least
     a moment (the write itself can be over in a few milliseconds, which
     reads as nothing having happened), then a tick. */
  btn.disabled = true;
  btn.classList.add("is-busy");
  btn.textContent = "Saving…";
  $("#saved").textContent = "";
  const started = Date.now();
  try {
    await api("/api/config?persist=true", { method: "PATCH", body: "{}" });
    const wait = 600 - (Date.now() - started);
    if (wait > 0) await new Promise((r) => setTimeout(r, wait));
    take(); refreshChrome();
    flashStatus("Saved to the config file.");
    btn.classList.remove("is-busy");
    btn.classList.add("is-done");
    btn.textContent = "Saved";
    await new Promise((r) => setTimeout(r, 1400));
  } catch (err) {
    $("#saved").textContent = `Could not save: ${err.message}`;
  } finally {
    btn.classList.remove("is-busy", "is-done");
    btn.textContent = label;
    btn.disabled = false;
  }
};
$("#reload").onclick = async () => {
  await send("reload");
  SAVED = {}; ALL = [];
  await loadSettings();
  $("#saved").textContent = "Reloaded from the config file.";
};
$("#restart").onclick = () => restartFrame();
$("#restart-now").onclick = () => restartFrame();
$("#shutdown").onclick = () => shutDownFrame();

/* ------------------------------------------------------------------ restart
   Several settings — the MQTT broker, the HTTP port, which folders are
   indexed — can only be picked up by a fresh process.  Saving first is the
   default, because a restart would otherwise throw away the very changes it
   is being asked to apply. */
let restarting = false;

async function restartFrame() {
  if (restarting) return;
  const unsaved = state && state.unsaved_changes;
  const question = unsaved
    ? "Save the settings and restart the frame?\n\nThe picture goes dark for a few seconds."
    : "Restart the frame?\n\nThe picture goes dark for a few seconds.";
  if (!confirm(question)) return;

  restarting = true;
  for (const id of ["#restart", "#restart-now"]) {
    $(id).disabled = true;
    $(id).textContent = "Restarting…";
  }
  $("#saved").textContent = "Restarting the frame…";
  try {
    // The frame stops answering as soon as it acts on this, so a failed fetch
    // here is the expected case, not an error.
    await fetch("/api/restart?save=true", { method: "POST" });
  } catch (err) { /* it went down mid-reply */ }
  waitForTheFrame();
}

async function waitForTheFrame(attempt = 0) {
  if (attempt > 60) {                     // two minutes
    $("#saved").textContent =
      "The frame has not come back. Check: journalctl -u picframe3@pi -n 40";
    restarting = false;
    $("#restart").disabled = false;
    $("#restart").textContent = "Restart the frame";
    $("#restart-now").disabled = false;
    $("#restart-now").textContent = "Save & restart";
    return;
  }
  await new Promise((done) => setTimeout(done, 2000));
  try {
    const res = await fetch("/api/health", { cache: "no-store" });
    if (res.ok) return location.reload();
  } catch (err) { /* still down */ }
  $("#saved").textContent = `Restarting the frame… (${(attempt + 1) * 2}s)`;
  waitForTheFrame(attempt + 1);
}

/* ------------------------------------------------------------------ updates
   A quiet note beside the version, and nothing anywhere else: the frame looks
   on GitHub once a day, and says here when there is something newer. The
   Update button starts a helper outside the frame that keeps a copy of this
   version and puts it back if the new one does not start. */
let pageVersion = null;
let updateCheckSaid = "";

function updateDate(sec) {
  if (!sec) return "";
  return new Date(sec * 1000).toLocaleString([], {
    day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

function renderUpdate() {
  const u = state.update || {};
  const job = u.job || {};
  const version = state.version || "";

  /* The frame came back on a new version: this page is the old one, so load
     the new one rather than run old buttons against a new frame. */
  if (version) {
    if (pageVersion && version !== pageVersion) { location.reload(); return; }
    pageVersion = pageVersion || version;
  }

  $("#frame-version").textContent = state.version ? `picframe3 ${state.version}` : "";
  /* The Pi's serial number, for labelling the box.  Not every machine has one. */
  $("#frame-serial-line").hidden = !state.serial;
  $("#frame-serial").textContent = state.serial || "";
  $("#verbtn").textContent = state.version ? `picframe3 ${state.version} \u00b7 What\u2019s new` : "What\u2019s new";
  $("#update-check").hidden = !(version && u.enabled);
  $("#update-check-said").textContent = u.enabled ? updateCheckSaid : "";

  const parts = [];
  let install = false, command = false, log = false;
  const running = job.state === "running";
  if (running) {
    parts.push(`Updating… ${job.message || "Working on it"}.`,
      "The frame keeps showing pictures, then restarts once. " +
      "This page reloads by itself when it is back.");
  }
  if (u.available && !running) {
    parts.push(`picframe3 ${u.latest} is available. This frame has ${u.current}.`);
    if (u.can_install) install = true; else command = true;
  }
  if (job.state === "failed" && !running) {
    parts.push(`The last update did not work. ${job.message}`);
    log = true;
  } else if (job.state === "done" && job.from && job.to &&
             job.from !== job.to && job.to === u.current) {
    parts.push(`Updated from ${job.from} to ${job.to} on ${updateDate(job.updated)}.`);
    log = true;
  }

  const note = $("#update-note");
  note.hidden = parts.length === 0;
  $("#update-text").textContent = parts.join(" ");
  const button = $("#update-install");
  /* Pressed: stays "Starting the update…" until the helper says it is
     running (or a minute has passed), so it cannot be pressed twice. */
  if (button.dataset.busy && (running || Date.now() - Number(button.dataset.busy) > 60000)) {
    delete button.dataset.busy;
  }
  button.hidden = !install && !button.dataset.busy;
  if (install && !button.dataset.busy) {
    button.disabled = false;
    button.textContent = `Update to ${u.latest}`;
  }
  $("#update-how").hidden = !command;
  const pre = $("#update-command");
  pre.hidden = !command;
  pre.textContent = command ? u.command || "" : "";
  $("#update-log").hidden = !log;
  if (!log) $("#update-log-text").hidden = true;
}

async function lookForUpdate() {
  updateCheckSaid = "looking…";
  renderUpdate();
  try {
    const res = await fetch("/api/update/check", { method: "POST" });
    const u = await res.json();
    state.update = u;
    updateCheckSaid = u.error ? `could not look: ${u.error}`
      : u.available ? "" : "this is the newest version";
  } catch (err) {
    updateCheckSaid = "could not look just now";
  }
  renderUpdate();
}

async function installUpdate() {
  const u = state.update || {};
  const unsaved = state && state.unsaved_changes;
  if (!confirm(
    `Update the frame to picframe3 ${u.latest}?\n\n` +
    (unsaved ? "Your unsaved settings are saved first. " : "") +
    "It takes a few minutes. The frame keeps showing pictures, then restarts " +
    "once. If the new version does not start properly, the frame goes back " +
    "to this one by itself."
  )) return;
  const button = $("#update-install");
  button.dataset.busy = String(Date.now());
  button.disabled = true;
  button.textContent = "Starting the update…";
  try {
    const res = await fetch("/api/update/install?save=true", { method: "POST" });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      $("#update-text").textContent =
        body.detail || "The update could not be started.";
      delete button.dataset.busy;
      button.disabled = false;
      button.textContent = `Update to ${u.latest}`;
      return;
    }
  } catch (err) {
    /* the frame may already be on its way down */
  }
}

async function showUpdateLog() {
  const pre = $("#update-log-text");
  if (!pre.hidden) { pre.hidden = true; return; }
  try {
    const res = await fetch("/api/update/log", { cache: "no-store" });
    const body = await res.json();
    pre.textContent = body.log || "There is no log of the last update.";
  } catch (err) {
    pre.textContent = "The log could not be read just now.";
  }
  pre.hidden = false;
}

$("#update-check").onclick = () => lookForUpdate();
$("#update-install").onclick = () => installUpdate();
$("#update-log").onclick = () => showUpdateLog();

/* ---- The frame's log ------------------------------------------------------
   What `journalctl` shows over SSH, for people who would rather not. The frame
   takes passwords, mail addresses and coordinates out before it answers. */
function closeFrameLog() {
  $("#log-box").hidden = true;
  $("#log-show").textContent = "Show log";
  $("#log-show").setAttribute("aria-expanded", "false");
}

async function loadFrameLog() {
  const pre = $("#log-text"), note = $("#log-note");
  const again = $("#log-refresh"), copy = $("#log-copy");
  again.disabled = true;
  note.textContent = "Reading the log…";
  try {
    const body = await api("/api/log");
    pre.textContent = body.log || "";
    pre.hidden = copy.hidden = !body.log;
    note.textContent = !body.log ? "The log is empty."
      : body.source === "memory"
        ? "Newest line at the bottom. The system's own log can't be read here, " +
          "so this begins with the frame's last start."
        : "Newest line at the bottom.";
    pre.scrollTop = pre.scrollHeight;
  } catch (err) {
    note.textContent = "The log could not be read just now.";
  }
  again.disabled = false;
}

async function toggleFrameLog() {
  if (!$("#log-box").hidden) { closeFrameLog(); return; }
  $("#log-box").hidden = false;
  $("#log-show").textContent = "Hide log";
  $("#log-show").setAttribute("aria-expanded", "true");
  await loadFrameLog();
}

/* navigator.clipboard only exists on https and localhost, and a frame is
   neither, so the old way has to do: select it in a box and say "copy". */
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (err) { /* plain http */ }
  const box = document.createElement("textarea");
  box.value = text;
  box.setAttribute("readonly", "");
  box.style.cssText = "position:fixed;top:0;left:0;opacity:0";
  document.body.appendChild(box);
  box.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch (err) { ok = false; }
  box.remove();
  return ok;
}

async function copyFrameLog() {
  const version = $("#frame-version").textContent.trim();
  /* Between fences, GitHub shows it as it is; without them a "#12" in a file
     name becomes a link to an issue. */
  const ok = await copyText(
    (version ? version + "\n" : "") + "```\n" + $("#log-text").textContent + "\n```\n");
  const said = $("#log-said");
  said.textContent = ok ? "Copied" : "Could not copy. Select the text and copy it by hand.";
  setTimeout(() => { said.textContent = ""; }, ok ? 2500 : 6000);
}

$("#log-show").onclick = () => toggleFrameLog();
$("#log-refresh").onclick = () => loadFrameLog();
$("#log-copy").onclick = () => copyFrameLog();

/* What's new: the history of every version, from the changelog that is
   written out of the commit messages and ships with the code.  Fetched the
   first time the link is pressed, then kept. */
let changelogLoaded = false;

async function toggleChangelog() {
  const box = $("#changelog");
  if (!box.hidden) { box.hidden = true; return; }
  if (!changelogLoaded) {
    box.textContent = "Loading…";
    box.hidden = false;
    try {
      const res = await fetch("/api/changelog");
      const log = await res.json();
      box.innerHTML = renderChangelog(log);
      changelogLoaded = true;
    } catch (err) {
      box.textContent = "The changelog could not be loaded just now.";
    }
  }
  box.hidden = false;
}

function renderChangelog(log) {
  const versions = log.versions || [];
  if (!versions.length) return "<p class=\"muted\">No changelog in this version.</p>";
  return versions.map((v) => {
    const items = v.items.map((item) => {
      const text = escapeHtml(item.text).replace(/#(\d+)/g,
        (_, n) => log.repo
          ? `<a href="${log.repo}/issues/${n}" target="_blank" rel="noopener">#${n}</a>`
          : `#${n}`);
      return `<li>${text}</li>`;
    }).join("");
    return `<h4>${escapeHtml(v.version)} <span class="muted">${escapeHtml(v.date)}</span></h4><ul>${items}</ul>`;
  }).join("");
}


/* ----------------------------------------------------------------- shutdown
   Not a restart with nothing after it: the Pi powers off and only the power
   switch brings it back, which is why this one does not wait for the frame to
   return and why it sits in the "rarely needed" strip rather than beside
   Save. Saving first, as a restart does — the settings would otherwise go with
   it. */
async function shutDownFrame() {
  const unsaved = state && state.unsaved_changes;
  if (!confirm(
    (unsaved ? "Save the settings and shut the frame down?\n\n"
             : "Shut the frame down?\n\n") +
    "The Pi powers off. Wait for the screen to go dark before pulling the " +
    "plug — and the frame comes back only when the power is switched on again."
  )) return;

  const button = $("#shutdown");
  button.disabled = true;
  button.textContent = "Shutting down…";
  $("#saved").textContent = "Shutting the frame down…";
  try {
    const res = await fetch("/api/shutdown?save=true", { method: "POST" });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      $("#saved").textContent = body.detail || "The frame could not shut down.";
      button.disabled = false;
      button.textContent = "Shut the frame down";
      return;
    }
  } catch (err) { /* it went down mid-reply, which is the point */ }
  $("#saved").textContent =
    "Powering off. Wait for the screen to go dark before pulling the plug.";
}

function renderRestartNotice() {
  const notice = $("#restart-notice");
  if (!state) return;
  const pending = state.restart_required || [];
  const unsaved = !!state.unsaved_changes;

  /* The save bar is on screen at all times, so it is where "there is something
     to save" belongs — a notice at the top of a page you have scrolled away
     from is a notice nobody is looking at.  That leaves the notice the one
     thing only it can say: which settings are waiting for a restart. */
  for (const sel of [".save-bar"]) {
    const bar = document.querySelector(sel);
    if (bar) bar.classList.toggle("is-clean", !unsaved);
  }
  $("#save-state").hidden = !unsaved;
  /* "Saved" and "Waiting to be saved" can never both be true. */
  if (unsaved && $("#saved").textContent === "Saved to the config file.") {
    $("#saved").textContent = "";
  }

  if (!pending.length) { notice.hidden = true; return; }
  notice.hidden = false;
  $("#restart-headline").textContent = pending.length === 1
    ? "One setting needs a restart"
    : `${pending.length} settings need a restart`;
  $("#restart-detail").textContent =
    pending.join(", ") +
    (unsaved ? " — these will be saved to the config file first." : "");
  $("#restart-now").hidden = false;
}

/* --------------------------------------------------------------- utils */
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function fmt(n) { return (n ?? 0).toLocaleString(); }
/* A size as somebody reads it: 940 MB, 12.4 GB — never 12884901888. */
function bytes(n) {
  n = Number(n || 0);
  const units = ["bytes", "kB", "MB", "GB", "TB"];
  let unit = 0;
  while (n >= 1000 && unit < units.length - 1) { n /= 1000; unit += 1; }
  return `${unit === 0 ? n : n.toFixed(n < 10 ? 1 : 0)} ${units[unit]}`;
}
function duration(sec) {
  sec = Math.round(sec || 0);
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${m}m`;
  return `${m}m`;
}

/* Click the serial number to copy it. */
document.addEventListener("click", async (event) => {
  const button = event.target.closest("#frame-serial");
  if (!button) return;
  const said = $("#frame-serial-said");
  try {
    await navigator.clipboard.writeText(button.textContent);
    said.textContent = "Copied";
  } catch (err) {
    /* No clipboard on plain http: select the text so Ctrl+C works. */
    const range = document.createRange();
    range.selectNodeContents(button);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    said.textContent = "Press Ctrl+C to copy";
  }
  setTimeout(() => { said.textContent = ""; }, 2500);
});
