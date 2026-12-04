import { fireEvent, render, screen } from "@testing-library/react";
import ChatbotWidget from "./ChatbotWidget";

test("the standalone guide widget sends its question to the RAG endpoint", async () => {
  const originalFetch = global.fetch;
  const originalScroll = Element.prototype.scrollIntoView;
  global.fetch = jest.fn().mockResolvedValue({
    ok: true, json: async () => ({ answer: "Use a ring sizer.", sources: [] }),
  });
  Element.prototype.scrollIntoView = jest.fn();
  try {
    render(<ChatbotWidget />);
    fireEvent.click(screen.getByRole("button", { name: "Open jewelry assistant" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Your question" }),
      { target: { value: "How do I measure a ring?" } });
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));
    expect(await screen.findByText("Use a ring sizer.")).toBeVisible();
    expect(global.fetch).toHaveBeenCalledWith(expect.stringMatching(/\/api\/chat$/),
      expect.objectContaining({ method: "POST" }));
  } finally {
    global.fetch = originalFetch;
    Element.prototype.scrollIntoView = originalScroll;
  }
});
