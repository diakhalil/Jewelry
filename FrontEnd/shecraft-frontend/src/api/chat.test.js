import { askSheCraft } from "./chat";

test.each([
  ["The requested components are listed in the catalog. This check covers catalog listings only.", { route: "focused_check_passed", approved: false }],
  ["The requested component quantity is available in inventory. This check covers availability only.", { route: "focused_check_passed", approved: false }],
  ["The selected components are listed in the catalog. I still need an approved component mapping to finish validation.", { route: "incomplete_validation", approved: false }],
])("the chat client displays the final streamed answer unchanged: %s", async (answer, validation) => {
  const originalFetch = global.fetch;
  global.fetch = jest.fn().mockResolvedValue(new Response(
    JSON.stringify({ type: "result", answer, validation, sources: [] }) + "\n",
    { headers: { "Content-Type": "application/x-ndjson" } },
  ));
  try {
    const result = await askSheCraft("Check this design", new AbortController().signal);
    expect(result.answer).toBe(answer);
    expect(result.validation).toEqual(validation);
    expect(result.answer).not.toMatch(/focused check passed|Approval is withheld|MT01|S009|catalog match:/i);
  } finally {
    global.fetch = originalFetch;
  }
});
