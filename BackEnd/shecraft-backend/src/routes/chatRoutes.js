const { randomUUID } = require("node:crypto");
const router = require("express").Router();
const { generatePreview, previewModel } = require("../jewelryPreview");
const stoneModel = require("../models/stoneModel");
const materialModel = require("../models/materialModel");

const ragBaseUrl = (process.env.RAG_API_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
const threeDBaseUrl = (process.env.THREE_D_AGENT_URL || "http://127.0.0.1:8002").replace(/\/$/, "");
const streamType = "application/x-ndjson";
const designSessions = new Map();

function log(requestId, event, details = {}) {
  console.info(JSON.stringify({ time: new Date().toISOString(), requestId, event, ...details }));
}

function formatRagSources(sources) {
  if (!Array.isArray(sources)) return [];
  return sources.flatMap((source, index) => {
    if (typeof source?.file_name !== "string") return [];
    const kind = source.kind === "image" ? "image" : "text";
    return [{
      reference: source.label ?? `${kind === "image" ? "I" : "T"}${index + 1}`,
      title: source.file_name,
      page: source.page_number ?? null,
      excerpt: source.excerpt ?? source.text ?? "",
      kind,
      image_id: source.image_id ?? null,
      image_url: source.image_url ?? null,
      score: source.score ?? null,
    }];
  });
}

function formatDatabaseSources(sources) {
  if (!Array.isArray(sources)) return [];
  return sources.flatMap((source, index) => {
    if (source?.kind !== "database") return [];
    return [{
      reference: source.label ?? `DB${index + 1}`,
      title: source.file_name ?? "Jewelry database",
      page: null,
      excerpt: source.excerpt ?? "Live database query",
      kind: "database",
    }];
  });
}

async function readAssistantStream(response, requestId, onActivity) {
  if (!response.body) throw new Error("The 3D agent returned an empty stream.");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let result;
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop();
      for (const line of lines) {
        if (!line.trim()) continue;
        const event = JSON.parse(line);
        if (event.type === "activity") onActivity(event.event);
        if (event.type === "result") result = event.data;
        if (event.type === "error") {
          const error = new Error(event.message || "The 3D agent could not finish the request.");
          error.status = event.status_code;
          error.requestId = event.requestId || requestId;
          if (/No configured LLM/i.test(error.message)) error.code = "LLM_UNAVAILABLE";
          else if (/RAG service/i.test(error.message)) error.code = "RAG_SERVICE_UNAVAILABLE";
          else if (event.status_code >= 500) error.code = "ASSISTANT_UNAVAILABLE";
          throw error;
        }
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
  if (!result) throw new Error("The 3D agent stream ended before returning a result.");
  return result;
}

async function askAssistant(question, currentDesign, conversationHistory, threadId, requestId, signal, requirementsBrief, onActivity = () => {}) {
  const [inventory, materials] = await Promise.all([
    stoneModel.getAvailableStones(),
    materialModel.getAllMaterials(),
  ]);
  log(requestId, "3d.inventory_loaded", { inventoryCount: inventory.length, materialCount: materials.length });
  log(requestId, "assistant.requested", { path: "/v1/assistant/chat/stream" });
  const response = await fetch(`${threeDBaseUrl}/v1/assistant/chat/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Request-ID": requestId },
    signal: AbortSignal.any([signal, AbortSignal.timeout(120_000)]),
    body: JSON.stringify({
      question,
      current_design: currentDesign,
      conversation_history: conversationHistory,
      thread_id: threadId,
      requirements_brief: requirementsBrief ?? null,
      inventory,
      materials,
    }),
  });
  log(requestId, "assistant.responded", { status: response.status });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    const detail = typeof payload.detail === "string" ? payload.detail : "";
    const error = new Error(detail || `3D agent HTTP ${response.status}`);
    if (/No configured LLM/i.test(detail)) error.code = "LLM_UNAVAILABLE";
    else if (response.status >= 500) error.code = "ASSISTANT_UNAVAILABLE";
    else error.code = `3D_AGENT_HTTP_${response.status}`;
    if (/RAG service/i.test(detail)) error.code = "RAG_SERVICE_UNAVAILABLE";
    throw error;
  }
  return readAssistantStream(response, requestId, onActivity);
}

function rememberTurn(conversationId, previous, design, question, answer, requirementsBrief) {
  const history = [
    ...(Array.isArray(previous?.history) ? previous.history : []),
  ];
  history.push({ role: "user", content: question });
  history.push({ role: "assistant", content: answer });
  designSessions.set(conversationId, {
    design,
    requirementsBrief: requirementsBrief ?? previous?.requirementsBrief ?? null,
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

  let failureStep = "assistant";
  let design;
  try {
    log(requestId, "chat.started", { characters: question.length });
    progress("Understanding your request…");
    const conversationId = typeof req.body?.conversationId === "string" ? req.body.conversationId : randomUUID();
    const previous = designSessions.get(conversationId);
    progress("Choosing the right SheCraft specialist…");
    const interpretation = await askAssistant(
      question,
      previous?.design ?? null,
      Array.isArray(previous?.history) ? previous.history : [],
      conversationId,
      requestId,
      controller.signal,
      previous?.requirementsBrief,
      (event) => sendEvent({ type: "activity", event }),
    );
    if (["requirements", "knowledge", "database"].includes(interpretation.route) &&
        (typeof interpretation.answer !== "string" || !interpretation.answer.trim())) {
      throw new Error("The specialist returned an empty response.");
    }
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
    if (interpretation.route === "requirements") {
      const brief = interpretation.requirements_brief ?? interpretation.draft ?? previous?.requirementsBrief ?? null;
      const result = {
        answer: interpretation.answer,
        sources: [],
        responseMode: "text",
        conversationId,
        brief,
        options: Array.isArray(interpretation.options) ? interpretation.options : [],
      };
      rememberTurn(conversationId, previous, previous?.design ?? null, question, result.answer, brief);
      log(requestId, "chat.completed", { elapsedMs: Date.now() - started, sources: 0, route: "requirements" });
      if (!stream) return res.json({ ...result, requestId });
      sendEvent({ type: "result", ...result });
      return res.end();
    }
    if (interpretation.route === "knowledge") {
      failureStep = "rag";
      progress("Searching the jewelry guides…");
      const result = {
        answer: interpretation.answer,
        sources: formatRagSources(interpretation.sources),
        responseMode: interpretation.response_mode || "text",
      };
      rememberTurn(conversationId, previous, previous?.design ?? null, question, result.answer);
      result.conversationId = conversationId;
      log(requestId, "chat.completed", { elapsedMs: Date.now() - started, sources: result.sources.length });
      if (!stream) return res.json({ ...result, requestId });
      sendEvent({ type: "result", ...result });
      return res.end();
    }
    if (interpretation.route === "database") {
      failureStep = "database";
      progress("Checking the live jewelry database…");
      const result = {
        answer: interpretation.answer,
        sources: formatDatabaseSources(interpretation.sources),
        responseMode: "text",
        conversationId,
      };
      rememberTurn(conversationId, previous, previous?.design ?? null, question, result.answer);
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
    });
    let message = failureStep === "assistant"
      ? "The SheCraft assistant could not process the request. Check the Python service logs for details."
      : "Jewelry answers are unavailable. Check that the Python RAG service is running.";
    if (failureStep === "database") {
      message = "Live database answers are unavailable. Check that MySQL is running and the database settings in BackEnd/.env are correct.";
    }
    if (code === "UNSUPPORTED_DESIGN") message = error.message;
    if (code === "LLM_UNAVAILABLE") {
      message = "The AI agent is unavailable because no LLM is configured. Set GEMINI_API_KEY or start Ollama and set OLLAMA_MODEL in ai-service/.env, then restart the Python service.";
    }
    if (code === "ECONNREFUSED") {
      message = "A Python RAG or 3D chatbot service is unavailable. Check the service URLs and start both Python services.";
    }
    if (code === "ASSISTANT_UNAVAILABLE") {
      message = `The SheCraft assistant failed: ${error.message}`;
    }
    if (code === "RAG_SERVICE_UNAVAILABLE") {
      message = "The jewelry guide service is unavailable. Start the RAG API and check RAG_SERVICE_URL in ai-service/.env.";
    }
    if (design && code !== "UNSUPPORTED_DESIGN") {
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
