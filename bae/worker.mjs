import { prepareRecording, matchRecording } from "./correlation.mjs";

const pythonUrl = "https://cdn.jsdelivr.net/pyodide/v0.28.3/full/pyodide.mjs";
const ffmpegUrl = "https://cdn.jsdelivr.net/npm/@ffmpeg/core@0.12.10/dist/esm/ffmpeg-core.js";
const project = "/session/input.prproj";
const session = "/session/results";
const output = "/session/output.prproj";
let filesByName = new Map();
let ffmpeg, python, lastStatus, decodeFailures, missingMedia = 0;

function status(message) {
  lastStatus = message;
  self.postMessage({ type: "status", message });
}

function parts(path) {
  return path.replaceAll("\\", "/").toLowerCase().split("/").filter(Boolean);
}

function findMedia(path) {
  const segments = parts(path);
  const candidates = filesByName.get(segments.at(-1)) || [];
  let winner, best = 0;
  for (const candidate of candidates) {
    let score = 1;
    while (score < segments.length && score < candidate.parts.length &&
           segments.at(-1 - score) === candidate.parts.at(-1 - score)) score++;
    if (score > best) { best = score; winner = candidate.file; }
    else if (score === best) winner = undefined;
  }
  return winner;
}

function decode(path, args, format) {
  const file = findMedia(path);
  if (!file) return new Uint8Array();
  // WORKERFS reads slices from the local File rather than copying the whole clip into WASM.
  const input = "/media/" + file.name;
  const probe = "/probe." + format;
  ffmpeg.FS.mount(ffmpeg.FS.filesystems.WORKERFS, { files: [file] }, "/media");
  try {
    ffmpeg.setTimeout(180000);
    ffmpeg.exec("-v", "error", "-threads", "1", ...args.before, "-i", input, ...args.after, probe);
    if (ffmpeg.ret === 0) return ffmpeg.FS.readFile(probe);
    if (format === "f32le") decodeFailures.add(path);
    return new Uint8Array();
  } finally {
    if (ffmpeg.FS.analyzePath(probe).exists) ffmpeg.FS.unlink(probe);
    ffmpeg.FS.unmount("/media");
    ffmpeg.reset();
  }
}

const browserAudio = {
  hasMedia: path => Boolean(findMedia(path)),
  reportMissing: count => { missingMedia = count; },
  extract: (path, ...seek) => decode(path, {
    before: seek,
    after: ["-map", "0:a:0", "-af", "pan=mono|c0=c0,highpass=f=100", "-ar", "800", "-f", "f32le"]
  }, "f32le"),
  samplePicture: (path, offset) => decode(path, {
    before: ["-ss", String(offset)],
    after: ["-map", "0:v:0", "-frames:v", "2", "-an", "-c:v", "rawvideo", "-threads", "1", "-f", "hash", "-hash", "sha256"]
  }, "hash"),
  prepareRecording,
  matchRecording
};

async function loadPython() {
  const { loadPyodide } = await import(pythonUrl);
  const runtime = await loadPyodide({ stdout: status, stderr: () => {} });
  runtime.registerJsModule("browser_audio", browserAudio);
  runtime.FS.mkdirTree("/session/results");
  runtime.FS.mkdir("/engine");
  await Promise.all(["matching.py", "engine.py", "template.xml"].map(async name => {
    const response = await fetch(new URL(name, import.meta.url));
    if (!response.ok) throw new Error("Could not load the bAE engine.");
    runtime.FS.writeFile("/engine/" + name, new Uint8Array(await response.arrayBuffer()));
  }));
  runtime.runPython('import sys, runpy, gzip\nsys.path.insert(0, "/engine")');
  return runtime;
}

async function loadFFmpeg() {
  const { default: createCore } = await import(ffmpegUrl);
  const wasmURL = ffmpegUrl.replace(/\.js$/, ".wasm");
  const core = await createCore({
    mainScriptUrlOrBlob: ffmpegUrl + "#" + btoa(JSON.stringify({ wasmURL, workerURL: "" }))
  });
  if (!core.FS.filesystems.WORKERFS) throw new Error("The browser audio engine cannot read local media.");
  core.FS.mkdir("/media");
  return core;
}

function run(name, args) {
  const argv = python.toPy(["/engine/" + name, ...args]);
  python.globals.set("bae_args", argv);
  try {
    python.runPython("sys.argv = bae_args\nrunpy.run_path(sys.argv[0], run_name='__main__')\nNone");
  } finally {
    python.globals.delete("bae_args");
    argv.destroy();
  }
}

self.onmessage = async ({ data }) => {
  try {
    if (data.type === "analyze") {
      status("Loading the bAE engine…");
      python ||= await loadPython();
      decodeFailures = new Set();
      missingMedia = 0;
      filesByName = new Map();
      for (const file of data.media) {
        const segments = parts(file.webkitRelativePath || file.name);
        const name = segments.at(-1);
        if (!filesByName.has(name)) filesByName.set(name, []);
        filesByName.get(name).push({ file, parts: segments });
      }
      if (data.mode !== "timecode" && !ffmpeg) {
        status("Loading the browser audio engine…");
        ffmpeg = await loadFFmpeg();
      }
      python.FS.writeFile(project, new Uint8Array(await data.project.arrayBuffer()));
      python.runPython(`with gzip.open("/session/input.prproj", "rb") as stream:
    if len(stream.read(128 * 1024 * 1024 + 1)) > 128 * 1024 * 1024:
        raise ValueError("This project is too large for the browser version of bAE.")`);
      run("matching.py", [project, session, data.videoBin.trim(), data.audioBin.trim(),
        data.mode === "timecode" ? "" : "browser", data.mode, ...(data.multi ? ["multi"] : [])]);
      const warnings = [
        missingMedia && `${missingMedia} linked file(s) were missing or ambiguous in the selected folder.`,
        decodeFailures.size && `Could not decode audio from ${decodeFailures.size} linked file(s).`
      ].filter(Boolean).join(" ");
      self.postMessage({
        type: "review",
        review: python.FS.readFile(session + "/review.tsv", { encoding: "utf8" }),
        catalog: python.FS.readFile(session + "/audio.tsv", { encoding: "utf8" }),
        message: [lastStatus, warnings].filter(Boolean).join(" ")
      });
    } else if (data.type === "build") {
      python.FS.writeFile(session + "/review.tsv", data.review);
      if (python.FS.analyzePath(output).exists) python.FS.unlink(output);
      run("engine.py", [project, session, output, data.scenes ? "scenes" : "master",
        ...(data.angles ? ["angles"] : [])]);
      const bytes = python.FS.readFile(output);
      python.FS.unlink(output);
      self.postMessage({ type: "download", bytes, message: lastStatus.replace(" to output.prproj", "") }, [bytes.buffer]);
    }
  } catch (error) {
    const lines = String(error.message || error).trim().split("\n");
    self.postMessage({ type: "error", message: lines.at(-1) || "Processing failed." });
  }
};
