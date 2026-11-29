import { useEffect, useRef, useState } from "react";
import { ArrowUpRight, Check, CircleX, LoaderCircle, MessageCircle, Send, Sparkles, X } from "lucide-react";
import { Link } from "react-router-dom";
import { askSheCraft } from "../api/chat";
import "../styles/chat.css";

const timeFormat = new Intl.DateTimeFormat(undefined, {
  hour: "numeric",
  minute: "2-digit",
});
const maxQuestionLength = 1000;
const ragApiUrl = (process.env.REACT_APP_RAG_API_URL || "http://localhost:8000").replace(/\/$/, "");
const activityLabels = {
  input_guard: "Checking your request",
  supervisor: "Choosing a SheCraft specialist",
  jewelry_3d_agent: "Planning your 3D design",
  rag_agent: "Searching the jewelry guides",
  database_agent: "Checking the live catalog",
  requirements_agent: "Updating your design brief",
  validation: "Validating the result",
  output_guard: "Checking the final response",
  customer_requirements: "Reviewing your design preferences",
  requirements_tools: "Checking available options",
  requirements_output: "Preparing your design brief",
  gemstone_knowledge: "Searching the jewelry guides",
};
const toolLabels = {
  component_3d_library_lookup: "Finding compatible 3D components",
  modular_3d_assembly_planner: "Planning the 3D assembly",
  material_gem_appearance_mapper: "Preparing gemstone and metal appearance",
  lookup_supported_options: "Checking supported choices",
  check_required_fields: "Checking which details are needed",
  check_preference_consistency: "Checking your choices for conflicts",
  run_read_only_database_query: "Querying the live catalog",
  retrieve_jewelry_guides: "Retrieving guide information",
};

function activityLabel(event) {
  if (event.kind === "progress") return event.name;
  if (event.kind === "tool") return toolLabels[event.name] || "Using a SheCraft tool";
  return activityLabels[event.name] || "Working on your request";
}

function ActivityTimeline({ items, activeLabel, compact = false, failed = false }) {
  const visibleItems = items.slice(-5);
  const completedCount = items.filter((item) => item.status === "completed").length;
  const activeAlreadyListed = visibleItems.some(
    (item) => item.status === "active" && activityLabel(item) === activeLabel,
  );
  return (
    <section className={`sc-chat-activity${compact ? " sc-chat-activity--compact" : ""}`} aria-live="polite">
      <header className="sc-chat-activity-header">
        <span className="sc-chat-activity-icon"><Sparkles size={15} aria-hidden="true" /></span>
        <div>
          <strong>{activeLabel ? "SheCraft is working" : failed ? "Couldn't complete this request" : "Request complete"}</strong>
          <span>{activeLabel || (failed ? "Review the last activity before trying again" : `${completedCount || items.length} steps completed`)}</span>
        </div>
      </header>
      {activeLabel && <div className="sc-chat-activity-bar" aria-hidden="true"><span /></div>}
      <ol className="sc-chat-activity-list">
        {visibleItems.map((item) => (
          <li className={`sc-chat-activity-step sc-chat-activity-step--${item.status}`} key={item.id}>
            <span className="sc-chat-activity-marker">
              {item.status === "active"
                ? <LoaderCircle size={13} className="sc-chat-activity-spin" aria-hidden="true" />
                : item.status === "failed"
                  ? <CircleX size={13} aria-hidden="true" />
                  : <Check size={13} aria-hidden="true" />}
            </span>
            <span>{activityLabel(item)}</span>
          </li>
        ))}
        {activeLabel && !activeAlreadyListed && (
          <li className="sc-chat-activity-step sc-chat-activity-step--active" key="current-activity">
            <span className="sc-chat-activity-marker"><LoaderCircle size={13} className="sc-chat-activity-spin" aria-hidden="true" /></span>
            <span>{activeLabel}</span>
          </li>
        )}
      </ol>
    </section>
  );
}

