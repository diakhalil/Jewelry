function formatRagSources(sources) {
  if (!Array.isArray(sources)) return [];
  return sources.flatMap((source, index) => {
    if (typeof source?.file_name !== "string") return [];
    const kind = source.kind === "image" ? "image" : "text";
    return [{
      reference: source.label ?? `${kind === "image" ? "I" : "T"}${index + 1}`,
      title: source.file_name,
      page: source.page_number ?? null,
      excerpt: source.excerpt ?? source.text ?? "",
      kind,
      image_id: source.image_id ?? null,
      image_url: source.image_url ?? null,
      score: source.score ?? null,
    }];
  });
}

function formatDatabaseSources(sources) {
  if (!Array.isArray(sources)) return [];
  return sources.flatMap((source, index) => {
    if (source?.kind !== "database") return [];
    return [{
      reference: source.label ?? `DB${index + 1}`,
      title: source.file_name ?? "Jewelry database",
      page: null,
      excerpt: source.excerpt ?? "Live database query",
      kind: "database",
    }];
  });
}

module.exports = { formatRagSources, formatDatabaseSources };
