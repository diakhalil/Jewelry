const { randomUUID } = require("node:crypto");
const router = require("express").Router();
const { generatePreview, previewModel } = require("../jewelryPreview");
const stoneModel = require("../models/stoneModel");
const materialModel = require("../models/materialModel");

const ragBaseUrl = (process.env.RAG_API_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
const threeDBaseUrl = (process.env.THREE_D_AGENT_URL || "http://127.0.0.1:8002").replace(/\/$/, "");
const streamType = "application/x-ndjson";
const pythonRoutes = [
  { path: "/api/chat", body: (question) => ({ message: question }) },
  { path: "/v1/ask", body: (question) => ({ question, experience: "shecraft" }) },
];
const designSessions = new Map();

function log(requestId, event, details = {}) {
  console.info(JSON.stringify({ time: new Date().toISOString(), requestId, event, ...details }));
}

async function askRag(question, requestId, signal) {
  const options = {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Request-ID": requestId },
    signal: AbortSignal.any([signal, AbortSignal.timeout(45_000)]),
  };
  let response;
  for (const { path, body } of pythonRoutes) {
    log(requestId, "rag.requested", { path });
    response = await fetch(ragBaseUrl + path, { ...options, body: JSON.stringify(body(question)) });
    log(requestId, "rag.responded", { path, status: response.status });
    if (response.status !== 404 || path === pythonRoutes.at(-1).path) break;
    await response.body?.cancel();
  }

  if (!response.ok) {
    await response.body?.cancel();
    throw new Error(`RAG HTTP ${response.status}`);
  }

  const result = await response.json();
  if (typeof result.answer !== "string" || !result.answer.trim()) throw new Error("Empty RAG answer");
  const sources = result.text_sources ?? result.sources;
  return {
    answer: result.answer,
    sources: Array.isArray(sources) ? sources.flatMap((source, index) => {
      if (typeof source?.file_name !== "string") return [];
      return [{
        reference: source.label ?? `T${index + 1}`,
        title: source.file_name,
        page: source.page_number ?? null,
        excerpt: source.text ?? source.excerpt ?? "",
      }];
    }) : [],
  };
}

async function configure3d(question, currentDesign, conversationHistory, threadId, requestId, signal) {
  const [inventory, materials] = await Promise.all([
    stoneModel.getAvailableStones(),
    materialModel.getAllMaterials(),
  ]);
  log(requestId, "3d.inventory_loaded", { inventoryCount: inventory.length, materialCount: materials.length });
  log(requestId, "3d.requested", { path: "/v1/3d/configure" });
  const response = await fetch(`${threeDBaseUrl}/v1/3d/configure`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Request-ID": requestId },
    signal: AbortSignal.any([signal, AbortSignal.timeout(45_000)]),
    body: JSON.stringify({
      question,
      current_design: currentDesign,
      conversation_history: conversationHistory,
      thread_id: threadId,
      inventory,
      materials,
    }),
  });
  log(requestId, "3d.responded", { status: response.status });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    const detail = typeof payload.detail === "string" ? payload.detail : "";
    const error = new Error(detail || `3D agent HTTP ${response.status}`);
    if (/No configured LLM/i.test(detail)) error.code = "LLM_UNAVAILABLE";
    else if (response.status === 502) error.code = "3D_AGENT_UNAVAILABLE";
    else error.code = `3D_AGENT_HTTP_${response.status}`;
    throw error;
  }
  return response.json();
}

function rememberTurn(conversationId, previous, design, question, answer) {
  const history = [
    ...(Array.isArray(previous?.history) ? previous.history : []),
  ];
  history.push({ role: "user", content: question });
  history.push({ role: "assistant", content: answer });
  designSessions.set(conversationId, {
    design,
    history: history.slice(-20),
    expires: Date.now() + 60 * 60 * 1000,
  });
}

router.get("/health", async (_req, res) => {
  const [rag, agent] = await Promise.all([ragBaseUrl, threeDBaseUrl].map(async (url) => {
    try {
      const response = await fetch(`${url}/health`, { signal: AbortSignal.timeout(3000) });
      await response.body?.cancel();
      return response.ok ? "up" : "unavailable";
    } catch {
      return "unavailable";
    }
  }));
  return res.status(rag === "up" && agent === "up" ? 200 : 503).json({ chat: "up", rag, agent });
});

router.get("/models/:id", (req, res) => {
  const { id } = req.params;
  if (!/^[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}$/.test(id)) {
    return res.status(404).json({ message: "3D preview not found." });
  }
  const model = previewModel(id);
  log(id, model ? "preview.served" : "preview.unavailable");
  if (!model) return res.status(404).json({ message: "This 3D preview has expired. Generate it again in chat." });
  return res.type("model/gltf-binary").set("Cache-Control", "private, no-store").send(model);
});

