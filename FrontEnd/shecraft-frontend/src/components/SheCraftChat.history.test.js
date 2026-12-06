import { act, fireEvent, render, screen, within } from "@testing-library/react";
import SheCraftChat from "./SheCraftChat";
import { askSheCraft, loadSavedConversations } from "../api/chat";
import { HISTORY_KEY } from "./useConversationHistory";
import { StrictMode } from "react";
import userEvent from "@testing-library/user-event";

jest.mock("../api/chat");
jest.mock("../pages/SapphireRingPreview", () => ({ previewDesign }) => <div data-testid="restored-preview">{previewDesign.id}</div>);
jest.mock("react-router-dom", () => ({ Link: ({ to, children }) => <a href={to}>{children}</a> }), { virtual: true });

beforeEach(() => {
  localStorage.clear(); askSheCraft.mockReset();
  loadSavedConversations.mockResolvedValue({ conversations: [] });
  HTMLDialogElement.prototype.showModal = function () { this.setAttribute("open", ""); };
  HTMLDialogElement.prototype.close = function () { this.removeAttribute("open"); };
});

function open() {
  const view = render(<SheCraftChat />);
  fireEvent.click(screen.getByRole("button", { name: "Ask SheCraft" }));
  return view;
}
function send(text) {
  fireEvent.change(screen.getByRole("textbox", { name: "Your jewelry question" }), { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: "Send message" }));
}
const log = () => within(screen.getByRole("log", { name: "Messages" }));
function historyAction(title, action) {
  fireEvent.click(screen.getByRole("button", { name: `Actions for ${title}` }));
  fireEvent.click(screen.getByRole("menuitem", { name: `${action} ${title}` }));
}

test("new chats isolate session IDs, suggestions, errors and previews; switching restores the original", async () => {
  askSheCraft.mockResolvedValueOnce({ answer: "First reply", design: { id: "model-a", kind: "ring" }, options: ["Pink"] })
    .mockRejectedValueOnce(new Error("temporary"));
  open(); send("First ring");
  await screen.findByText("First reply");
  const originalId = askSheCraft.mock.calls[0][3];
  expect(screen.getByTestId("restored-preview")).toHaveTextContent("model-a");
  fireEvent.click(screen.getByRole("button", { name: "New Chat" }));
  expect(log().queryByText("First reply")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Pink" })).not.toBeInTheDocument();
  expect(screen.queryByTestId("restored-preview")).not.toBeInTheDocument();
  send("Second ring"); await screen.findByRole("alert");
  expect(askSheCraft.mock.calls[1][3]).not.toBe(originalId);
  fireEvent.click(screen.getByRole("button", { name: "First ring" }));
  expect(log().getByText("First reply")).toBeVisible();
  expect(screen.getByRole("button", { name: "Pink" })).toBeVisible();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.getByTestId("restored-preview")).toHaveTextContent("model-a");
  askSheCraft.mockResolvedValueOnce({ answer: "Continued", options: [] });
  fireEvent.click(screen.getByRole("button", { name: "Pink" })); await screen.findByText("Continued");
  expect(askSheCraft.mock.calls[2][3]).toBe(originalId);
});

