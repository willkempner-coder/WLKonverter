const byId = id => document.getElementById(id);
const project = byId("project"), media = byId("media"), mode = byId("mode");
const review = byId("review"), results = byId("results"), catalog = byId("catalog");
const analyze = byId("analyze"), build = byId("build"), cancel = byId("cancel");
const download = byId("download"), status = byId("status");
let worker, busy, url;

function message(text, error = false) {
  status.textContent = text;
  status.toggleAttribute("data-error", error);
}

function clearDownload() {
  if (url) URL.revokeObjectURL(url);
  url = undefined;
  download.hidden = true;
  download.removeAttribute("href");
}

function refresh() {
  const waveform = mode.value !== "timecode";
  byId("media-options").hidden = !waveform;
  analyze.disabled = Boolean(busy) || !project.files.length || (waveform && !media.files.length);
  build.disabled = Boolean(busy);
  cancel.hidden = !busy;
  review.readOnly = Boolean(busy);
  for (const id of ["project", "media", "mode", "multi", "video-bin", "audio-bin", "scenes", "angles"]) {
    const control = byId(id);
    if (control) control.disabled = Boolean(busy);
  }
}

function selectInputs() {
  results.hidden = true;
  clearDownload();
  message(!project.files.length ? "Choose a Premiere project to start."
    : mode.value !== "timecode" && !media.files.length ? "Choose the media folder or switch to timecode only."
    : "Ready to analyze.");
  refresh();
}

function newWorker() {
  const engine = new Worker(new URL("./worker.mjs", import.meta.url), { type: "module" });
  engine.onerror = () => {
    engine.terminate();
    worker = null;
    busy = null;
    results.hidden = true;
    message("The browser engine stopped. Try again with fewer files or switch to timecode only.", true);
    refresh();
  };
  engine.onmessage = ({ data }) => {
    if (data.type === "status") return message(data.message);
    busy = null;
    if (data.type === "review") {
      review.value = data.review;
      catalog.textContent = data.catalog;
      results.hidden = false;
      message(data.message);
    } else if (data.type === "download") {
      url = URL.createObjectURL(new Blob([data.bytes], { type: "application/octet-stream" }));
      download.href = url;
      download.download = project.files[0].name.replace(/\.prproj$/i, "") + "_bAE.prproj";
      download.hidden = false;
      message(data.message + " Your download is ready.");
      download.focus();
    } else if (data.type === "error") {
      message(data.message, true);
    }
    refresh();
  };
  return engine;
}

for (const control of [project, media, mode, byId("multi"), byId("video-bin"), byId("audio-bin")]) {
  control.addEventListener("change", selectInputs);
}
for (const control of [review, byId("scenes"), byId("angles")]) {
  control.addEventListener("input", clearDownload);
}
analyze.addEventListener("click", () => {
  const file = project.files[0];
  if (!file || !/\.prproj$/i.test(file.name)) return message("Choose a .prproj file.", true);
  if (file.size > 64 * 1024 * 1024) return message("This project exceeds the 64 MB browser limit.", true);
  clearDownload();
  results.hidden = true;
  busy = "analyze";
  refresh();
  try {
    worker ||= newWorker();
    worker.postMessage({ type: "analyze", project: file, mode: mode.value,
      media: mode.value === "timecode" ? [] : [...media.files], videoBin: byId("video-bin").value,
      audioBin: byId("audio-bin").value, multi: byId("multi").checked });
  } catch (error) {
    busy = null;
    message(error.message, true);
    refresh();
  }
});
build.addEventListener("click", () => {
  clearDownload();
  busy = "build";
  message("Building the synced project…");
  refresh();
  worker.postMessage({ type: "build", review: review.value, scenes: byId("scenes").checked, angles: byId("angles").checked });
});
cancel.addEventListener("click", () => {
  worker?.terminate();
  worker = null;
  busy = null;
  selectInputs();
  message("Canceled. Analyze again to restart.");
});
// Remove a previously installed root-scoped ad worker before accepting files.
const serviceWorker = navigator.serviceWorker;
const legacyWorker = new URL("../sw.js", location.href).href;
if (serviceWorker?.controller?.scriptURL === legacyWorker) {
  try {
    const registration = await serviceWorker.getRegistration();
    if (!registration || await registration.unregister()) {
      location.reload();
    } else {
      message("Close this tab and reopen bAE to finish updating the site.", true);
    }
  } catch {
    message("Close this tab and reopen bAE to finish updating the site.", true);
  }
} else {
  selectInputs();
}
