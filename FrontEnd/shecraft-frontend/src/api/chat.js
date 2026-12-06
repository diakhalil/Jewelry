const apiUrl = (process.env.REACT_APP_API_URL || "http://localhost:5000").replace(/\/$/, "");
const streamType = "application/x-ndjson";
const CHAT_SESSION_KEY = "shecraft.chat.session.v1";

function createId() {
  if (window.crypto?.randomUUID) return window.crypto.randomUUID();
  const bytes = new Uint8Array(16);
  if (window.crypto?.getRandomValues) window.crypto.getRandomValues(bytes);
  else for (let i = 0; i < bytes.length; i += 1) bytes[i] = Math.floor(Math.random() * 256);
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export function getChatSessionId() {
  try {
    let id = localStorage.getItem(CHAT_SESSION_KEY);
    if (!id) {
      id = createId();
      localStorage.setItem(CHAT_SESSION_KEY, id);
    }
    return id;
  } catch {
    return createId();
  }
}

function chatHeaders(extra = {}) {
  const headers = { "X-Chat-Session-ID": getChatSessionId(), ...extra };
  try {
    const token = localStorage.getItem("authToken");
    if (token) headers.Authorization = `Bearer ${token}`;
  } catch { /* Continue with guest-scoped history when storage is unavailable. */ }
  return headers;
}

async function chatHistoryRequest(path, options = {}) {
  const response = await fetch(`${apiUrl}/api/chat${path}`, {
    ...options,
    headers: chatHeaders({ "Content-Type": "application/json", ...(options.headers || {}) }),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.message || "Saved chat history is unavailable.");
  return data;
}

export function loadSavedConversations() {
  return chatHistoryRequest("/conversations");
}

export async function importSavedConversation(conversation, replace = false) {
  return chatHistoryRequest("/conversations/import", {
    method: "POST",
    body: JSON.stringify({ conversation, replace }),
  });
}

export function renameSavedConversation(id, title) {
  return chatHistoryRequest(`/conversations/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: JSON.stringify({ title }),
  });
}

export function saveSavedConversation(conversation) {
  return chatHistoryRequest(`/conversations/${encodeURIComponent(conversation.id)}`, {
    method: "POST",
    body: JSON.stringify({
      conversation,
      design: conversation.design || null,
      requirementsBrief: conversation.requirementsBrief || null,
    }),
  });
}

export function deleteSavedConversation(id) {
  return chatHistoryRequest(`/conversations/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export const jewelryPreviewUrl = (id) => `${apiUrl}/api/chat/models/${encodeURIComponent(id)}`;

function chatError(message, requestId) {
  return Object.assign(new Error(message), { name: "SheCraftChatError", requestId });
}

async function readReply(response, onProgress, onTrace) {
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
        if (event.type === "progress") onProgress(event.message);
        if (event.type === "trace") onTrace(event);
        if (event.type === "activity") onTrace(event.event);
        if (event.type === "error") throw chatError(event.message, event.requestId);
        if (event.type === "result") result = event;
      }
    }
    return result;
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

export async function askSheCraft(question, signal, onProgress = () => {}, conversationId = null, onTrace = () => {}) {
  let response;
  try {
    response = await fetch(`${apiUrl}/api/chat`, {
      method: "POST",
      headers: chatHeaders({ "Content-Type": "application/json", Accept: streamType }),
      body: JSON.stringify({ question, conversationId }),
      signal,
    });
  } catch (error) {
    if (signal.aborted) throw error;
    throw chatError("Could not reach the SheCraft backend. Check that Express is running.");
  }

  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw chatError(error.message || "The jewelry assistant is temporarily unavailable.", error.requestId);
  }
  const data = response.headers.get("content-type")?.includes(streamType) && response.body
    ? await readReply(response, onProgress, onTrace)
    : await response.json();
  if (typeof data?.answer !== "string" || !data.answer.trim()) {
    throw chatError("The reply was interrupted. Try your question again.", data?.requestId);
  }
  return {
    answer: data.answer.trim(),
    sources: Array.isArray(data.sources) ? data.sources : [],
    responseMode: data.responseMode,
    design: data.design,
    conversationId: data.conversationId,
    options: data.options,
    brief: data.brief,
    assembly: data.assembly,
    trace: data.trace,
    toolCalls: data.toolCalls,
    validation: data.validation,
  };
}
