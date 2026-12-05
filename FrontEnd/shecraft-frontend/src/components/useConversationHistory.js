import { useEffect, useRef, useState } from "react";

export const HISTORY_KEY = "shecraft.conversations.v1";
let fallbackSequence = 0;

export function createConversation() {
  const id = window.crypto?.randomUUID ? window.crypto.randomUUID() : window.crypto?.getRandomValues
    ? Array.from(window.crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("")
    : `chat-${Date.now().toString(36)}-${++fallbackSequence}-${Math.random().toString(36).slice(2)}`;
  return { id, sessionId: id, title: "New conversation", renamed: false, messages: [], draft: "", failure: null,
    updatedAt: Date.now() };
}

function loadHistory() {
  try {
    const saved = localStorage.getItem(HISTORY_KEY);
    if (saved) {
      const value = JSON.parse(saved);
      if (value.version !== 1 || !Array.isArray(value.conversations)) throw new Error("Invalid history");
      const ids = new Set();
      const sessions = new Set();
      const conversations = value.conversations.filter((item) => {
        if (!item || typeof item.id !== "string" || typeof item.sessionId !== "string" ||
            ids.has(item.id) || sessions.has(item.sessionId) || !Array.isArray(item.messages)) return false;
        ids.add(item.id); sessions.add(item.sessionId); return true;
      }).map((item) => ({ ...item, title: typeof item.title === "string" ? item.title : "Conversation",
        draft: typeof item.draft === "string" ? item.draft : "", failure: item.failure ?? null,
        messages: item.messages.filter((message) => ["user", "assistant"].includes(message.role) && typeof message.text === "string")
          .map((message) => ({ ...message, time: Number.isFinite(Date.parse(message.time)) ? new Date(message.time) : new Date(0),
            options: Array.isArray(message.options) ? message.options.filter((option) => typeof option === "string") : [],
            sources: Array.isArray(message.sources) ? message.sources.filter((source) => source && typeof source === "object") : [],
          })),
      }));
      if (conversations.length) return { history: { conversations,
        activeId: conversations.some((item) => item.id === value.activeId) ? value.activeId : conversations[0].id } };
    }
  } catch {
    const first = createConversation();
    return { history: { conversations: [first], activeId: first.id }, blocked: true,
      error: "Saved history could not be opened. Your existing saved data has been kept." };
  }
  const first = createConversation();
  return { history: { conversations: [first], activeId: first.id } };
}

export default function useConversationHistory() {
  const initial = useRef(null);
  if (!initial.current) initial.current = loadHistory();
  const [history, setHistory] = useState(initial.current.history);
  const [storageError, setStorageError] = useState(initial.current.error || "");
  const historyRef = useRef(history);
  const activeIdRef = useRef(history.activeId);
  const active = history.conversations.find((item) => item.id === history.activeId);

  useEffect(() => {
    if (initial.current.blocked || historyRef.current !== history) return;
    try {
      localStorage.setItem(HISTORY_KEY, JSON.stringify({ version: 1, ...history }));
      setStorageError("");
    } catch { setStorageError("History could not be saved on this browser. Your chats remain available in this tab."); }
  }, [history]);

  function commit(change, persistNow = false) {
    const next = change(historyRef.current);
    historyRef.current = next;
    activeIdRef.current = next.activeId;
    setHistory(next);
    if (persistNow && !initial.current.blocked) {
      try {
        localStorage.setItem(HISTORY_KEY, JSON.stringify({ version: 1, ...next }));
        setStorageError("");
      } catch { setStorageError("History could not be saved on this browser. Your chats remain available in this tab."); }
    }
  }
  function update(id, changes) {
    commit((previous) => ({ ...previous, conversations: previous.conversations.map((item) => item.id === id
      ? { ...item, ...(typeof changes === "function" ? changes(item) : changes), updatedAt: Date.now() } : item) }));
  }
  function select(id) {
    commit((previous) => previous.conversations.some((item) => item.id === id) ? { ...previous, activeId: id } : previous);
  }
  function newChat() {
    const item = createConversation();
    commit((previous) => ({ activeId: item.id, conversations: [item, ...previous.conversations] }));
  }
  function remove(id) {
    commit((previous) => {
      const remaining = previous.conversations.filter((item) => item.id !== id);
      if (!remaining.length) remaining.push(createConversation());
      const nextId = previous.activeId === id ? [...remaining].sort((a, b) => b.updatedAt - a.updatedAt)[0].id : previous.activeId;
      return { activeId: nextId, conversations: remaining };
    }, true);
  }
  return { active, activeIdRef, conversations: [...history.conversations].sort((a, b) => b.updatedAt - a.updatedAt),
    update, select, newChat, remove, storageError };
}