router.post("/", async (req, res) => {
  const requestId = randomUUID();
  const started = Date.now();
  const question = typeof req.body?.question === "string" ? req.body.question.trim() : "";
  res.set("X-Request-ID", requestId);
  if (!question || question.length > 1000) {
    log(requestId, "chat.rejected", { code: "INVALID_QUESTION" });
    return res.status(400).json({ message: "Enter a question between 1 and 1000 characters.", requestId });
  }

  const stream = req.get("Accept")?.includes(streamType);
  const controller = new AbortController();
  const abortOnClose = () => {
    if (!res.writableEnded) controller.abort();
  };
  res.once("close", abortOnClose);
  if (stream) {
    res.type(streamType).set("Cache-Control", "no-store");
    res.flushHeaders();
  }
  const sendEvent = (event) => {
    if (stream && !controller.signal.aborted) res.write(JSON.stringify({ ...event, requestId }) + "\n");
  };
  const progress = (message) => {
    log(requestId, "chat.progress", { message });
    sendEvent({ type: "progress", message });
  };

  let failureStep = "3d.configure";
  let design;
  try {
    log(requestId, "chat.started", { characters: question.length });
    progress("Understanding your request…");
    const conversationId = typeof req.body?.conversationId === "string" ? req.body.conversationId : randomUUID();
    const previous = designSessions.get(conversationId);
    progress("Checking your request with the 3D agent…");
    const interpretation = await configure3d(
      question,
      previous?.design ?? null,
      Array.isArray(previous?.history) ? previous.history : [],
      conversationId,
      requestId,
      controller.signal,
    );
    for (const event of interpretation.trace ?? []) {
      log(requestId, event.stage, event);
      if (stream) {
        const { stage, tool, status, route, next } = event;
        sendEvent({ type: "trace", stage, tool, status, route, next });
      }
      if (event.stage === "3d.component_lookup") progress("Comparing compatible components…");
      if (event.stage === "3d.assembly_planner") progress("Planning 3D assembly…");
      if (event.stage === "3d.material_mapper") progress("Mapping materials and gemstone appearance…");
    }
    if (interpretation.route === "knowledge") {
      failureStep = "rag";
      progress("Retrieving jewelry knowledge…");
      const result = interpretation.answer
        ? { answer: interpretation.answer, sources: [] }
        : await askRag(question, requestId, controller.signal);
      rememberTurn(conversationId, previous, previous?.design ?? null, question, result.answer);
      result.conversationId = conversationId;
      log(requestId, "chat.completed", { elapsedMs: Date.now() - started, sources: result.sources.length });
      if (!stream) return res.json({ ...result, requestId });
      sendEvent({ type: "result", ...result });
      return res.end();
    }
    if (interpretation.route === "clarification" || !interpretation.design) {
      const result = {
        answer: interpretation.clarification || interpretation.answer || "Please provide the missing jewelry details.",
        sources: [],
        conversationId,
        options: Array.isArray(interpretation.options) ? interpretation.options : [],
      };
      rememberTurn(
        conversationId,
        previous,
        interpretation.draft ?? previous?.design ?? null,
        question,
        interpretation.clarification || interpretation.answer || "Please provide the missing jewelry details.",
      );
      log(requestId, "3d.clarification", { missingFields: interpretation.missing_fields });
      if (!stream) return res.json({ ...result, requestId });
      sendEvent({ type: "result", ...result });
      return res.end();
    }
    design = interpretation.design;
    failureStep = "blender";
    log(requestId, "design.selected", design);
    log(requestId, "3d.configuration_validated", { transforms: interpretation.assembly?.transforms?.length });
    progress("Generating validated geometry…");
    const result = await generatePreview(requestId, design, {
      assembly: interpretation.assembly,
      signal: controller.signal,
      log: (event, details) => log(requestId, event, details),
      progress,
    });
    result.conversationId = conversationId;
    result.assembly = interpretation.assembly;
    result.trace = interpretation.trace;
    result.toolCalls = interpretation.tool_calls;
    rememberTurn(conversationId, previous, design, question, result.answer);
    if (controller.signal.aborted) return;
    log(requestId, "chat.completed", { elapsedMs: Date.now() - started, sources: result.sources.length });
    if (!stream) return res.json({ ...result, requestId });
    sendEvent({ type: "result", ...result });
    return res.end();
  } catch (error) {
    if (controller.signal.aborted) {
      log(requestId, "chat.cancelled", { elapsedMs: Date.now() - started });
      return;
    }
    const code = error.code ?? error.cause?.code ?? error.name;
    log(requestId, "chat.failed", {
      step: code === "UNSUPPORTED_DESIGN" ? "design.validation" : failureStep,
      code, elapsedMs: Date.now() - started,
      reason: error.message.split("\n")[0].slice(0, 250),
    });
    let message = failureStep === "3d.configure"
      ? "The 3D agent could not process the request. Check its Python terminal for details."
      : "Jewelry answers are unavailable. Check that the Python RAG service is running.";
    if (code === "UNSUPPORTED_DESIGN") message = error.message;
    if (code === "LLM_UNAVAILABLE") {
      message = "The AI agent is unavailable because no LLM is configured. Set GEMINI_API_KEY or start Ollama and set OLLAMA_MODEL in ai-service/.env, then restart the Python service.";
    }
    if (code === "ECONNREFUSED") {
      message = "A Python RAG or 3D chatbot service is unavailable. Check the service URLs and start both Python services.";
    }
    if (code === "3D_AGENT_UNAVAILABLE") {
      message = `The 3D agent failed: ${error.message}`;
    }
    if (design) {
      message = "The 3D preview could not be generated. Try again and check the Blender logs if it persists.";
      if (code === "ENOENT") message = "Blender could not be found. Set BLENDER_PATH in the backend and restart it.";
      if (code === "DESIGN_BUSY") message = "Blender is busy with other previews. Try again in a moment.";
    }
    if (!stream) return res.status(code === "UNSUPPORTED_DESIGN" ? 422 : 503).json({ message, requestId });
    sendEvent({ type: "error", message });
    return res.end();
  } finally {
    res.off("close", abortOnClose);
  }
});

module.exports = router;
