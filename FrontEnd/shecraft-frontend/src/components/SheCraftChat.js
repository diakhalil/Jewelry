import { useEffect, useRef, useState } from "react";
import { ArrowUpRight, MessageCircle, Send, X, History, Plus } from "lucide-react";
import { Link } from "react-router-dom";
import { askSheCraft } from "../api/chat";
import FormattedAnswer from "./FormattedAnswer";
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
const backendApiUrl = (process.env.REACT_APP_API_URL || "http://localhost:5000").replace(/\/$/, "");
const visualOptionFields = new Set(["style", "stone", "side_stone_1", "side_stone_2", "side_stone_3", "cut", "stone_color", "color"]);

function gemstoneImageFilter(option) {
  // Keep the image itself sourced from stone.photoURL in MySQL. colorHex is
  // also a MySQL field; applying it to the catalog cut image makes each
  // selectable color visibly distinct for natural and lab-grown stones.
  if (!/^#[0-9a-f]{6}$/i.test(option.colorHex || "")) return undefined;
  const raw = option.colorHex.slice(1);
  const [r, g, b] = [0, 2, 4].map((offset) => parseInt(raw.slice(offset, offset + 2), 16) / 255);
  const max = Math.max(r, g, b);
  const min = Math.min(r, g, b);
  const delta = max - min;
  let hue = 0;
  if (delta) {
    if (max === r) hue = 60 * (((g - b) / delta) % 6);
    else if (max === g) hue = 60 * ((b - r) / delta + 2);
    else hue = 60 * ((r - g) / delta + 4);
  }
  if (hue < 0) hue += 360;
  const saturation = max === 0 ? 0 : delta / max;
  const baseHue = {
    diamond: 38,
    emerald: 140,
    ruby: 0,
    sapphire: 225,
  }[(option.gem || "").toLocaleLowerCase()] ?? 225;
  const rotation = ((hue - baseHue + 540) % 360) - 180;
  const tint = option.gem?.toLocaleLowerCase() === "diamond" ? "sepia(0.82) " : "";
  return `${tint}hue-rotate(${rotation}deg) saturate(${Math.max(0.12, saturation * 1.45)})`;
}

function conciseOptionPrompt(text, hasOptions) {
  if (!hasOptions || typeof text !== "string") return text;
  return text.replace(/\s*(?:You can choose from options such as|Available options include|Choose from the following options:)[\s\S]*$/i, "").trim() || text;
}

function optionFieldLabel(field) {
  if (field === "color") return "Gemstone color";
  const auroraColor = /^stone_color_(\d+)$/.exec(field || "");
  if (auroraColor) return `Gemstone color for Stone ${auroraColor[1]}`;
  if (field === "cut") return "Gemstone cut";
  if (field === "stone_count") return "Number of stones";
  if (field === "stone") return "Gemstone for Stone 1";
  const sideStone = /^side_stone_(\d+)$/.exec(field || "");
  if (sideStone) return `Gemstone for Stone ${Number(sideStone[1]) + 1}`;
  return (field || "").replace(/_/g, " ");
}

function ChatMessage({ message, onPreview, onSelectOption, isPending }) {
  const isAssistant = message.role === "assistant";
  const optionField = message.brief?.option_field;
  const optionLabels = message.brief?.options || [];
  const preferences = message.brief?.preferences || [];
  const preference = (field) => preferences.find((item) => item.field === field)?.value || "";
  const isAurora = preference("style").toLocaleLowerCase().includes("aurora");
  const showOptionPanel = optionLabels.length > 0 && !(isAurora && optionField === "color");
  const auroraColor = /^stone_color_(\d+)$/.exec(optionField || "");
  const auroraColorGemField = auroraColor
    ? ({ 1: "stone", 2: "side_stone_1", 3: "side_stone_2" }[auroraColor[1]])
    : "";
  const visualLookupField = auroraColor ? "color" : optionField;
  const gemContext = auroraColor
    ? preference(auroraColorGemField)
    : ["cut", "color"].includes(optionField)
    ? (isAurora
      ? (preference("side_stone_2") || preference("side_stone_1") || preference("stone"))
      : (preference("stone") || preference("side_stone_1") || preference("side_stone_2") || preference("side_stone_3")))
    : "";
  const colorContext = optionField === "cut" && !isAurora ? preference("color") : "";
  const styleContext = preference("style");
  const monthContext = preference("birth_month");
  const jewelryType = preference("jewelry_type");
  const visualKey = JSON.stringify([optionField, visualLookupField, optionLabels, gemContext, colorContext, monthContext, jewelryType, styleContext]);
  const [visualOptions, setVisualOptions] = useState([]);
  const assistantText = conciseOptionPrompt(message.text, optionLabels.length > 0);

  useEffect(() => {
    if (!visualOptionFields.has(visualLookupField) || optionLabels.length === 0) {
      setVisualOptions([]);
      return undefined;
    }
    const controller = new AbortController();
    const params = new URLSearchParams({ field: visualLookupField });
    optionLabels.slice(0, 60).forEach((label) => params.append("option", label));
    if (gemContext) params.set("gem", gemContext);
    if (colorContext) params.set("color", colorContext);
    if (styleContext) params.set("style", styleContext);
    if (monthContext) params.set("month", monthContext);
    if (jewelryType) params.set("type", jewelryType);
    fetch(`${backendApiUrl}/api/design-catalog/visual-options?${params}`, { signal: controller.signal })
      .then((response) => response.ok ? response.json() : Promise.reject(new Error("Visual options are unavailable")))
      .then((data) => setVisualOptions(Array.isArray(data.options) ? data.options : []))
      .catch((error) => { if (error.name !== "AbortError") setVisualOptions([]); });
    return () => controller.abort();
  // visualKey captures the labels and confirmed context for this message.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visualKey]);

  return (
    <article className={`sc-chat-message sc-chat-message--${message.role}`}>
      <div className="sc-chat-byline">
        <span>{isAssistant ? "SheCraft" : "You"}</span>
        <time dateTime={message.time.toISOString()}>{timeFormat.format(message.time)}</time>
      </div>
      {isAssistant
        ? <FormattedAnswer content={assistantText} />
        : <p>{message.text}</p>}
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
      {showOptionPanel && (
        <details className="sc-chat-sources sc-chat-choice-panel" open>
          <summary>Available options · {optionFieldLabel(optionField)}</summary>
          {visualOptions.length > 0 ? (
            <div className="sc-chat-option-cards" aria-label={`Available ${optionField} options`}>
              {visualOptions.map((option) => {
                return <button
                  className="sc-chat-option-card"
                  key={`${option.label}-${option.gem}-${option.color}-${option.cut}`}
                  type="button"
                  disabled={isPending}
                  onClick={() => onSelectOption(option.selection || option.label)}
                  aria-label={`Select ${option.displayLabel || option.label}`}
                >
                    <span className="sc-chat-option-image">
                    {option.imageUrl && option.imagePosition ? (
                      <span
                        className="sc-chat-option-sprite"
                        role="img"
                        aria-label={`${option.displayLabel || option.label} gemstone`}
                        style={{
                          backgroundImage: `url(${option.imageUrl.startsWith("http") ? option.imageUrl : `${backendApiUrl}${option.imageUrl}`})`,
                          backgroundPosition: option.imagePosition,
                          filter: gemstoneImageFilter(option),
                        }}
                      />
                    ) : option.imageUrl ? (
                      <img
                        src={option.imageUrl.startsWith("http") ? option.imageUrl : `${backendApiUrl}${option.imageUrl}`}
                        alt={`${option.label} gemstone`}
                        loading="lazy"
                        style={{ filter: gemstoneImageFilter(option) }}
                      />
                    ) : <span className="sc-chat-option-image-missing">Image unavailable</span>}
                    {option.colorHex && <span className="sc-chat-option-swatch" style={{ backgroundColor: option.colorHex }} aria-hidden="true" />}
                  </span>
                  <span className="sc-chat-option-label">{option.displayLabel || option.label}</span>
                </button>;
              })}
            </div>
          ) : (
            <ul className="sc-chat-option-list">
              {optionLabels.map(option => (
                <li key={option}>
                  <button type="button" disabled={isPending} onClick={() => onSelectOption(option)}>{option}</button>
                </li>
              ))}
            </ul>
          )}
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
  const { persistConversation } = history;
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
  // Only show a preview attached to the latest assistant reply. An older render
  // must not look like the result of a newer requirements or gemstone selection.
  const latestAssistantReply = [...messages].reverse().find((message) => message.role === "assistant");
  const preview = latestAssistantReply?.design?.id ? latestAssistantReply.design : null;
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
      const assistantMessage = {
        role: "assistant",
        text: result.answer,
        sources: result.sources,
        responseMode: result.responseMode,
        design: result.design,
        options: result.options,
        brief: result.brief,
        validation: result.validation,
        time: new Date(),
      };
      update(targetId, (previous) => ({ messages: [...previous.messages, assistantMessage] }));
      persistConversation(targetId);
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
            {messages.map((message, index) => (
              <ChatMessage
                key={index}
                message={message}
                onPreview={closeChat}
                onSelectOption={(option) => send(option)}
                isPending={isPending}
              />
            ))}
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
