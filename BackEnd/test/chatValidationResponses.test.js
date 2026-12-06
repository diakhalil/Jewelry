const { test } = require("node:test");
const assert = require("node:assert/strict");
const { once } = require("node:events");
const express = require("express");

test("streamed website responses preserve safe focused and complete validation wording", async () => {
  const stone = require("../shecraft-backend/src/models/stoneModel");
  const material = require("../shecraft-backend/src/models/materialModel");
  const originalStone = stone.getAvailableStones;
  const originalMaterial = material.getAllMaterials;
  const originalFetch = global.fetch;
  const originalAgentUrl = process.env.THREE_D_AGENT_URL;
  process.env.THREE_D_AGENT_URL = "http://validation-response-test.invalid";
  stone.getAvailableStones = async () => [];
  material.getAllMaterials = async () => [];
  const scenarios = [
    {
      question: "I want a ruby ring. Is the stone listed?",
      data: { route: "requirements", answer: "The requested components are listed in the catalog. This check covers catalog listings only.", validation: { route: "focused_check_passed", approved: false } },
      expected: "The requested components are listed in the catalog. This check covers catalog listings only.",
    },
    {
      question: "Check inventory for one round ruby.",
      data: { route: "clarification", clarification: "The requested component quantity is available in inventory. This check covers availability only.", validation: { route: "focused_check_passed", approved: false } },
      expected: "The requested component quantity is available in inventory. This check covers availability only.",
    },
    {
      question: "Validate the complete custom ring design.",
      data: { route: "clarification", clarification: "The selected components are listed in the catalog. I still need a render-ready configuration, an approved component mapping, and a complete design and currency to finish the remaining checks.", validation: { route: "incomplete_validation", approved: false } },
      expected: "The selected components are listed in the catalog. I still need a render-ready configuration, an approved component mapping, and a complete design and currency to finish the remaining checks.",
    },
  ];
  const route = require.resolve("../shecraft-backend/src/routes/chatRoutes");
  delete require.cache[route];
  const app = express();
  app.use(express.json());
  app.use("/api/chat", require(route));
  const server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  const base = `http://127.0.0.1:${server.address().port}/api/chat`;
  const results = [];
  global.fetch = async (url, options) => {
    if (!String(url).startsWith("http://validation-response-test.invalid")) return originalFetch(url, options);
    const body = JSON.parse(options.body);
    const index = scenarios.findIndex((scenario) => scenario.question === body.question);
    const data = scenarios[index]?.data;
    return new Response(JSON.stringify({ type: "result", data }) + "\n", {
      headers: { "Content-Type": "application/x-ndjson" },
    });
  };
  try {
    for (const scenario of scenarios) {
      const response = await originalFetch(base, {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/x-ndjson" },
        body: JSON.stringify({ question: scenario.question }),
      });
      assert.equal(response.status, 200);
      const events = (await response.text()).trim().split("\n").map((line) => JSON.parse(line));
      const result = events.find((event) => event.type === "result");
      assert.ok(result, "website stream returns its final result event");
      assert.equal(result.answer, scenario.expected);
      assert.equal(result.validation.approved, false);
      assert.doesNotMatch(result.answer, /focused check passed|Approval is withheld|MT01|S009|catalog match:/i);
      results.push(result);
    }
  } finally {
    stone.getAvailableStones = originalStone;
    material.getAllMaterials = originalMaterial;
    global.fetch = originalFetch;
    if (originalAgentUrl === undefined) delete process.env.THREE_D_AGENT_URL;
    else process.env.THREE_D_AGENT_URL = originalAgentUrl;
    server.closeAllConnections();
    await new Promise((resolve) => server.close(resolve));
    delete require.cache[route];
  }
  assert.equal(results.length, 3);
});
