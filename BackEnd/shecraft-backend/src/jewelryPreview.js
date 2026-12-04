const { execFile } = require("node:child_process");
const { mkdtemp, readFile, readdir, rm, rmdir } = require("node:fs/promises");
const { tmpdir } = require("node:os");
const { join, resolve } = require("node:path");
const { createInterface } = require("node:readline");

const script = resolve(__dirname, "../../../tools/generate-sapphire-ring.py");
const cache = new Map();
const previewLifetime = 60 * 60 * 1000;
const maxPreviews = 32;
const maxConcurrentExports = 2;
let activeExports = 0;

function detectDesign(question) {
  // Structured design interpretation is owned by the 3D LangGraph agent.
  // This compatibility export is intentionally not a keyword parser.
  return null;
}

async function blenderExecutable() {
  if (process.env.BLENDER_PATH) return process.env.BLENDER_PATH;
  if (process.platform !== "win32" || !process.env.ProgramFiles) return "blender";

  const directory = join(process.env.ProgramFiles, "Blender Foundation");
  const versions = await readdir(directory, { withFileTypes: true }).catch(() => []);
  const installations = versions.filter((entry) => entry.isDirectory() && /^Blender \d/.test(entry.name));
  installations.sort((a, b) => b.name.localeCompare(a.name, undefined, { numeric: true }));
  return installations.length ? join(directory, installations[0].name, "blender.exe") : "blender";
}

function exportModel(blender, args, signal, log) {
  return new Promise((resolve, reject) => {
    const child = execFile(blender, args, {
      signal,
      timeout: 40_000,
      maxBuffer: 256 * 1024,
      windowsHide: true,
    }, (error) => error ? reject(error) : resolve());
    for (const stream of [child.stdout, child.stderr]) {
      createInterface({ input: stream }).on("line", (line) => {
        if (line.trim()) log("blender.output", { message: line });
      });
    }
  });
}

function previewModel(id) {
  const entry = cache.get(id);
  if (!entry || entry.expires <= Date.now()) {
    cache.delete(id);
    return null;
  }
  return entry.model;
}

async function generatePreview(id, design, { assembly, signal, log, progress }) {
  const { kind, metal, gem } = design;
  const ringSize = assembly?.ring_size ?? design.ring_size ?? design.size;
  if (kind === "ring" && (!metal || !design.style || !gem)) {
    const error = new Error("Choose a ring metal and style before generating a preview.");
    error.code = "UNSUPPORTED_DESIGN";
    throw error;
  }
  if (kind === "ring" && (!Number.isFinite(ringSize) || ringSize < 3 || ringSize > 13 || (ringSize * 2) % 1 !== 0)) {
    const error = new Error("A US ring size from 3 to 13 in half-size increments is required.");
    error.code = "UNSUPPORTED_DESIGN";
    throw error;
  }
  if (activeExports >= maxConcurrentExports) {
    const error = new Error("All Blender workers are busy");
    error.code = "DESIGN_BUSY";
    throw error;
  }
  activeExports++;
  let folder;
  try {
    folder = await mkdtemp(join(tmpdir(), "shecraft-design-"));
    const filename = join(folder, "preview.glb");
    const blender = await blenderExecutable();
    signal.throwIfAborted();
    log("blender.started", design);
    progress(`Generating your ${kind}…`);
    const appearance = assembly?.metal_material
      ? ["--appearance", JSON.stringify({
        metal_material: assembly.metal_material,
        gemstone_material: assembly.gemstone_material,
      })]
      : [];
    await exportModel(blender, [
      "--background", "--factory-startup", "--python-exit-code", "1", "--python", script,
      "--", "--kind", kind, "--metal", metal, "--gem", gem, "--output", filename,
      "--style", design.style ?? "solitaire", "--color", design.diamond_color ?? design.color ?? "white",
      "--count", String(design.stone_count ?? design.count ?? 20),
      ...(kind === "ring" ? ["--size", String(ringSize)] : []),
      "--diameter", String(assembly?.bracelet_diameter_mm ?? design.bracelet_diameter_mm ?? design.diameter ?? 60),
      ...appearance,
    ], signal, log);

    progress("Preparing your 3D preview…");
    const model = await readFile(filename);
    if (model.length < 20 || model.toString("ascii", 0, 4) !== "glTF" ||
        model.readUInt32LE(4) !== 2 || model.readUInt32LE(8) !== model.length) {
      throw new Error("Blender returned an invalid GLB");
    }
    signal.throwIfAborted();
    if (cache.size >= maxPreviews) cache.delete(cache.keys().next().value);
    cache.set(id, { model, expires: Date.now() + previewLifetime });
    log("blender.exported", { bytes: model.length, kind });

    const title = `${metal.replace("-", " ")} ${design.style === "tennis" ? "tennis " : ""}${gem === "none" ? "" : gem + " "}${kind}`;
    return {
      answer: `Your ${title} is ready to preview in 3D.`,
      sources: [],
      design: {
        ...design,
        count: design.stone_count ?? design.count,
        color: design.diamond_color ?? design.color,
        size: kind === "ring" ? ringSize : undefined,
        diameter: design.bracelet_diameter_mm ?? design.diameter,
        id,
        title: title.charAt(0).toUpperCase() + title.slice(1),
      },
    };
  } finally {
    try {
      if (folder) {
        await rm(join(folder, "preview.glb"), { force: true });
        await rmdir(folder);
      }
    } catch (error) {
      log("blender.cleanup_failed", { code: error.code });
    } finally {
      activeExports--;
    }
  }
}

module.exports = { detectDesign, generatePreview, previewModel };
