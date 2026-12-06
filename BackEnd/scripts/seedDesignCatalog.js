// Import the builder configuration once. Runtime catalog reads use MySQL.
const config = require("../../FrontEnd/shecraft-frontend/src/config/jewelryOptions.json");


function builderRules() {
  const rules = [];
  const add = (field, when, settings = {}) => rules.push({ field, when, required: true, ...settings });
  add("jewelry_type", {}, { options: Object.keys(config), delegatable: false });
  for (const [kind, catalog] of Object.entries(config)) {
    const piece = { jewelry_type: [kind] };
    add("metal", piece, { source: "metals" });
    const sizes = catalog.diameters_mm || catalog.lengths_inches;
    if (sizes) {
      const unit = catalog.diameters_mm ? "mm" : "in";
      add("measurement", piece, { unit, options: sizes.map(n => n + " " + unit) });
    }
    add("style", piece, {
      options: catalog.styles,
      delegatable: false,
    });
    // Chain silhouettes are builder settings; individual chain stock is separate.
    if (catalog.lengths_inches) add("chain", piece, { options: ["Cable", "Rope", "Box", "Thin"] });
    if (catalog.lettering_styles) {
      const name = { ...piece, style: ["name"] };
      add("personalization", name, { max_length: 12 });
      add("lettering_style", name, { options: catalog.lettering_styles });
    }
    if (catalog.styles.includes("charm")) {
      const charm = { ...piece, style: ["charm"] };
      if (catalog.charm_shapes) add("earring_shape", charm, { options: catalog.charm_shapes });
      add("charm_color", charm, { source: "charm_colors" });
      add("charm", charm, { source: "charms" });
      add("charm_text", { ...charm, charm_kind: ["letter"] }, { max_length: 10 });
    }
    if (catalog.cuts_for_birthstones) {
      const birth = { ...piece, style: ["birthstone"] };
      if (catalog.birthstone_backings) add("backing", birth, { options: catalog.birthstone_backings });
      add("birth_month", birth, { source: "months" });
      add("stone_color", birth, { source: "birth_colors" });
      add("cut", birth, { source: "birth_cuts", options: catalog.cuts_for_birthstones });
    }
    // Optional per-gem limit on which in-stock colors the assistant offers. Stock rows
    // outside the list stay in MySQL; they are just not offered as builder choices.
    const colorRule = { source: "ring_colors" };
    if (catalog.color_options) colorRule.options_by_stone = catalog.color_options;
    for (const [style, counts] of Object.entries(catalog.stone_counts || {})) {
      const setting = { ...piece, style: [style] };
      const adjustable = counts.length > 1;
      if (adjustable) add("stone_count", setting, { options: counts.map(String) });
      const selection = catalog.stone_selection?.[style] || "shared";
      if (selection === "per_stone" && style === "Aurora Band") {
        const positions = [
          ["stone", "stone_color_1"],
          ["side_stone_1", "stone_color_2"],
          ["side_stone_2", "stone_color_3"],
        ];
        positions.forEach(([gemField, colorField], index) => {
          const condition = adjustable ? { stone_count: counts.filter(n => n > index).map(String) } : {};
          const priorSelections = index === 0 ? {} : Object.fromEntries(
            positions.slice(0, index).flatMap(([previousGem, previousColor]) => [
              [previousGem, ["*"]], [previousColor, ["*"]],
            ]),
          );
          add(gemField, { ...setting, ...condition, ...priorSelections }, { source: "ring_gems" });
          add(colorField, { ...setting, ...condition, ...priorSelections, [gemField]: ["*"] }, colorRule);
        });
      } else if (selection === "per_stone") {
        ["stone", "side_stone_1", "side_stone_2", "side_stone_3"].slice(0, Math.max(...counts)).forEach((field, index) => {
          const condition = adjustable ? { stone_count: counts.filter(n => n > index).map(String) } : {};
          add(field, { ...setting, ...condition }, { source: "ring_gems" });
        });
      } else {
        const condition = adjustable ? { stone_count: counts.filter(n => n > 0).map(String) } : {};
        const gemRule = { source: "ring_gems" };
        if (catalog.gem_options?.[style]) gemRule.options = catalog.gem_options[style];
        add("stone", { ...setting, ...condition }, gemRule);
      }
      // Aurora positions are independent: ask for one database-backed color
      // per selected gem, then offer cuts stocked for all three gem/color pairs.
      // Other gemstone styles retain one shared color selection.
      if (counts.some(n => n > 0)) {
        const cutCondition = adjustable
          ? { stone_count: counts.filter(n => n > 0).map(String) }
          : {};
        if (style !== "Aurora Band") {
          add("color", { ...setting, ...cutCondition }, colorRule);
        }
        add("cut", { ...setting, ...cutCondition }, { source: "ring_cuts", options: catalog.cuts });
      }
    }
    if (catalog.customization?.includes("engraving")) add("personalization", piece, { required: false });
  }
  for (const field of ["budget_min", "budget_max"]) add(field, {}, { required: false, numeric: true });
  for (const field of ["ring_size", "band_width", "setting"]) add(field, { jewelry_type: ["ring"] }, { required: false });
  add("occasion", {}, { required: false });
  add("other", {}, { required: false, review: true });
  return rules;
}

