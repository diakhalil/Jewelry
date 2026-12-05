const { isDeepStrictEqual } = require("node:util");
const { formatRagSources, formatDatabaseSources } = require("./citationSources");

function validationMatchesDesign(interpretation) {
  const decision = interpretation.validation;
  const binding = interpretation.validation_binding;
  return Boolean(decision?.approved && decision.complete_validation && binding && interpretation.design
    && binding.request_fingerprint === decision.request_fingerprint
    && isDeepStrictEqual(binding.design, interpretation.design));
}

function citations(sources) {
  const input = Array.isArray(sources) ? sources : [];
  const normalized = input.flatMap((source) => {
    if (typeof source?.title === "string" && typeof source.reference === "string") return [source];
    return source?.kind === "database" ? formatDatabaseSources([source]) : formatRagSources([source]);
  });
  const seen = new Set();
  return normalized.filter((source) => {
    const key = JSON.stringify([source.kind, source.title, source.page, source.excerpt, source.image_id, source.image_url]);
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  }).map((source, index) => ({ ...source, reference: `${source.kind === "database" ? "DB" : source.kind === "image" ? "I" : "T"}${index + 1}` }));
}

function assistantPreviewResponse(preview, interpretation) {
  const answer = typeof interpretation.answer === "string" ? interpretation.answer.trim() : "";
  // Readiness comes from Blender, not from model claims. Preserve factual
  // recommendation sentences while emitting the actual preview status once.
  const recommendation = answer.split(/(?<=[.!?])\s+|\n+/).filter((sentence) =>
    !/\b(?:preview|model)\b.*\b(?:ready|generated|created)\b|\bready\b.*\b(?:preview|3d)\b/i.test(sentence)
    && !(interpretation.validation?.approved === false && /\b(?:validated|approved|configured)\b/i.test(sentence))
  ).join(" ").trim();
  // Never attach another design's approval to this preview. Unapproved
  // diagnostic feedback remains visible even when no design can be rendered.
  const validation = interpretation.validation?.approved && !validationMatchesDesign(interpretation)
    ? null : interpretation.validation ?? null;
  const price = validation?.check_results?.find((check) => check.check === "price");
  const budgetEvidence = {
    verified: validationMatchesDesign(interpretation) && price?.status === "passed"
      && Number.isFinite(price.computed_total) && Boolean(price.currency)
      && price.evidence?.source === "pricing_service" && price.evidence.is_authoritative === true
      && price.evidence.is_current === true
      && price.evidence.request_fingerprint === validation.request_fingerprint,
    check: price ?? null,
  };
  return {
    ...preview,
    answer: [...new Set([recommendation, preview.answer].filter(Boolean))].join("\n\n"),
    recommendation: recommendation || null,
    sources: citations([...(interpretation.sources ?? []), ...(preview.sources ?? [])]),
    validation,
    budgetEvidence,
  };
}

module.exports = { assistantPreviewResponse, validationMatchesDesign, citations };
