import { useEffect, useRef, useState } from "react";
import { ArrowUpRight, MessageCircle, Send, X, History, Plus } from "lucide-react";
import { Link } from "react-router-dom";
import { askSheCraft } from "../api/chat";
import useConversationHistory from "./useConversationHistory";
import ConversationHistory from "./ConversationHistory";
import SapphireRingPreview from "../pages/SapphireRingPreview";
import "../styles/chat.css";

const timeFormat = new Intl.DateTimeFormat(undefined, {
  hour: "numeric",
  minute: "2-digit",
});
const maxQuestionLength = 1000;
const ragApiUrl = (process.env.REACT_APP_RAG_API_URL || "http://localhost:8000").replace(/\/$/, "");
function ChatMessage({ message, onPreview }) {
  const isAssistant = message.role === "assistant";

  return (
    <article className={`sc-chat-message sc-chat-message--${message.role}`}>
      <div className="sc-chat-byline">
        <span>{isAssistant ? "SheCraft" : "You"}</span>
        <time dateTime={message.time.toISOString()}>{timeFormat.format(message.time)}</time>
      </div>
      <p>{message.text}</p>
      {message.design && (
        <Link
          className="sc-button sc-chat-preview"
          to={`/designs/${message.design.id}`}
          state={{ title: message.design.title }}
          onClick={onPreview}
        >
          View your {message.design.kind} in 3D
          <ArrowUpRight size={16} aria-hidden="true" />
        </Link>
      )}
      {message.brief?.options?.length > 0 && (
        <details className="sc-chat-sources">
          <summary>Available options · {message.brief.option_field?.replace(/_/g, " ")}</summary>
          <ul>{message.brief.options.map(option => <li key={option}>{option}</li>)}</ul>
        </details>
      )}
      {message.brief?.preferences?.length > 0 && (
        <details className="sc-chat-sources">
          <summary>Design brief · {{ready: "Ready for design", collecting: "In progress", needs_review: "Extras need design review"}[message.brief.status]}</summary>
          <ul>
            {message.brief.preferences.map((preference, index) => (
              <li key={`${preference.field}-${index}`}>
                <strong>{preference.field.replace(/_/g, " ")}</strong>: {preference.value}
                {preference.intent !== "required" && ` · ${preference.intent}`}
              </li>
            ))}
          </ul>
        </details>
      )}
      {message.sources?.some((source) => source.kind === "image" && source.image_url) && (
        <div className="sc-chat-image-results" aria-label="Retrieved jewelry images">
          {message.sources
            .filter((source) => source.kind === "image" && source.image_url)
            .map((source) => (
              <figure key={`${source.image_id || source.reference}-${source.title}`}>
                <img
                  src={source.image_url.startsWith("http") ? source.image_url : `${ragApiUrl}${source.image_url}`}
                  alt={source.excerpt || `Retrieved image from ${source.title}`}
                  loading="lazy"
                />
                <figcaption>
                  {source.reference} | {source.title}
                  {source.page != null ? ` | page ${Array.isArray(source.page) ? source.page.join(", ") : source.page}` : ""}
                </figcaption>
              </figure>
            ))}
        </div>
      )}
      {message.sources?.length > 0 && (
        <details className="sc-chat-sources">
          <summary>Sources ({message.sources.length})</summary>
          <ul>
            {message.sources.map((source, index) => (
              <li key={index}>
                <strong>{source.reference} · {source.title}{source.page ? ` · p. ${source.page}` : ""}</strong>
                {source.excerpt && <p>{source.excerpt}</p>}
              </li>
            ))}
          </ul>
        </details>
      )}
    </article>
  );
}