function ChatMessage({ message, onPreview }) {
  const isAssistant = message.role === "assistant";

  return (
    <article className={`sc-chat-message sc-chat-message--${message.role}`}>
      <div className="sc-chat-byline">
        <span>{isAssistant ? "SheCraft" : "You"}</span>
        <time dateTime={message.time.toISOString()}>{timeFormat.format(message.time)}</time>
      </div>
      <p>{message.text}</p>
      {message.activity?.length > 0 && (
        <details className="sc-chat-activity-details">
          <summary>What SheCraft did · {message.activity.length} steps</summary>
          <ActivityTimeline items={message.activity} compact />
        </details>
      )}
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
      {message.brief?.preferences?.length > 0 && (
        <details className="sc-chat-sources">
          <summary>Design brief · {message.brief.status === "ready" ? "Ready for design" : "In progress"}</summary>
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
  const [messages, setMessages] = useState([]);
  const [draft, setDraft] = useState("");
  const [progress, setProgress] = useState("");
  const [failure, setFailure] = useState(null);
  const [conversationId, setConversationId] = useState(null);
  const [activityItems, setActivityItems] = useState([]);
  const activityRef = useRef([]);
  const activityId = useRef(0);
  const isPending = Boolean(progress);
  const launcherRef = useRef(null);
  const dialogRef = useRef(null);
  const closeRef = useRef(null);
  const logRef = useRef(null);
  const requestRef = useRef(null);
  const pressedBackdrop = useRef(false);

  useEffect(() => () => requestRef.current?.abort(), []);

  useEffect(() => {
    if (isOpen && logRef.current) {
      logRef.current.scrollTop = logRef.current.scrollHeight;
    }
  }, [isOpen, messages, progress, failure]);

  function recordProgress(message) {
    setProgress(message);
    const next = [
      ...activityRef.current.map((item) => item.kind === "progress" && item.status === "active"
        ? { ...item, status: "completed" }
        : item),
      { id: `progress-${++activityId.current}`, kind: "progress", name: message, status: "completed" },
    ];
    activityRef.current = next;
    setActivityItems(next);
  }

  function recordActivity(event) {
    if (!event?.kind || event.kind === "model") return;
    if (event.status === "started") setProgress(activityLabel(event));
    if (event.status === "failed") setProgress("A step needs attention");
    const key = `${event.kind}:${event.agent || ""}:${event.name || ""}`;
    const next = [...activityRef.current];
    if (event.status === "started") {
      if (!next.some((item) => item.key === key && item.status === "active")) {
        next.push({ ...event, id: `activity-${++activityId.current}`, key, status: "active" });
      }
    } else {
      let activeIndex = -1;
      for (let index = next.length - 1; index >= 0; index -= 1) {
        if (next[index].key === key && next[index].status === "active") {
          activeIndex = index;
          break;
        }
      }
      if (activeIndex >= 0) next[activeIndex] = { ...next[activeIndex], status: event.status };
      else next.push({ ...event, id: `activity-${++activityId.current}`, key });
    }
    activityRef.current = next;
    setActivityItems(next);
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
    requestRef.current = request;
    setProgress("Sending your request…");
    setFailure(null);
    activityRef.current = [];
    activityId.current = 0;
    setActivityItems([]);
    if (!retry) {
      setDraft("");
      setMessages((previous) => [...previous, { role: "user", text, time: new Date() }]);
    }

    try {
      const result = await askSheCraft(text, request.signal, recordProgress, conversationId, recordActivity);
      if (result.conversationId !== undefined) setConversationId(result.conversationId);
      setMessages((previous) => [...previous, {
        role: "assistant",
        text: result.answer,
        sources: result.sources,
        responseMode: result.responseMode,
        design: result.design,
        options: result.options,
        brief: result.brief,
        activity: activityRef.current,
        time: new Date(),
      }]);
    } catch (error) {
      if (!request.signal.aborted) {
        activityRef.current = activityRef.current.map((item) => item.status === "active"
          ? { ...item, status: "failed" }
          : item);
        setActivityItems(activityRef.current);
        setFailure({
          question: text,
          message: error.name === "SheCraftChatError" ? error.message : null,
          requestId: error.requestId,
        });
      }
    } finally {
      if (!request.signal.aborted) {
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
        className="sc-chat"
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
          <button type="button" className="sc-chat-close" aria-label="Close chat" onClick={closeChat} ref={closeRef}>
            <X size={21} aria-hidden="true" />
          </button>
        </header>

        <div className="sc-chat-scroll" ref={logRef} tabIndex={0} aria-label="Chat conversation">
          <div className="sc-chat-message sc-chat-message--assistant">
            <div className="sc-chat-byline">SheCraft</div>
            <p>Generate a ring or bracelet in 3D, or ask about jewelry. For a guide picture, say “show me a picture”; ask “explain it and show me a picture” for both text and images.</p>
          </div>

          <div role="log" aria-label="Messages" className="sc-chat-messages">
            {messages.map((message, index) => <ChatMessage key={index} message={message} onPreview={closeChat} />)}
          </div>
          {(isPending || failure) && (
            <ActivityTimeline items={activityItems} activeLabel={isPending ? progress : ""} failed={Boolean(failure)} />
          )}
          {messages.at(-1)?.options?.length > 0 && (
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
              {failure.requestId && <p className="sc-chat-request-id">Request {failure.requestId}</p>}
              <button type="button" onClick={() => { logRef.current.focus(); send(failure.question, true); }}>
                Try again
              </button>
            </div>
          )}
        </div>

        <footer className="sc-chat-footer">
          <form className="sc-chat-form" onSubmit={(event) => { event.preventDefault(); send(draft); }}>
            <input
              type="text"
              aria-label="Your jewelry question"
              placeholder="Ask a jewelry question"
              maxLength={maxQuestionLength}
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
            />
            <button type="submit" className="sc-button" disabled={isPending || !draft.trim()} aria-label="Send message">
              <Send size={18} aria-hidden="true" />
            </button>
          </form>
        </footer>
      </dialog>
    </>
  );
}