test("rename, delete confirmation and refresh preserve only the appropriate conversations", async () => {
  askSheCraft.mockResolvedValue({ answer: "Saved reply", options: ["Blue"], design: { id: "model-saved", kind: "ring" } });
  let view = open(); send("My ring"); await screen.findByText("Saved reply");
  const sessionId = askSheCraft.mock.calls[0][3];
  historyAction("My ring", "Rename");
  fireEvent.change(screen.getByRole("textbox", { name: "Conversation name" }), { target: { value: "Anniversary" } });
  fireEvent.click(screen.getByRole("button", { name: "Save name" }));
  view.unmount(); view = open();
  expect(screen.getByRole("button", { name: "Anniversary" })).toHaveAttribute("aria-current", "page");
  expect(log().getByText("Saved reply")).toBeVisible();
  expect(screen.getByTestId("restored-preview")).toHaveTextContent("model-saved");
  expect(screen.getByRole("button", { name: "Blue" })).toBeVisible();
  askSheCraft.mockResolvedValueOnce({ answer: "Restored continuation" });
  fireEvent.click(screen.getByRole("button", { name: "Blue" }));
  await screen.findByText("Restored continuation");
  expect(askSheCraft.mock.calls.at(-1)[3]).toBe(sessionId);
  historyAction("Anniversary", "Delete");
  expect(screen.getByRole("alertdialog")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(log().getByText("Saved reply")).toBeVisible();
  historyAction("Anniversary", "Delete");
  fireEvent.click(screen.getByRole("button", { name: "Delete" }));
  expect(log().queryByText("Saved reply")).not.toBeInTheDocument();
  expect(JSON.parse(localStorage.getItem(HISTORY_KEY)).conversations.some((item) => item.sessionId === sessionId)).toBe(false);
  view.unmount(); open();
  expect(screen.queryByRole("button", { name: "Anniversary" })).not.toBeInTheDocument();
});

test("late responses and progress after New Chat cannot contaminate the new conversation", async () => {
  let resolve, progress;
  askSheCraft.mockImplementationOnce((_q, _signal, report) => { progress = report; return new Promise((done) => { resolve = done; }); });
  open(); send("Pending ring");
  const signal = askSheCraft.mock.calls[0][1];
  fireEvent.click(screen.getByRole("button", { name: "New Chat" }));
  expect(signal.aborted).toBe(true);
  await act(async () => { progress("Generating geometry"); resolve({ answer: "Old reply", options: ["Old choice"], design: { id: "old", kind: "ring" } }); });
  expect(screen.queryByRole("status")).not.toBeInTheDocument();
  expect(log().queryByText("Old reply")).not.toBeInTheDocument();
  expect(screen.queryByTestId("restored-preview")).not.toBeInTheDocument();
  askSheCraft.mockResolvedValueOnce({ answer: "Fresh reply" }); send("Fresh ring");
  await screen.findByText("Fresh reply");
});

test("corrupt local history is not overwritten and the sidebar can collapse", () => {
  localStorage.setItem(HISTORY_KEY, "broken history"); open();
  expect(screen.getByRole("alert")).toHaveTextContent("existing saved data has been kept");
  expect(localStorage.getItem(HISTORY_KEY)).toBe("broken history");
  fireEvent.click(screen.getByRole("button", { name: "Toggle conversation history" }));
  expect(screen.queryByRole("complementary", { name: "Conversation history" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "New Chat" })).toBeVisible();
});

test("recent activity moves a conversation first and storage errors do not discard chats", async () => {
  let clock = 1000;
  const now = jest.spyOn(Date, "now").mockImplementation(() => ++clock);
  const storage = jest.spyOn(Storage.prototype, "setItem");
  try {
    askSheCraft.mockResolvedValue({ answer: "A saved reply" });
    open(); send("First design"); await screen.findByText("A saved reply");
    fireEvent.click(screen.getByRole("button", { name: "New Chat" }));
    send("Second design"); await screen.findByText("A saved reply");
    fireEvent.click(screen.getByRole("button", { name: "First design" }));
    storage.mockImplementation(() => { throw new Error("Storage full"); });
    askSheCraft.mockResolvedValueOnce({ answer: "First design updated" });
    send("Revise first design"); await screen.findByText("First design updated");
    const history = within(screen.getByRole("complementary", { name: "Conversation history" }));
    expect(within(history.getAllByRole("listitem")[0]).getByRole("button", { name: "First design" })).toBeVisible();
    expect(screen.getByRole("alert")).toHaveTextContent("remain available in this tab");
    expect(log().getByText("First design updated")).toBeVisible();
  } finally { now.mockRestore(); storage.mockRestore(); }
});

test("a long list exposes focused confirmation and deletes the selected active row durably", async () => {
  const conversations = Array.from({ length: 30 }, (_, index) => ({ id: `row-${index}`, sessionId: `thread-${index}`,
    title: `Conversation ${index}`, messages: [], draft: "", failure: null, updatedAt: index }));
  localStorage.setItem(HISTORY_KEY, JSON.stringify({ version: 1, activeId: "row-29", conversations }));
  const view = render(<StrictMode><SheCraftChat /></StrictMode>);
  await userEvent.click(screen.getByRole("button", { name: "Ask SheCraft" }));
  historyAction("Conversation 29", "Delete");
  const confirmation = screen.getByRole("alertdialog");
  expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();
  const list = screen.getByRole("complementary", { name: "Conversation history" }).querySelector("ul");
  expect(list.contains(confirmation)).toBe(false);
  expect(confirmation.tagName).toBe("DIALOG");
  await userEvent.click(screen.getByRole("button", { name: "Delete" }));
  expect(screen.queryByRole("button", { name: "Conversation 29" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Conversation 28" })).toHaveAttribute("aria-current", "page");
  expect(JSON.parse(localStorage.getItem(HISTORY_KEY)).conversations).toHaveLength(29);
  view.unmount(); open();
  expect(screen.queryByRole("button", { name: "Conversation 29" })).not.toBeInTheDocument();
});

test("deleting the only pending chat creates one stable fresh thread and ignores its late reply", async () => {
  let complete;
  askSheCraft.mockImplementationOnce(() => new Promise((resolve) => { complete = resolve; }));
  render(<StrictMode><SheCraftChat /></StrictMode>);
  await userEvent.click(screen.getByRole("button", { name: "Ask SheCraft" }));
  send("Pending design");
  const oldId = askSheCraft.mock.calls[0][3], oldSignal = askSheCraft.mock.calls[0][1];
  historyAction("Pending design", "Delete");
  await userEvent.click(screen.getByRole("button", { name: "Delete" }));
  expect(oldSignal.aborted).toBe(true);
  const saved = JSON.parse(localStorage.getItem(HISTORY_KEY));
  expect(saved.conversations).toHaveLength(1);
  expect(saved.activeId).toBe(saved.conversations[0].id);
  expect(saved.conversations[0].sessionId).not.toBe(oldId);
  expect(screen.queryByRole("status")).not.toBeInTheDocument();
  await act(async () => complete({ answer: "Deleted reply", options: ["Old choice"], design: { id: "old-model", kind: "ring" } }));
  expect(log().queryByText("Deleted reply")).not.toBeInTheDocument();
  expect(screen.queryByTestId("restored-preview")).not.toBeInTheDocument();
  askSheCraft.mockResolvedValueOnce({ answer: "Fresh design reply" }); send("A fresh design");
  await screen.findByText("Fresh design reply");
  expect(askSheCraft.mock.calls[1][3]).toBe(saved.conversations[0].sessionId);
});

test("deleting an inactive row preserves the active pending reply without resurrecting the deleted chat", async () => {
  let complete;
  askSheCraft.mockResolvedValueOnce({ answer: "Saved old reply" })
    .mockImplementationOnce(() => new Promise((resolve) => { complete = resolve; }));
  open(); send("Older design"); await screen.findByText("Saved old reply");
  await userEvent.click(screen.getByRole("button", { name: "New Chat" }));
  send("Active design");
  const signal = askSheCraft.mock.calls[1][1];
  historyAction("Older design", "Delete");
  await userEvent.click(screen.getByRole("button", { name: "Delete" }));
  expect(signal.aborted).toBe(false);
  await act(async () => complete({ answer: "Active reply", options: ["Current option"] }));
  expect(log().getByText("Active reply")).toBeVisible();
  expect(screen.getByRole("button", { name: "Current option" })).toBeVisible();
  expect(JSON.parse(localStorage.getItem(HISTORY_KEY)).conversations).toHaveLength(1);
});

test("switching during a pending request cannot attach its response to another conversation", async () => {
  let complete;
  askSheCraft.mockResolvedValueOnce({ answer: "First reply", options: ["First choice"] })
    .mockImplementationOnce(() => new Promise((resolve) => { complete = resolve; }));
  open(); send("First conversation"); await screen.findByText("First reply");
  await userEvent.click(screen.getByRole("button", { name: "New Chat" }));
  send("Second pending conversation");
  await userEvent.click(screen.getByRole("button", { name: "First conversation" }));
  expect(askSheCraft.mock.calls[1][1].aborted).toBe(true);
  await act(async () => complete({ answer: "Second late reply", options: ["Second choice"] }));
  expect(log().getByText("First reply")).toBeVisible();
  expect(log().queryByText("Second late reply")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "First choice" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Second choice" })).not.toBeInTheDocument();
});

test("sidebar disappears completely when closed and restores without resetting the chat", async () => {
  askSheCraft.mockResolvedValue({ answer: "Keep this reply" });
  open(); send("Sidebar design"); await screen.findByText("Keep this reply");
  const toggle = screen.getByRole("button", { name: "Toggle conversation history" });
  fireEvent.click(toggle);
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("complementary", { name: "Conversation history" })).not.toBeInTheDocument();
  expect(log().getByText("Keep this reply")).toBeVisible();
  fireEvent.click(toggle);
  expect(screen.getByRole("button", { name: "Sidebar design" })).toHaveAttribute("aria-current", "page");
});

test("floating confirmation cancels with Cancel or Escape without changing layout or data", async () => {
  askSheCraft.mockResolvedValue({ answer: "Popup reply" });
  open(); send("Popup design"); await screen.findByText("Popup reply");
  const saved = localStorage.getItem(HISTORY_KEY);
  const panel = screen.getByRole("complementary", { name: "Conversation history" });
  const panelClass = panel.className;
  historyAction("Popup design", "Delete");
  expect(screen.getByText("Delete this conversation?")).toBeVisible();
  expect(panel.contains(screen.getByRole("alertdialog"))).toBe(false);
  expect(panel.className).toBe(panelClass);
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  expect(localStorage.getItem(HISTORY_KEY)).toBe(saved);
  historyAction("Popup design", "Delete");
  fireEvent.keyDown(screen.getByRole("alertdialog"), { key: "Escape" });
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  expect(screen.getByRole("dialog", { name: "Ask SheCraft" })).toBeVisible();
  expect(localStorage.getItem(HISTORY_KEY)).toBe(saved);
});

test("three-dot menu exposes only Rename and Delete and dismisses with Escape", async () => {
  open();
  expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Actions for New conversation" }));
  const menu = screen.getByRole("menu");
  expect(within(menu).getAllByRole("menuitem").map((item) => item.textContent)).toEqual(["Rename", "Delete"]);
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Actions for New conversation" })).toHaveFocus();
});

test("small-screen history uses a dismissible overlay and New Chat closes it", () => {
  const original = window.matchMedia;
  const media = { matches: true, addEventListener: jest.fn(), removeEventListener: jest.fn() };
  window.matchMedia = jest.fn((query) => query.includes("max-width") ? media : { ...media, matches: false });
  try {
    open();
    const toggle = screen.getByRole("button", { name: "Toggle conversation history" });
    expect(screen.queryByRole("complementary", { name: "Conversation history" })).not.toBeInTheDocument();
    fireEvent.click(toggle);
    expect(screen.getByRole("button", { name: "Close conversation history" })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Close conversation history" }));
    expect(screen.queryByRole("complementary", { name: "Conversation history" })).not.toBeInTheDocument();
    fireEvent.click(toggle);
    fireEvent.click(screen.getByRole("button", { name: "New Chat" }));
    expect(screen.queryByRole("complementary", { name: "Conversation history" })).not.toBeInTheDocument();
    fireEvent.click(toggle);
    act(() => { media.matches = false; media.addEventListener.mock.calls[0][1](); });
    expect(screen.queryByRole("button", { name: "Close conversation history" })).not.toBeInTheDocument();
    expect(screen.getByRole("complementary", { name: "Conversation history" })).toBeVisible();
  } finally { window.matchMedia = original; }
});
