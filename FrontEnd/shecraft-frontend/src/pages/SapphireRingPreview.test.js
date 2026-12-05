import { render, screen } from "@testing-library/react";
import { useGLTF } from "@react-three/drei";
import SapphireRingPreview from "./SapphireRingPreview";

jest.mock("react-router-dom", () => ({ useParams: () => ({}), useLocation: () => ({}), Link: ({ children }) => <span>{children}</span> }), { virtual: true });
jest.mock("@react-three/fiber", () => ({ Canvas: ({ children }) => <div>{children}</div> }));
jest.mock("@react-three/drei", () => ({ useGLTF: jest.fn(), Center: ({ children }) => <div>{children}</div>,
  Html: ({ children }) => <div>{children}</div>, OrbitControls: () => null }));
jest.mock("../components/JewelryLighting", () => () => null);
jest.mock("three", () => ({ Box3: class { setFromObject() { return this; } getSize() { return { x: 1, y: 1, z: 1 }; } }, Vector3: class {} }));

test("expired models show recovery guidance and a different restored model can load", () => {
  const error = jest.spyOn(console, "error").mockImplementation(() => {});
  try {
    useGLTF.mockImplementation(() => { throw new Error("404 expired GLB"); });
    const view = render(<SapphireRingPreview embedded previewDesign={{ id: "expired", title: "Saved ring" }} />);
    expect(screen.getByRole("alert")).toHaveTextContent("expired or is unavailable");
    expect(useGLTF).toHaveBeenCalledWith(expect.stringContaining("/models/expired"));
    const clone = jest.fn(() => ({}));
    useGLTF.mockReturnValue({ scene: { clone } });
    view.rerender(<SapphireRingPreview embedded previewDesign={{ id: "fresh", title: "Restored ring" }} />);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Restored ring" })).toBeVisible();
    expect(clone).toHaveBeenCalledWith(true);
  } finally { error.mockRestore(); }
});
