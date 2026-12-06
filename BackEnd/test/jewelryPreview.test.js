const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const { once } = require("node:events");
const { test } = require("node:test");
const express = require("express");
const { detectDesign, generatePreview, previewModel } = require("../shecraft-backend/src/jewelryPreview");

test("design interpretation is not implemented as a keyword parser", () => {
  assert.equal(detectDesign("Generate a rose gold emerald ring"), null);
  assert.equal(detectDesign("How do I measure my ring size?"), null);
});

test("HTTP validation, streamed errors, preview expiry, and unavailable RAG", async () => {
  const previousRagUrl = process.env.RAG_API_URL;
  const previousAgentUrl = process.env.THREE_D_AGENT_URL;
  process.env.RAG_API_URL = "http://127.0.0.1:1";
  process.env.THREE_D_AGENT_URL = "http://127.0.0.1:1";
  const app = express();
  app.use(express.json());
  app.use("/api/chat", require("../shecraft-backend/src/routes/chatRoutes"));
  const server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  const base = "http://127.0.0.1:" + server.address().port + "/api/chat";
  const post = (body, stream = false) => fetch(base, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: stream ? "application/x-ndjson" : "application/json" },
    body: JSON.stringify(body),
  });
  try {
    for (const question of [undefined, null, 42, "", "   ", "a".repeat(1001)]) {
      const response = await post({ question });
      assert.equal(response.status, 400);
      assert.match((await response.json()).requestId, /^[a-f0-9-]{36}$/);
    }
    const unavailable = await post({ question: "Make a platinum ring" });
    assert.equal(unavailable.status, 503);
    assert.equal((await fetch(base + "/models/" + randomUUID())).status, 404);
    assert.equal((await fetch(base + "/models/invalid")).status, 404);
    assert.equal((await fetch(base + "/health")).status, 503);
    assert.equal((await post({ question: "How should I clean silver?" })).status, 503);
  } finally {
    server.close();
    server.closeAllConnections();
    await require("../shecraft-backend/src/config/db").end();
    if (previousRagUrl === undefined) delete process.env.RAG_API_URL;
    else process.env.RAG_API_URL = previousRagUrl;
    if (previousAgentUrl === undefined) delete process.env.THREE_D_AGENT_URL;
    else process.env.THREE_D_AGENT_URL = previousAgentUrl;
  }
});

test("missing Blender and cancellation return worker slots for retries", async () => {
  const old = process.env.BLENDER_PATH;
  process.env.BLENDER_PATH = "__shecraft_missing_blender__";
  const options = { signal: new AbortController().signal, log: () => {}, progress: () => {} };
  const validDesign = {
    kind: "ring", style: "solitaire", metal: "gold", gem: "sapphire",
    gemstone_shape: "round", gemstone_size_mm: 5.3,
    band_width_mm: 2, band_thickness_mm: 2.5, prong_count: 4,
    count: 1, size: 7, diameter: 60,
  };
  try {
    await assert.rejects(generatePreview(randomUUID(), { ...validDesign, metal: undefined }, options), {
      code: "UNSUPPORTED_DESIGN",
    });
    await assert.rejects(generatePreview(randomUUID(), { ...validDesign, size: undefined }, options), {
      code: "UNSUPPORTED_DESIGN",
    });
    for (let i = 0; i < 3; i++) {
      await assert.rejects(generatePreview(randomUUID(), validDesign, options), { code: "ENOENT" });
    }
    const controller = new AbortController();
    controller.abort();
    await assert.rejects(generatePreview(randomUUID(), validDesign, {
      ...options, signal: controller.signal,
    }), { name: "AbortError" });
    assert.equal(previewModel(randomUUID()), null);
  } finally {
    if (old === undefined) delete process.env.BLENDER_PATH;
    else process.env.BLENDER_PATH = old;
  }
});
