import { act, render, screen, waitFor } from "@testing-library/react";
import { useGLTF } from "@react-three/drei";
import { useLocation } from "react-router-dom";
import SapphireRingPreview from "./SapphireRingPreview";

jest.mock("react-router-dom", () => ({ useParams: () => ({}), useLocation: jest.fn(), Link: ({ children }) => <span>{children}</span> }), { virtual: true });
jest.mock("@react-three/fiber", () => ({ Canvas: ({ children }) => <div>{children}</div> }));
jest.mock("@react-three/drei", () => ({ useGLTF: jest.fn(), Center: ({ children }) => <div>{children}</div>,
  Html: ({ children }) => <div>{children}</div>, OrbitControls: () => null }));
jest.mock("../components/JewelryLighting", () => () => null);
jest.mock("three", () => ({ Box3: class { setFromObject() { return this; } getSize() { return { x: 1, y: 1, z: 1 }; } }, Vector3: class {} }));

const originalFetch = global.fetch;
beforeEach(() => {
  useLocation.mockReturnValue({});
  global.fetch = jest.fn();
  URL.createObjectURL = jest.fn(() => "blob:loaded-preview");
  URL.revokeObjectURL = jest.fn();
  useGLTF.mockReset();
});
afterEach(() => { global.fetch = originalFetch; });

test("expired GLBs show guidance without reaching the throwing 3D loader", async () => {
  global.fetch.mockResolvedValue({ ok: false, status: 404 });
  const error = jest.spyOn(console, "error").mockImplementation(() => {});
  try {
    render(<SapphireRingPreview embedded previewDesign={{ id: "expired", title: "Saved ring" }} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("expired or is unavailable");
    expect(global.fetch).toHaveBeenCalledWith(expect.stringContaining("/models/expired"), expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(useGLTF).not.toHaveBeenCalled();
    expect(error).not.toHaveBeenCalled();
  } finally { error.mockRestore(); }
});

test("a fresh model loads after expiry and releases its object URL on close", async () => {
  const error = jest.spyOn(console, "error").mockImplementation(() => {});
  try {
    useLocation.mockReturnValue({ state: { title: "Unrelated ring" } });
    global.fetch.mockResolvedValueOnce({ ok: false, status: 404 });
    const view = render(<SapphireRingPreview embedded previewDesign={{ id: "expired" }} />);
    await screen.findByRole("alert");
    expect(screen.getByRole("heading", { name: "Your 3D jewelry design" })).toBeVisible();
    const blob = new Blob(["test GLB"]);
    global.fetch.mockResolvedValueOnce({ ok: true, blob: async () => blob });
    const clone = jest.fn(() => ({}));
    useGLTF.mockReturnValue({ scene: { clone } });
    view.rerender(<SapphireRingPreview embedded previewDesign={{ id: "fresh", title: "Restored ring" }} />);
    await waitFor(() => expect(clone).toHaveBeenCalledWith(true));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Restored ring" })).toBeVisible();
    expect(useGLTF).toHaveBeenCalledWith("blob:loaded-preview");
    expect(URL.createObjectURL).toHaveBeenCalledWith(blob);
    view.unmount();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:loaded-preview");
  } finally { error.mockRestore(); }
});

test("late missing-model responses cannot replace another preview", async () => {
  const error = jest.spyOn(console, "error").mockImplementation(() => {});
  try {
    let finish;
    global.fetch.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }))
      .mockResolvedValueOnce({ ok: true, blob: async () => new Blob(["test GLB"]) });
    useGLTF.mockReturnValue({ scene: { clone: () => ({}) } });
    const view = render(<SapphireRingPreview embedded previewDesign={{ id: "old" }} />);
    const signal = global.fetch.mock.calls[0][1].signal;
    view.rerender(<SapphireRingPreview embedded previewDesign={{ id: "new" }} />);
    expect(signal.aborted).toBe(true);
    await waitFor(() => expect(useGLTF).toHaveBeenCalled());
    await act(async () => finish({ ok: false, status: 404 }));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  } finally { error.mockRestore(); }
});
