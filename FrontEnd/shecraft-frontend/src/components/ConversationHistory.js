import { useEffect, useRef, useState } from "react";
import { Plus, MoreHorizontal, MessageCircle } from "lucide-react";

export default function ConversationHistory({ history, onSelect, onNew, onDelete }) {
  const [editing, setEditing] = useState(null);
  const [name, setName] = useState("");
  const [menu, setMenu] = useState(null);
  const [deleting, setDeleting] = useState(null);
  const keepRef = useRef(null), newRef = useRef(null), triggerRef = useRef(null);
  const popupRef = useRef(null), menuRef = useRef(null);
  useEffect(() => {
    if (deleting) { popupRef.current?.showModal(); keepRef.current?.focus(); }
  }, [deleting]);
  useEffect(() => {
    if (!menu) return;
    menuRef.current?.querySelector("button")?.focus();
    function dismiss(event) {
      if (event.type === "keydown" && event.key !== "Escape") return;
      if (event.type === "pointerdown" && (menuRef.current?.contains(event.target) || triggerRef.current?.contains(event.target))) return;
      setMenu(null);
      if (event.type === "keydown") { event.preventDefault(); event.stopPropagation(); triggerRef.current?.focus(); }
    }
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("keydown", dismiss, true);
    return () => { document.removeEventListener("pointerdown", dismiss); document.removeEventListener("keydown", dismiss, true); };
  }, [menu]);
  function closeConfirmation() {
    popupRef.current?.close(); setDeleting(null);
    if (triggerRef.current?.isConnected) triggerRef.current.focus(); else newRef.current?.focus();
  }
  return <>
    <aside className="sc-chat-history" aria-label="Conversation history">
      <button ref={newRef} type="button" className="sc-button sc-chat-new" onClick={onNew}><Plus size={16} aria-hidden="true" />New Chat</button>
      <p className="sc-chat-history-label">Your conversations</p>
      <ul>
        {history.conversations.map((item) => (
          <li key={item.id} className={item.id === history.active.id ? "is-active" : ""}>
            {editing === item.id ? (
              <form aria-label="Rename conversation" onSubmit={(event) => {
                event.preventDefault();
                if (name.trim()) { history.update(item.id, { title: name.trim(), renamed: true }); setEditing(null); }
              }}>
                <input aria-label="Conversation name" autoFocus maxLength={80} value={name} onChange={(event) => setName(event.target.value)} />
                <button type="submit" disabled={!name.trim()}>Save name</button>
                <button type="button" onClick={() => setEditing(null)}>Cancel</button>
              </form>
            ) : <>
              <button type="button" className="sc-chat-history-select" aria-current={item.id === history.active.id ? "page" : undefined}
                onClick={() => onSelect(item.id)} title={item.title}>
                <MessageCircle size={15} aria-hidden="true" /><span>{item.title}</span>
              </button>
              <button type="button" className="sc-chat-history-more" aria-label={`Actions for ${item.title}`} aria-haspopup="menu"
                aria-expanded={menu?.item.id === item.id} onClick={(event) => {
                  triggerRef.current = event.currentTarget;
                  const rect = event.currentTarget.getBoundingClientRect();
                  setMenu(menu?.item.id === item.id ? null : { item, left: Math.max(8, Math.min(rect.right - 144, window.innerWidth - 152)), top: Math.max(8, Math.min(rect.bottom, window.innerHeight - 104)) });
                }}><MoreHorizontal size={18} aria-hidden="true" /></button>
            </>}
          </li>
        ))}
      </ul>
    </aside>
    {menu && <div ref={menuRef} role="menu" aria-label={`Actions for ${menu.item.title}`} className="sc-chat-history-menu" style={{ left: menu.left, top: menu.top }}>
      <button type="button" role="menuitem" aria-label={`Rename ${menu.item.title}`} onClick={() => { setEditing(menu.item.id); setName(menu.item.title); setMenu(null); }}>Rename</button>
      <button type="button" role="menuitem" aria-label={`Delete ${menu.item.title}`} onClick={() => { setEditing(null); setDeleting(menu.item); setMenu(null); }}>Delete</button>
    </div>}
    {deleting && <dialog ref={popupRef} className="sc-chat-delete-dialog" role="alertdialog" aria-label="Delete conversation confirmation"
      onCancel={(event) => { event.preventDefault(); event.stopPropagation(); closeConfirmation(); }}
      onKeyDown={(event) => { if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); closeConfirmation(); } }}>
      <h3>Delete this conversation?</h3>
      <div className="sc-chat-delete-actions">
        <button ref={keepRef} type="button" onClick={closeConfirmation}>Cancel</button>
        <button type="button" onClick={() => { popupRef.current?.close(); onDelete(deleting.id); setDeleting(null); newRef.current?.focus(); }}>Delete</button>
      </div>
    </dialog>}
  </>;
}
