const assert = require("node:assert/strict");
const { test } = require("node:test");
const { interview } = require("../shecraft-backend/src/designConversation");

test("legacy conversation parser is disabled and has no scripted responses", () => {
  assert.equal(interview("Make a gold ring"), null);
  assert.equal(interview("Rose gold", "session"), null);
  assert.equal(interview("Generate it", "session"), null);
});
