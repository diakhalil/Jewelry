const { test } = require("node:test");
const assert = require("node:assert/strict");
const { assistantPreviewResponse, validationMatchesDesign, citations } = require("../shecraft-backend/src/assistantPreviewResponse");

test("preserves recommendation, citations and actual preview without inventing budget evidence", () => {
  const design = { id: "generated-model" };
  const result = assistantPreviewResponse({ answer: "Preview ready", design, sources: [] }, {
    answer: "Observed catalog recommendation", sources: [{ kind: "database" }],
  });
  assert.equal(result.answer, "Observed catalog recommendation\n\nPreview ready");
  assert.equal(result.design, design);
  assert.equal(result.sources[0].kind, "database");
  assert.equal(result.budgetEvidence.verified, false);
});

test("budget verification requires passed authoritative current pricing evidence", () => {
  const check = { check: "price", status: "passed", computed_total: 1100, currency: "USD" };
  // Mocked proof metadata exercises binding; this is not a live price quote.
  const interpretation = { design: { ring_size: 7, stone_count: 12 }, validation: {
    approved: true, complete_validation: true, request_fingerprint: "current", check_results: [check],
  }, validation_binding: { design: { ring_size: 7, stone_count: 12 }, request_fingerprint: "current" } };
  const combine = () => assistantPreviewResponse({}, interpretation);
  assert.equal(combine().budgetEvidence.verified, false);
  check.evidence = { source: "pricing_service", is_authoritative: true, is_current: true, request_fingerprint: "current" };
  assert.equal(combine().budgetEvidence.verified, true);
  interpretation.design.stone_count = 16;
  assert.equal(combine().budgetEvidence.verified, false);
  assert.equal(combine().validation, null);
  assert.equal(validationMatchesDesign(interpretation), false);
  interpretation.design.stone_count = 12;
  check.evidence.request_fingerprint = "previous";
  assert.equal(combine().budgetEvidence.verified, false);
  check.evidence.request_fingerprint = "current";
  check.evidence.is_current = false;
  assert.equal(combine().budgetEvidence.verified, false);
  check.evidence.is_current = true;
  check.status = "failed";
  assert.equal(combine().budgetEvidence.verified, false);
});

test("RAG and database sources normalize and deduplicate without losing distinct passages", () => {
  const rag = { kind: "text", file_name: "Guide.pdf", page_number: 2, excerpt: "Observed guide passage" };
  const db = { kind: "database", file_name: "Catalog", excerpt: "Observed catalog evidence" };
  const sources = citations([rag, db, { ...rag, label: "OtherLabel" }, { ...db }, { ...rag, excerpt: "Another passage" }]);
  assert.equal(sources.length, 3);
  assert.deepEqual(sources.map((s) => s.title), ["Guide.pdf", "Catalog", "Guide.pdf"]);
  assert.equal(sources[0].page, 2);
  assert.equal(new Set(sources.map((s) => s.reference)).size, 3);
});

test("only actual Blender readiness is emitted once, with the recommendation preserved", () => {
  const result = assistantPreviewResponse({ answer: "Your preview is ready." }, {
    answer: "Observed catalog recommendation. Your yellow gold model is ready to preview in 3D. Your preview is ready.",
  });
  assert.equal(result.answer, "Observed catalog recommendation.\n\nYour preview is ready.");
});

test("withheld approval cannot be presented alongside premature model validation claims", () => {
  const result = assistantPreviewResponse({ answer: "Approval withheld because pricing evidence is missing." }, {
    answer: "Your ring was configured and validated successfully. Observed catalog recommendation.",
    validation: { approved: false, check_results: [] },
  });
  assert.equal(result.answer, "Observed catalog recommendation.\n\nApproval withheld because pricing evidence is missing.");
  assert.equal(result.budgetEvidence.verified, false);
});