async function seed(pool) {
  const rules = builderRules();
  await pool.execute(`CREATE TABLE IF NOT EXISTS design_catalog_rule (
    rule_key VARCHAR(255) PRIMARY KEY, position INT NOT NULL, definition JSON NOT NULL)`);
  const rows = rules.map((rule, index) => [rule.field + ":" + JSON.stringify(rule.when), index, JSON.stringify(rule)]);
  // Keep rules synchronized with the builder configuration. Preserve manually
  // managed style image URLs when a row already has them.
  await pool.query(`INSERT INTO design_catalog_rule (rule_key, position, definition) VALUES ?
    ON DUPLICATE KEY UPDATE definition = IF(
      VALUES(rule_key) LIKE 'style:%',
      JSON_SET(VALUES(definition), '$.images', COALESCE(
        JSON_EXTRACT(design_catalog_rule.definition, '$.images'),
        JSON_EXTRACT(VALUES(definition), '$.images')
      )),
      VALUES(definition)
    )`, [rows]);
  // Fixed-count styles do not ask customers for a count. Remove legacy rules
  // left by earlier catalog versions (for example, a Solitaire 0/1/2 prompt).
  const fixedCountStyles = Object.entries(config.ring?.stone_counts || {})
    .filter(([, counts]) => counts.length === 1)
    .map(([style]) => style);
  if (fixedCountStyles.length) {
    const [fixedCountRows] = await pool.query(
      "SELECT rule_key FROM design_catalog_rule WHERE JSON_UNQUOTE(JSON_EXTRACT(definition, '$.field')) = 'stone_count' AND JSON_UNQUOTE(JSON_EXTRACT(definition, '$.when.style[0]')) IN (?)",
      [fixedCountStyles],
    );
    if (fixedCountRows.length) {
      await pool.query(
        "DELETE FROM design_catalog_rule WHERE rule_key IN (?)",
        [fixedCountRows.map(({ rule_key }) => rule_key)],
      );
    }
  }
  const activeRuleKeys = new Set(rows.map(([ruleKey]) => ruleKey));
  const [managedRows] = await pool.query(
    "SELECT rule_key FROM design_catalog_rule WHERE JSON_UNQUOTE(JSON_EXTRACT(definition, '$.field')) IN ('stone_count', 'stone', 'side_stone_1', 'side_stone_2', 'side_stone_3', 'color', 'stone_color_1', 'stone_color_2', 'stone_color_3', 'cut')",
  );
  const obsoleteRuleKeys = managedRows.map(row => row.rule_key).filter(ruleKey => !activeRuleKeys.has(ruleKey));
  if (obsoleteRuleKeys.length) {
    await pool.query("DELETE FROM design_catalog_rule WHERE rule_key IN (?)", [obsoleteRuleKeys]);
  }
  console.log("Design catalog initialized.");
}

if (require.main === module) {
  const pool = require("../shecraft-backend/src/config/db");
  seed(pool).catch(error => { console.error(error.message); process.exitCode = 1; }).finally(() => pool.end());
}
module.exports = { builderRules };
