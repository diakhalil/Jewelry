import { useEffect, useRef, useState } from "react";
import { deleteSavedConversation, importSavedConversation, loadSavedConversations, renameSavedConversation, saveSavedConversation } from "../api/chat";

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
  const [historySyncError, setHistorySyncError] = useState("");
  const historyRef = useRef(history);
  const activeIdRef = useRef(history.activeId);
  const serverReadyRef = useRef(false);
  const deletedIdsRef = useRef(new Set());
  const active = history.conversations.find((item) => item.id === history.activeId);

  useEffect(() => {
    if (process.env.NODE_ENV === "test") return undefined;
    let cancelled = false;
    loadSavedConversations().then((data) => {
      if (cancelled || !Array.isArray(data.conversations)) return;
      const current = historyRef.current;
      const merged = new Map(data.conversations.filter((item) => !deletedIdsRef.current.has(item.id)).map((item) => [item.id, {
        ...item,
        sessionId: item.sessionId || item.id,
        messages: (Array.isArray(item.messages) ? item.messages : []).map((message) => ({
          ...message,
          time: Number.isFinite(Date.parse(message.time)) ? new Date(message.time) : new Date(0),
          options: Array.isArray(message.options) ? message.options : [],
          sources: Array.isArray(message.sources) ? message.sources : [],
        })),
      }]));
      for (const item of current.conversations) {
        const saved = merged.get(item.id);
        if (!saved) {
          merged.set(item.id, item);
          if (item.messages.length) {
            Promise.resolve(importSavedConversation?.(item)).catch(() => {
              setHistorySyncError("Some browser-saved chats could not be copied to the server.");
            });
          }
        } else if (Number(item.updatedAt || 0) >= Number(saved.updatedAt || 0)) {
          merged.set(item.id, item);
          if (item.messages.length) {
            Promise.resolve(importSavedConversation?.(item, true)).catch(() => {
              setHistorySyncError("A newer browser-saved chat could not be synced to the server.");
            });
          }
        }
      }
      const conversations = [...merged.values()].sort((left, right) => Number(right.updatedAt || 0) - Number(left.updatedAt || 0));
      if (!conversations.length) conversations.push(createConversation());
      const next = {
        conversations,
        activeId: conversations.some((item) => item.id === current.activeId)
          ? current.activeId
          : conversations[0].id,
      };
      serverReadyRef.current = true;
      historyRef.current = next;
      activeIdRef.current = next.activeId;
      setHistory(next);
      for (const item of next.conversations) {
        if (item.messages.length) {
          Promise.resolve(saveSavedConversation?.(item)).catch(() => {
            setHistorySyncError("A chat could not be saved to the server. Your browser copy is still available.");
          });
        }
      }
      setHistorySyncError("");
    }).catch(() => {
      if (!cancelled) setHistorySyncError("Saved chats could not be loaded from the server. Your browser copy is still available.");
    });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    if (initial.current.blocked || historyRef.current !== history) return;
    try {
      localStorage.setItem(HISTORY_KEY, JSON.stringify({ version: 1, ...history }));
      setStorageError("");
    } catch { setStorageError("History could not be saved on this browser. Your chats remain available in this tab."); }
  }, [history]);

  function commit(change, persistNow = false) {
    const previousState = historyRef.current;
    const next = change(previousState);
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
    const existing = historyRef.current.conversations.find((item) => item.id === id);
    const requested = typeof changes === "function" ? changes(existing || {}) : changes;
    if (existing && typeof requested?.title === "string" && requested.title !== existing.title) {
      Promise.resolve(renameSavedConversation?.(id, requested.title)).catch(() => {
        setHistorySyncError("A chat rename could not be saved to the server.");
      });
    }
    commit((previous) => ({ ...previous, conversations: previous.conversations.map((item) => item.id === id
      ? { ...item, ...requested, updatedAt: Date.now() } : item) }));
  }
  function syncConversation(id, changes = {}) {
    if (!serverReadyRef.current || deletedIdsRef.current.has(id)) return;
    const existing = historyRef.current.conversations.find((item) => item.id === id);
    if (!existing) return;
    const conversation = { ...existing, ...changes };
    Promise.resolve(saveSavedConversation?.(conversation)).then(() => {
      setHistorySyncError("");
    }).catch(() => {
      if (deletedIdsRef.current.has(id)) return;
      setHistorySyncError("A chat could not be saved to the server. Your browser copy is still available.");
    });
  }
  function persistConversation(id) {
    if (!serverReadyRef.current || deletedIdsRef.current.has(id)) return;
    const conversation = historyRef.current.conversations.find((item) => item.id === id);
    if (!conversation?.messages.length) return;
    Promise.resolve(saveSavedConversation?.(conversation)).then(() => {
      setHistorySyncError("");
    }).catch(() => {
      if (deletedIdsRef.current.has(id)) return;
      setHistorySyncError("A chat could not be saved to the server. Your browser copy is still available.");
    });
  }
  function select(id) {
    commit((previous) => previous.conversations.some((item) => item.id === id) ? { ...previous, activeId: id } : previous);
  }
  function newChat() {
    const item = createConversation();
    commit((previous) => ({ activeId: item.id, conversations: [item, ...previous.conversations] }));
  }
  function remove(id) {
    deletedIdsRef.current.add(id);
    Promise.resolve(deleteSavedConversation?.(id)).then(() => {
      deletedIdsRef.current.delete(id);
    }).catch(() => {
      setHistorySyncError("A deleted chat could not be removed from the server.");
    });
    commit((previous) => {
      const remaining = previous.conversations.filter((item) => item.id !== id);
      if (!remaining.length) remaining.push(createConversation());
      const nextId = previous.activeId === id ? [...remaining].sort((a, b) => b.updatedAt - a.updatedAt)[0].id : previous.activeId;
      return { activeId: nextId, conversations: remaining };
    }, true);
  }
  return { active, activeIdRef, conversations: [...history.conversations].sort((a, b) => b.updatedAt - a.updatedAt),
    update, syncConversation, persistConversation, select, newChat, remove,
    storageError: storageError || historySyncError };
}
