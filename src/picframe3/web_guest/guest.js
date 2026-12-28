/* The page for guests: add a photograph, see it on the frame, pause.  No
   framework, no outside requests.  Everything it can ask for is written out in
   control/guest.py. */
"use strict";

const $ = (sel) => document.querySelector(sel);
const LOST = "The frame could not be reached. Is your phone still on the Wi-Fi?";

async function ask(path, method) {
  let res;
  try { res = await fetch(`/add/${path}`, { method: method || "GET" }); }
  catch { throw new Error(LOST); }
  const reply = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof reply.detail === "string" ? reply.detail
    : `The frame answered ${res.status}.`);
  return reply;
}

function say(text, bad) {
  const p = $("#said");
  p.textContent = text;
  p.classList.toggle("bad", !!bad);
  p.hidden = !text;
}

/* ------------------------------------------------------------- the frame */
let info = null;
let added = false;          // has this guest put a photograph up yet?

function minutes(seconds) {
  const m = Math.max(1, Math.round(seconds / 60));
  return m === 1 ? "in a minute" : `in ${m} minutes`;
}

function drawFrame() {
  $("#pick").disabled = !info || !info.ready;
  if (!info) return;
  $("#note").textContent = info.ready
    ? `${info.videos ? "Photos and videos" : "Photos"}, up to ${info.max_file_mb} MB each.`
    : "Adding photos does not work on this frame at the moment.";
  $("#files").accept = "image/*," + (info.videos ? "video/*," : "") + ".heic,.heif,.avif";
  // The buttons are for looking at the photograph that was just added.  A
  // paused frame has them too, or a reloaded page could not end the pause.
  $("#controls").hidden = !(info.controls && (added || info.paused));
  const pause = $("#pause");
  pause.textContent = info.paused ? "Continue" : "Pause";
  pause.dataset.press = info.paused ? "resume" : "pause";
  $("#paused").hidden = !info.paused;
  $("#paused").textContent = info.pause_left == null ? "The slideshow is paused."
    : `Paused. The slideshow carries on by itself ${minutes(info.pause_left)}.`;
}

async function refresh() {
  try { info = await ask("status"); drawFrame(); }
  catch (err) { if (!info) { drawFrame(); say(err.message, true); } }
}
// Asked for rather than streamed: a stream would hold one of the frame's few
// connections for as long as a phone has the page open.
setInterval(() => { if (!document.hidden && (!info || !$("#controls").hidden)) refresh(); }, 4000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });

document.querySelectorAll("[data-press]").forEach((button) => {
  button.onclick = async () => {
    try {
      await ask(`control/${button.dataset.press}`, "POST");
      say("");
      setTimeout(refresh, 400);
    } catch (err) { say(err.message, true); }
  };
});

/* ------------------------------------------------------------ the photos */
/* One at a time, in the order they were chosen, so that the first one chosen
   is the first one on the frame. */
const queue = [];
let sending = null;
let showNext = false;       // the next photograph to arrive goes straight up

$("#pick").onclick = () => $("#files").click();
$("#files").onchange = (e) => {
  const files = [...e.target.files];
  e.target.value = "";
  if (!files.length) return;
  say("");
  showNext = true;
  for (const file of files) {
    const item = row(file);
    const dot = file.name.lastIndexOf(".");
    const ext = dot < 0 ? "" : file.name.slice(dot).toLowerCase();
    if (!info.extensions.includes(ext)) fail(item, "The frame cannot show this kind of file.");
    else if (file.size > info.max_file_mb * 1048576)
      fail(item, `Larger than the ${info.max_file_mb} MB the frame takes.`);
    else queue.push(item);
  }
  pump();
};

function row(file) {
  const li = document.createElement("li");
  li.innerHTML = '<span class="pic"></span><span class="name"></span>' +
    '<span class="how">Waiting</span><span class="act"></span>';
  li.querySelector(".name").textContent = file.name;
  if (file.type.startsWith("image/")) {
    // Phones call every photograph image.jpg, so the names tell nobody which
    // is which.  A picture this browser cannot draw is left out.
    const img = new Image();
    img.alt = "";
    img.loading = "lazy";
    img.onerror = () => { img.remove(); URL.revokeObjectURL(img.src); };
    img.src = URL.createObjectURL(file);
    li.querySelector(".pic").appendChild(img);
  }
  $("#photos").appendChild(li);
  return { file, li, ticket: null };
}

function how(item, text, bad) {
  item.li.classList.toggle("bad", !!bad);
  item.li.querySelector(".how").textContent = text;
}
function act(item, text, onclick) {
  const box = item.li.querySelector(".act");
  box.replaceChildren();
  if (!text) return null;
  const button = document.createElement("button");
  button.type = "button";
  button.className = "btn";
  button.textContent = text;
  button.onclick = onclick;
  box.appendChild(button);
  return button;
}
function fail(item, text, again) {
  how(item, text, true);
  if (again) act(item, "Try again", () => { act(item); how(item, "Waiting"); queue.push(item); pump(); });
  else act(item);
}

async function pump() {
  if (sending || !queue.length) return;
  const item = sending = queue.shift();
  try {
    const reply = await send(item);
    item.ticket = reply.ticket;
    how(item, "Added");
    act(item, "Show", () => show(item));
    if (showNext && await show(item)) showNext = false;
  } catch (err) {
    fail(item, err.message, err.again);
  }
  sending = null;
  pump();
}

function send(item) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", `/add/photo?${new URLSearchParams({ name: item.file.name })}`);
    how(item, "Sending…");
    xhr.upload.onprogress = (e) => {
      if (!e.lengthComputable) return;
      const pct = Math.floor((100 * e.loaded) / e.total);
      how(item, pct < 100 ? `Sending… ${pct}%` : "Saving…");
    };
    xhr.onload = () => {
      let reply = {};
      try { reply = JSON.parse(xhr.responseText); } catch { /* not JSON */ }
      if (xhr.status === 200) resolve(reply);
      else reject(new Error(typeof reply.detail === "string" ? reply.detail
        : `The frame answered ${xhr.status}.`));
    };
    xhr.onerror = () => reject(Object.assign(new Error(LOST), { again: true }));
    xhr.send(item.file);
  });
}

async function show(item) {
  how(item, "Getting it ready…");
  const button = item.li.querySelector(".act button");
  if (button) button.disabled = true;
  try {
    await ask(`show/${encodeURIComponent(item.ticket)}`, "POST");
  } catch (err) {
    how(item, err.message, true);
    if (button) button.disabled = false;
    return false;
  }
  how(item, "Added");
  if (button) { button.disabled = false; button.textContent = "Show again"; }
  added = true;
  await refresh();
  say(info && !info.display_on ? "Your photo is on the frame, but its screen is off at the moment."
    : "Your photo is on the frame!");
  return true;
}

window.addEventListener("beforeunload", (e) => {
  if (sending || queue.length) { e.preventDefault(); e.returnValue = ""; }
});

refresh();