export default function SheCraftChat() {
  const [isOpen, setIsOpen] = useState(false);
  const history = useConversationHistory();
  const { active, activeIdRef, update } = history;
  const { messages, draft, failure } = active;
  const [historyOpen, setHistoryOpen] = useState(() => window.matchMedia ? window.matchMedia("(min-width: 900px)").matches : true);
  const [compactHistory, setCompactHistory] = useState(() => window.matchMedia ? window.matchMedia("(max-width: 760px)").matches : false);
  useEffect(() => {
    if (!window.matchMedia) return;
    const media = window.matchMedia("(max-width: 760px)");
    const resize = () => setCompactHistory(media.matches);
    media.addEventListener?.("change", resize);
    return () => media.removeEventListener?.("change", resize);
  }, []);
  const [progress, setProgress] = useState("");
  const preview = [...messages].reverse().find((message) => message.design?.id)?.design;
  const isPending = Boolean(progress);
  const launcherRef = useRef(null);
  const dialogRef = useRef(null);
  const closeRef = useRef(null);
  const logRef = useRef(null);
  const composerRef = useRef(null);
  const requestRef = useRef(null);
  const pressedBackdrop = useRef(false);

  useEffect(() => () => requestRef.current?.abort(), []);

  useEffect(() => {
    if (isOpen && logRef.current) {
      logRef.current.scrollTop = logRef.current.scrollHeight;
    }
  }, [isOpen, messages, progress, failure]);

  function cancelRequest() {
    requestRef.current?.abort();
    requestRef.current = null;
    setProgress("");
  }

  function newChat() {
    cancelRequest();
    history.newChat();
    if (compactHistory) setHistoryOpen(false);
    composerRef.current?.focus();
  }

  function selectChat(id) {
    if (id === active.id) return;
    cancelRequest();
    history.select(id);
    if (compactHistory) setHistoryOpen(false);
    composerRef.current?.focus();
  }

  function recordProgress(message) {
    if (/generating|geometry/i.test(message)) setProgress("Creating your 3D jewelry");
    else if (/preparing.*preview/i.test(message)) setProgress("Preparing your preview");
    else if (/guide|searching/i.test(message)) setProgress("Finding jewelry information");
    else if (/catalog|database|inventory/i.test(message)) setProgress("Checking the catalog");
    else setProgress("Reviewing your request");
  }

  useEffect(() => {
    const viewport = window.visualViewport;
    if (!isOpen || !viewport) return;

    const dialog = dialogRef.current;
    function fitViewport() {
      dialog.style.setProperty("--sc-chat-viewport-height", `${viewport.height}px`);
      dialog.style.setProperty("--sc-chat-viewport-bottom",
        `${Math.max(0, window.innerHeight - viewport.height - viewport.offsetTop)}px`);
    }

    fitViewport();
    viewport.addEventListener("resize", fitViewport);
    viewport.addEventListener("scroll", fitViewport);
    return () => {
      viewport.removeEventListener("resize", fitViewport);
      viewport.removeEventListener("scroll", fitViewport);
    };
  }, [isOpen]);

  function openChat() {
    pressedBackdrop.current = false;
    dialogRef.current.showModal();
    setIsOpen(true);
    closeRef.current.focus();
  }

  function closeChat() {
    dialogRef.current.close();
    setIsOpen(false);
    launcherRef.current.focus();
  }

  async function send(question, retry = false) {
    const text = question.trim();
    if (!text || text.length > maxQuestionLength || requestRef.current) return;

    const request = new AbortController();
    const targetId = active.id;
    const isCurrent = () => !request.signal.aborted && requestRef.current === request && activeIdRef.current === targetId;
    requestRef.current = request;
    setProgress("Sending your request…");
    update(targetId, { failure: null });
    if (!retry) {
      update(targetId, (previous) => ({ draft: "", messages: [...previous.messages, { role: "user", text, time: new Date() }],
        ...(!previous.renamed && !previous.messages.some((message) => message.role === "user") ? { title: text.slice(0, 48) } : {}) }));
    }

    try {
      const result = await askSheCraft(text, request.signal, (message) => { if (isCurrent()) recordProgress(message); }, active.sessionId);
      if (!isCurrent()) return;
      update(targetId, (previous) => ({ messages: [...previous.messages, {
        role: "assistant",
        text: result.answer,
        sources: result.sources,
        responseMode: result.responseMode,
        design: result.design,
        options: result.options,
        brief: result.brief,
        time: new Date(),
      }] }));
    } catch (error) {
      if (isCurrent()) {
        update(targetId, { failure: {
          question: text,
          message: error.name === "SheCraftChatError" && !/agent|provider|workflow|python|sql|trace/i.test(error.message) ? error.message : null,
          requestId: error.requestId,
        } });
      }
    } finally {
      if (requestRef.current === request) {
        requestRef.current = null;
        setProgress("");
      }
    }
  }

  return (
    <>
      <button
        type="button"
        className="sc-button sc-chat-launcher"
        aria-haspopup="dialog"
        aria-controls="shecraft-chat"
        aria-expanded={isOpen}
        onClick={openChat}
        ref={launcherRef}
      >
        <MessageCircle size={20} aria-hidden="true" />
        Ask SheCraft
      </button>

      <dialog
        id="shecraft-chat"
        className={`sc-chat${preview ? " sc-chat--with-preview" : ""}`}
        aria-labelledby="shecraft-chat-title"
        ref={dialogRef}
        onCancel={(event) => { event.preventDefault(); closeChat(); }}
        onPointerDown={(event) => {
          pressedBackdrop.current = event.target === event.currentTarget;
        }}
        onClick={(event) => {
          if (pressedBackdrop.current && event.target === event.currentTarget) closeChat();
          pressedBackdrop.current = false;
        }}
      >
        <header className="sc-chat-header">
          <span className="sc-chat-avatar"><MessageCircle size={21} aria-hidden="true" /></span>
          <div>
            <h2 id="shecraft-chat-title">Ask SheCraft</h2>
            <p>Jewelry design assistant</p>
          </div>
          <div className="sc-chat-header-actions">
          {!historyOpen && <button type="button" className="sc-button sc-chat-new" onClick={newChat}><Plus size={16} aria-hidden="true" />New Chat</button>}
          <button type="button" className="sc-chat-close" aria-label="Toggle conversation history" aria-expanded={historyOpen} onClick={() => setHistoryOpen((value) => !value)}><History size={20} aria-hidden="true" /></button>
          <button type="button" className="sc-chat-close" aria-label="Close chat" onClick={closeChat} ref={closeRef}>
            <X size={21} aria-hidden="true" />
          </button>
          </div>
        </header>
        <div className={`sc-chat-workspace${historyOpen ? " sc-chat-workspace--history" : ""}`}>
        {historyOpen && compactHistory && <button type="button" className="sc-chat-history-backdrop" aria-label="Close conversation history" onClick={() => setHistoryOpen(false)} />}
        {historyOpen && <ConversationHistory history={history} onNew={newChat} onSelect={selectChat} onDelete={(id) => {
          if (id === active.id) cancelRequest();
          history.remove(id);
        }} />}
        <main className="sc-chat-main">
        <div className="sc-chat-scroll" ref={logRef} tabIndex={0} aria-label="Chat conversation">
          <div role="log" aria-label="Messages" className="sc-chat-messages">
            {messages.map((message, index) => <ChatMessage key={index} message={message} onPreview={closeChat} />)}
          </div>
          {isPending && (
            <p role="status" aria-live="polite">
              {progress}<span className="sc-chat-loading-dots" aria-hidden="true"><span>.</span><span>.</span><span>.</span></span>
            </p>
          )}
          {!messages.at(-1)?.brief && messages.at(-1)?.options?.length > 0 && (
            <div className="sc-chat-prompts" aria-label="Design choices">
              {messages.at(-1).options.map((option) => (
                <button key={option} type="button" disabled={isPending} onClick={() => send(option)}>
                  {option}
                </button>
              ))}
            </div>
          )}
          {failure && (
            <div className="sc-chat-error">
              <p role="alert">{failure.message || "The jewelry assistant is temporarily unavailable."}</p>
              {failure.requestId && <details className="sc-chat-request-id"><summary>Support reference</summary>{failure.requestId}</details>}
              <button type="button" onClick={() => { logRef.current.focus(); send(failure.question, true); }}>
                Try again
              </button>
            </div>
          )}
        </div>

        <footer className="sc-chat-footer">
          {history.storageError && <p className="sc-chat-storage-note" role="alert">{history.storageError}</p>}
          <form className="sc-chat-form" onSubmit={(event) => { event.preventDefault(); send(draft); }}>
            <input
              ref={composerRef}
              type="text"
              aria-label="Your jewelry question"
              placeholder="Ask a jewelry question"
              maxLength={maxQuestionLength}
              value={draft}
              onChange={(event) => update(active.id, { draft: event.target.value })}
            />
            <button type="submit" className="sc-button" disabled={isPending || !draft.trim()} aria-label="Send message">
              <Send size={18} aria-hidden="true" />
            </button>
          </form>
        </footer>
        </main>
        {preview && <aside className="sc-chat-preview-panel" aria-label="Current conversation preview">
          <SapphireRingPreview key={`${active.id}:${preview.id}`} embedded previewDesign={preview} />
        </aside>}
        </div>
      </dialog>
    </>
  );
}
