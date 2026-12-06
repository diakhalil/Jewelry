const { test } = require("node:test");
const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const { once } = require("node:events");
const express = require("express");

test("separate browser conversation IDs reach separate Python threads and restore only their own state", async () => {
  const stone = require("../shecraft-backend/src/models/stoneModel");
  const material = require("../shecraft-backend/src/models/materialModel");
  const originals = [stone.getAvailableStones, material.getAllMaterials, global.fetch, process.env.THREE_D_AGENT_URL];
  stone.getAvailableStones = async () => [];
  material.getAllMaterials = async () => [];
  process.env.THREE_D_AGENT_URL = "http://python-isolation.invalid";
  const seen = [];
  global.fetch = async (url, options) => {
    if (!String(url).startsWith("http://python-isolation.invalid")) return originals[2](url, options);
    const body = JSON.parse(options.body);
    seen.push(body);
    const interpretation = { route: "requirements", answer: "Observed specialist reply",
      requirements_brief: { preferences: [{ field: "metal", value: body.question, intent: "required" }] }, trace: [] };
    return new Response(JSON.stringify({ type: "result", data: interpretation }) + "\n", {
      headers: { "Content-Type": "application/x-ndjson" },
    });
  };
  const route = require.resolve("../shecraft-backend/src/routes/chatRoutes");
  delete require.cache[route];
  const app = express(); app.use(express.json()); app.use("/api/chat", require(route));
  const server = app.listen(0, "127.0.0.1"); await once(server, "listening");
  const post = async (conversationId, question) => {
    const response = await originals[2](`http://127.0.0.1:${server.address().port}/api/chat`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ conversationId, question }),
    });
    assert.equal(response.status, 200); return response.json();
  };
  try {
    const a = randomUUID(), b = randomUUID();
    assert.equal((await post(a, "rose gold")).conversationId, a);
    assert.equal((await post(b, "silver")).conversationId, b);
    await post(a, "continue first design");
    assert.deepEqual(seen.map((body) => body.thread_id), [a, b, a]);
    assert.equal(seen[1].current_design, null);
    assert.equal(seen[1].requirements_brief, null);
    assert.deepEqual(seen[1].conversation_history, []);
    assert.equal(seen[2].requirements_brief.preferences[0].value, "rose gold");
    assert.equal(seen[2].conversation_history.length, 2);
    assert.ok(!seen[2].conversation_history.some((message) => message.content === "silver"));
  } finally {
    stone.getAvailableStones = originals[0]; material.getAllMaterials = originals[1]; global.fetch = originals[2];
    if (originals[3] === undefined) delete process.env.THREE_D_AGENT_URL; else process.env.THREE_D_AGENT_URL = originals[3];
    server.closeAllConnections(); await new Promise((resolve) => server.close(resolve));
    delete require.cache[route];
  }
});
