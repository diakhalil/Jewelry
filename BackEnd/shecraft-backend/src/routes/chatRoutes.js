const { createHash, randomUUID } = require("node:crypto");
const router = require("express").Router();
const { generatePreview, previewModel } = require("../jewelryPreview");
const { assistantPreviewResponse, validationMatchesDesign } = require("../assistantPreviewResponse");
const { formatRagSources, formatDatabaseSources } = require("../citationSources");
const stoneModel = require("../models/stoneModel");
const materialModel = require("../models/materialModel");
const pool = require("../config/db");
const { optionalProtect } = require("../middleware");

const ragBaseUrl = (process.env.RAG_API_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
const threeDBaseUrl = (process.env.THREE_D_AGENT_URL || "http://127.0.0.1:8002").replace(/\/$/, "");
const configuredAgentTimeout = Number.parseInt(process.env.SHECRAFT_AGENT_TIMEOUT_MS || "300000", 10);
const agentTimeoutMs = Number.isFinite(configuredAgentTimeout) && configuredAgentTimeout > 0
  ? configuredAgentTimeout
  : 300000;
const streamType = "application/x-ndjson";
const designSessions = new Map();
const CONVERSATION_ID_PATTERN = /^[A-Za-z0-9_-]{8,128}$/;
const GUEST_SESSION_ID_PATTERN = /^[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}$/i;

function log(requestId, event, details = {}) {
  const { requestId: _requestId, request_id: _request_id, ...safeDetails } = details;
  console.info(JSON.stringify({ time: new Date().toISOString(), event, ...safeDetails }));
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
    signal: AbortSignal.any([signal, AbortSignal.timeout(agentTimeoutMs)]),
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

function parseJsonValue(value, fallback) {
  if (value == null) return fallback;
  if (typeof value !== "string") return value;
  try { return JSON.parse(value); } catch { return fallback; }
}

function conversationOwner(req, fallbackSessionId = null) {
  if (req.user) {
    return { type: req.user.role, id: String(req.user.id) };
  }
  const sessionId = req.get("X-Chat-Session-ID") || fallbackSessionId;
  if (!sessionId || !GUEST_SESSION_ID_PATTERN.test(sessionId)) return null;
  return {
    type: "guest",
    id: createHash("sha256").update(sessionId).digest("hex"),
  };
}

function isValidConversationId(value) {
  return typeof value === "string" && CONVERSATION_ID_PATTERN.test(value);
}

function conversationSessionKey(owner, conversationId) {
  return `${owner.type}:${owner.id}:${conversationId}`;
}

async function loadConversation(owner, conversationId) {
  const [rows] = await pool.execute(
    `SELECT title, renamed, messages, agent_history, current_design, requirements_brief,
            created_at, updated_at
       FROM assistant_conversation
      WHERE owner_type = ? AND owner_id = ? AND conversation_id = ?
      LIMIT 1`,
    [owner.type, owner.id, conversationId],
  );
  if (!rows.length) return null;
  const row = rows[0];
  return {
    title: row.title,
    renamed: Boolean(row.renamed),
    messages: parseJsonValue(row.messages, []),
    history: parseJsonValue(row.agent_history, []),
    design: parseJsonValue(row.current_design, null),
    requirementsBrief: parseJsonValue(row.requirements_brief, null),
    createdAt: row.created_at,
    updatedAt: row.updated_at,
    expires: Date.now() + 60 * 60 * 1000,
  };
}

function serializeAssistantMessage(result, answer) {
  return {
    role: "assistant",
    text: String(answer || "").slice(0, 12000),
    sources: Array.isArray(result.sources) ? result.sources.slice(0, 30) : [],
    responseMode: result.responseMode || "text",
    design: result.design || undefined,
    options: Array.isArray(result.options) ? result.options.slice(0, 20) : [],
    brief: result.brief || undefined,
    validation: result.validation || undefined,
    time: new Date().toISOString(),
  };
}

async function rememberTurn(requestId, owner, conversationId, previous, design, question, result, requirementsBrief) {
  const answer = typeof result === "string" ? result : result.answer;
  const history = [
    ...(Array.isArray(previous?.history) ? previous.history : []),
  ];
  history.push({ role: "user", content: question });
  history.push({ role: "assistant", content: answer });
  const now = new Date().toISOString();
  const messages = [
    ...(Array.isArray(previous?.messages) ? previous.messages : []),
    { role: "user", text: question.slice(0, 2000), time: now },
    serializeAssistantMessage(typeof result === "string" ? { answer } : result, answer),
  ].slice(-200);
  const title = previous?.title && previous.title !== "New conversation"
    ? previous.title
    : question.slice(0, 48);
  const session = {
    title,
    renamed: Boolean(previous?.renamed),
    messages,
    design,
    requirementsBrief: requirementsBrief ?? previous?.requirementsBrief ?? null,
    history: history.slice(-20),
    expires: Date.now() + 60 * 60 * 1000,
    createdAt: previous?.createdAt || now,
    updatedAt: now,
  };
  designSessions.set(conversationSessionKey(owner, conversationId), session);
  try {
    await pool.execute(
      `INSERT INTO assistant_conversation
         (owner_type, owner_id, conversation_id, title, renamed, messages, agent_history,
          current_design, requirements_brief)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
       ON DUPLICATE KEY UPDATE
         title = IF(renamed, title, VALUES(title)),
         renamed = renamed,
         agent_history = VALUES(agent_history),
         current_design = VALUES(current_design),
         requirements_brief = VALUES(requirements_brief),
         updated_at = CURRENT_TIMESTAMP`,
      [
        owner.type, owner.id, conversationId, title, session.renamed,
        JSON.stringify(messages), JSON.stringify(session.history),
        design == null ? null : JSON.stringify(design),
        session.requirementsBrief == null ? null : JSON.stringify(session.requirementsBrief),
      ],
    );
    log(requestId, "chat_history.saved", { messageCount: messages.length });
  } catch (error) {
    log(requestId, "chat_history.persist_failed", { errorType: error.code || error.name });
  }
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

router.get("/conversations", optionalProtect, async (req, res) => {
  const owner = conversationOwner(req);
  if (!owner) return res.status(400).json({ message: "A valid chat session ID is required." });
  try {
    const [rows] = await pool.execute(
      `SELECT conversation_id, title, renamed, messages, created_at, updated_at
         FROM assistant_conversation
        WHERE owner_type = ? AND owner_id = ?
        ORDER BY updated_at DESC
        LIMIT 100`,
      [owner.type, owner.id],
    );
    const conversations = rows.map((row) => ({
      id: row.conversation_id,
      sessionId: row.conversation_id,
      title: row.title,
      renamed: Boolean(row.renamed),
      messages: parseJsonValue(row.messages, []),
      draft: "",
      failure: null,
      createdAt: new Date(row.created_at).getTime(),
      updatedAt: new Date(row.updated_at).getTime(),
    }));
    return res.json({ conversations });
  } catch (error) {
    log(randomUUID(), "chat_history.list_failed", { errorType: error.code || error.name });
    return res.status(503).json({ message: "Saved chat history is temporarily unavailable." });
  }
});

router.post("/conversations/import", optionalProtect, async (req, res) => {
  const owner = conversationOwner(req);
  const source = req.body?.conversation;
  if (!owner) return res.status(400).json({ message: "A valid chat session ID is required." });
  if (!source || !isValidConversationId(source.id) || !Array.isArray(source.messages)) {
    return res.status(400).json({ message: "A valid conversation is required." });
  }
  const messages = source.messages
    .filter((item) => item && ["user", "assistant"].includes(item.role) && typeof item.text === "string")
    .slice(-200)
    .map((item) => ({
      role: item.role,
      text: item.text.slice(0, item.role === "user" ? 2000 : 12000),
      time: Number.isFinite(Date.parse(item.time)) ? new Date(item.time).toISOString() : new Date().toISOString(),
      ...(item.role === "assistant" ? {
        sources: Array.isArray(item.sources) ? item.sources.slice(0, 30) : [],
        responseMode: typeof item.responseMode === "string" ? item.responseMode : "text",
        options: Array.isArray(item.options) ? item.options.slice(0, 20) : [],
        ...(item.design && typeof item.design === "object" ? { design: item.design } : {}),
        ...(item.brief && typeof item.brief === "object" ? { brief: item.brief } : {}),
        ...(item.validation && typeof item.validation === "object" ? { validation: item.validation } : {}),
      } : {}),
    }));
  const title = typeof source.title === "string" && source.title.trim()
    ? source.title.trim().slice(0, 160)
    : "New conversation";
  const agentHistory = messages.map((message) => ({
    role: message.role,
    content: message.text,
  })).slice(-20);
  const replace = req.body?.replace === true;
  try {
    const [existingRows] = await pool.execute(
      `SELECT title, renamed FROM assistant_conversation
        WHERE owner_type = ? AND owner_id = ? AND conversation_id = ? LIMIT 1`,
      [owner.type, owner.id, source.id],
    );
    const existing = existingRows[0];
    const savedTitle = existing?.renamed ? existing.title : title;
    const savedRenamed = existing ? Boolean(existing.renamed) : Boolean(source.renamed);
    await pool.execute(
      `INSERT INTO assistant_conversation
         (owner_type, owner_id, conversation_id, title, renamed, messages, agent_history,
          current_design, requirements_brief)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
       ON DUPLICATE KEY UPDATE
         title = IF(VALUES(renamed), title, VALUES(title)),
         renamed = renamed, messages = IF(?, VALUES(messages), messages),
         updated_at = IF(?, CURRENT_TIMESTAMP, updated_at)`,
      [owner.type, owner.id, source.id, savedTitle, savedRenamed, JSON.stringify(messages),
        JSON.stringify(agentHistory), null, null, replace, replace],
    );
    const imported = await loadConversation(owner, source.id);
    return res.status(201).json({ conversation: {
      id: source.id, sessionId: source.id, title: imported.title,
      renamed: imported.renamed, messages: imported.messages,
      createdAt: new Date(imported.createdAt).getTime(),
      updatedAt: new Date(imported.updatedAt).getTime(),
    } });
  } catch (error) {
    log(randomUUID(), "chat_history.import_failed", { errorType: error.code || error.name });
    return res.status(503).json({ message: "Saved chat history is temporarily unavailable." });
  }
});

router.post("/conversations/:id", optionalProtect, async (req, res) => {
  const owner = conversationOwner(req);
  const { id } = req.params;
  const source = req.body?.conversation;
  if (!owner) return res.status(400).json({ message: "A valid chat session ID is required." });
  if (!isValidConversationId(id) || !source || source.id !== id || !Array.isArray(source.messages)) {
    return res.status(400).json({ message: "A valid conversation is required." });
  }
  const messages = source.messages
    .filter((item) => item && ["user", "assistant"].includes(item.role) && typeof item.text === "string")
    .slice(-200)
    .map((item) => ({
      role: item.role,
      text: item.text.slice(0, item.role === "user" ? 2000 : 12000),
      time: Number.isFinite(Date.parse(item.time)) ? new Date(item.time).toISOString() : new Date().toISOString(),
      ...(item.role === "assistant" ? {
        sources: Array.isArray(item.sources) ? item.sources.slice(0, 30) : [],
        responseMode: typeof item.responseMode === "string" ? item.responseMode : "text",
        options: Array.isArray(item.options) ? item.options.slice(0, 20) : [],
        ...(item.design && typeof item.design === "object" ? { design: item.design } : {}),
        ...(item.brief && typeof item.brief === "object" ? { brief: item.brief } : {}),
        ...(item.validation && typeof item.validation === "object" ? { validation: item.validation } : {}),
      } : {}),
    }));
  const title = typeof source.title === "string" && source.title.trim()
    ? source.title.trim().slice(0, 160)
    : "New conversation";
  try {
    const [existingRows] = await pool.execute(
      `SELECT title, renamed FROM assistant_conversation
        WHERE owner_type = ? AND owner_id = ? AND conversation_id = ? LIMIT 1`,
      [owner.type, owner.id, id],
    );
    const existing = existingRows[0];
    const savedTitle = existing?.renamed ? existing.title : title;
    const renamed = existing ? Boolean(existing.renamed) : Boolean(source.renamed);
    await pool.execute(
      `INSERT INTO assistant_conversation
         (owner_type, owner_id, conversation_id, title, renamed, messages, agent_history,
          current_design, requirements_brief)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
       ON DUPLICATE KEY UPDATE title = VALUES(title), renamed = VALUES(renamed),
         messages = VALUES(messages), agent_history = VALUES(agent_history),
         current_design = COALESCE(VALUES(current_design), current_design),
         requirements_brief = COALESCE(VALUES(requirements_brief), requirements_brief),
         updated_at = CURRENT_TIMESTAMP`,
      [owner.type, owner.id, id, savedTitle, renamed, JSON.stringify(messages),
        JSON.stringify(messages.map((message) => ({ role: message.role, content: message.text })).slice(-20)),
        req.body?.design == null ? null : JSON.stringify(req.body.design),
        req.body?.requirementsBrief == null ? null : JSON.stringify(req.body.requirementsBrief)],
    );
    return res.json({ id, title: savedTitle, renamed, messageCount: messages.length });
  } catch (error) {
    log(randomUUID(), "chat_history.save_failed", { errorType: error.code || error.name });
    return res.status(503).json({ message: "Saved chat history is temporarily unavailable." });
  }
});

router.patch("/conversations/:id", optionalProtect, async (req, res) => {
  const owner = conversationOwner(req);
  const { id } = req.params;
  const title = typeof req.body?.title === "string" ? req.body.title.trim().slice(0, 160) : "";
  if (!owner) return res.status(400).json({ message: "A valid chat session ID is required." });
  if (!isValidConversationId(id) || !title) {
    return res.status(400).json({ message: "A valid conversation ID and title are required." });
  }
  try {
    const [result] = await pool.execute(
      `INSERT INTO assistant_conversation
         (owner_type, owner_id, conversation_id, title, renamed, messages, agent_history)
       VALUES (?, ?, ?, ?, TRUE, JSON_ARRAY(), JSON_ARRAY())
       ON DUPLICATE KEY UPDATE
         title = VALUES(title), renamed = TRUE, updated_at = CURRENT_TIMESTAMP`,
      [owner.type, owner.id, id, title],
    );
    const session = designSessions.get(conversationSessionKey(owner, id));
    if (session) {
      session.title = title;
      session.renamed = true;
      session.updatedAt = new Date().toISOString();
    }
    return res.json({ id, title, renamed: true });
  } catch (error) {
    log(randomUUID(), "chat_history.rename_failed", { errorType: error.code || error.name });
    return res.status(503).json({ message: "Saved chat history is temporarily unavailable." });
  }
});

router.delete("/conversations/:id", optionalProtect, async (req, res) => {
  const owner = conversationOwner(req);
  const { id } = req.params;
  if (!owner) return res.status(400).json({ message: "A valid chat session ID is required." });
  if (!isValidConversationId(id)) return res.status(400).json({ message: "Invalid conversation ID." });
  try {
    await pool.execute(
      `DELETE FROM assistant_conversation
        WHERE owner_type = ? AND owner_id = ? AND conversation_id = ?`,
      [owner.type, owner.id, id],
    );
    designSessions.delete(conversationSessionKey(owner, id));
    return res.status(204).end();
  } catch (error) {
    log(randomUUID(), "chat_history.delete_failed", { errorType: error.code || error.name });
    return res.status(503).json({ message: "Saved chat history is temporarily unavailable." });
  }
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

router.post("/", optionalProtect, async (req, res) => {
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
    const requestedConversationId = typeof req.body?.conversationId === "string"
      ? req.body.conversationId.trim()
      : "";
    if (requestedConversationId && !isValidConversationId(requestedConversationId)) {
      return res.status(400).json({ message: "Invalid conversation ID.", requestId });
    }
    const conversationId = requestedConversationId || randomUUID();
    const owner = conversationOwner(req);
    if (!owner) return res.status(400).json({ message: "A valid chat session ID is required.", requestId });
    const sessionKey = conversationSessionKey(owner, conversationId);
    let previous = designSessions.get(sessionKey);
    if (previous?.expires < Date.now()) {
      designSessions.delete(sessionKey);
      previous = null;
    }
    if (!previous) {
      try {
        previous = await loadConversation(owner, conversationId);
        if (previous) {
          designSessions.set(sessionKey, previous);
          log(requestId, "chat_history.loaded", {
            messageCount: previous.messages.length,
            agentHistoryCount: previous.history.length,
          });
        }
      } catch (error) {
        log(requestId, "chat_history.load_failed", { errorType: error.code || error.name });
      }
    }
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
        validation: interpretation.validation ?? null,
      };
      await rememberTurn(requestId, owner, conversationId, previous, previous?.design ?? null, question, result, brief);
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
      await rememberTurn(requestId, owner, conversationId, previous, previous?.design ?? null, question, result);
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
      await rememberTurn(requestId, owner, conversationId, previous, previous?.design ?? null, question, result);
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
        validation: interpretation.validation ?? null,
      };
      const validationResponse = assistantPreviewResponse({ answer: result.answer, sources: [] }, interpretation);
      Object.assign(result, validationResponse);
      await rememberTurn(
        requestId,
        owner,
        conversationId,
        previous,
        interpretation.draft ?? previous?.design ?? null,
        question,
        result,
      );
      log(requestId, "3d.clarification", { missingFields: interpretation.missing_fields });
      if (!stream) return res.json({ ...result, requestId });
      sendEvent({ type: "result", ...result });
      return res.end();
    }
    design = interpretation.design;
    if (interpretation.validation_required && !validationMatchesDesign(interpretation)) {
      const error = new Error("Current design validation is incomplete; no preview was generated.");
      error.code = "UNSUPPORTED_DESIGN";
      throw error;
    }
    failureStep = "blender";
    log(requestId, "design.selected", design);
    log(requestId, "3d.configuration_validated", { transforms: interpretation.assembly?.transforms?.length });
    progress("Generating validated geometry…");
    const preview = await generatePreview(requestId, design, {
      assembly: interpretation.assembly,
      signal: controller.signal,
      log: (event, details) => log(requestId, event, details),
      progress,
    });
    const result = assistantPreviewResponse(preview, interpretation);
    result.conversationId = conversationId;
    result.assembly = interpretation.assembly;
    result.trace = interpretation.trace;
    result.toolCalls = interpretation.tool_calls;
    await rememberTurn(requestId, owner, conversationId, previous,
      { ...design, _requires_full_validation: interpretation.validation_required === true }, question, result);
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
