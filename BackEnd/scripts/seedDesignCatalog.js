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
    add("style", piece, { options: catalog.styles, delegatable: false });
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
    for (const [style, counts] of Object.entries(catalog.stone_counts || {})) {
      const setting = { ...piece, style: [style] };
      const adjustable = counts.length > 1;
      if (adjustable) add("stone_count", setting, { options: counts.map(String) });
      ["stone", "side_stone_1", "side_stone_2"].slice(0, Math.max(...counts)).forEach((field, index) => {
        const condition = adjustable ? { stone_count: counts.filter(n => n > index).map(String) } : {};
        add(field, { ...setting, ...condition }, { source: "ring_gems" });
      });
      if (adjustable) add("cut", { ...setting, stone_count: counts.filter(n => n > 0).map(String) },
        { source: "ring_cuts", options: catalog.cuts });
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
  // Preserve catalog edits made in Workbench when the setup command is rerun.
  await pool.query("INSERT INTO design_catalog_rule (rule_key, position, definition) VALUES ? ON DUPLICATE KEY UPDATE rule_key = design_catalog_rule.rule_key", [rows]);
  console.log("Design catalog initialized.");
}

if (require.main === module) {
  const pool = require("../shecraft-backend/src/config/db");
  seed(pool).catch(error => { console.error(error.message); process.exitCode = 1; }).finally(() => pool.end());
}
module.exports = { builderRules };
