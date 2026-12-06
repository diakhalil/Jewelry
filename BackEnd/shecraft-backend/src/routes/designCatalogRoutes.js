const router = require("express").Router();
const pool = require("../config/db");

const VISUAL_FIELDS = new Set(["style", "stone", "side_stone_1", "side_stone_2", "side_stone_3", "cut", "stone_color", "color"]);

function stoneVisual(row) {
  return { imageUrl: row.photoURL || null, imagePosition: null };
}

router.get("/visual-options", async (req, res, next) => {
  const field = String(req.query.field || "").trim();
  const labels = (Array.isArray(req.query.option) ? req.query.option : [req.query.option])
    .filter(value => typeof value === "string" && value.trim())
    .map(value => value.trim())
    .slice(0, 60);
  if (!VISUAL_FIELDS.has(field)) {
    return res.status(400).json({ message: "A supported visual option field is required." });
  }
  if (!labels.length) return res.json({ options: [] });
  if ((field === "color" || field === "cut") && !String(req.query.gem || "").trim()) {
    return res.json({ options: [] });
  }
  const styleContext = String(req.query.style || "").trim();
  const auroraCut = field === "cut" && styleContext.toLocaleLowerCase() === "aurora band";
  if (field === "cut" && !auroraCut && !String(req.query.color || "").trim()) {
    return res.json({ options: [] });
  }

  try {
    if (field === "style") {
      const jewelryType = String(req.query.type || "").trim().toLocaleLowerCase();
      const [rules] = await pool.query(
        "SELECT definition FROM design_catalog_rule WHERE rule_key LIKE 'style:%' ORDER BY position",
      );
      const wanted = new Set(labels.map(value => value.toLocaleLowerCase()));
      const options = rules.flatMap(({ definition }) => {
        const rule = typeof definition === "string" ? JSON.parse(definition) : definition;
        if (jewelryType && !(rule.when?.jewelry_type || []).some(value => value.toLocaleLowerCase() === jewelryType)) return [];
        return (rule.options || []).filter(label => wanted.has(label.toLocaleLowerCase())).map(label => ({
          label,
          imageUrl: rule.images?.[label] || null,
        }));
      });
      return res.json({ options });
    }

    const sourcePrefix = field === "stone_color" ? "B" : "S";
    const gemContext = String(req.query.gem || "").trim();
    const colorContext = String(req.query.color || "").trim();
    const [rows] = await pool.query(
      `SELECT stoneID, gem, color, purity, cut, colorHex, photoURL
       FROM stone
       WHERE qty > 0 AND stoneID LIKE ?
         AND (? = '' OR gem = ?)
         AND (? = '' OR color = ?)
       ORDER BY stoneID`,
      [`${sourcePrefix}%`, ["color", "cut"].includes(field) ? gemContext : "",
        ["color", "cut"].includes(field) ? gemContext : "",
        field === "cut" && !auroraCut ? colorContext : "", field === "cut" && !auroraCut ? colorContext : ""],
    );
    const wanted = new Set(labels.map(value => value.toLocaleLowerCase()));
    const monthContext = String(req.query.month || "").trim();
    const unique = new Map();

    for (const row of rows) {
      if (field === "stone_color" && monthContext && row.gem.toLocaleLowerCase() !== monthContext.toLocaleLowerCase()) continue;

      const label = field === "stone" || field === "side_stone_1" || field === "side_stone_2" || field === "side_stone_3"
        ? row.gem
        : field === "cut" ? row.cut : row.color;
      if (!wanted.has(label.toLocaleLowerCase())) continue;
      const key = label.toLocaleLowerCase();
      if (unique.has(key)) continue;
      const visual = stoneVisual(row);
      unique.set(key, {
        label,
        displayLabel: label,
        selection: label,
        gem: row.gem,
        color: row.color,
        purity: row.purity,
        cut: row.cut,
        colorHex: row.colorHex,
        ...visual,
      });
    }
    res.json({ options: [...unique.values()] });
  } catch (error) {
    next(error);
  }
});

// Expose only the catalog attributes used to configure a piece. Context attached to
// a row limits where its option is valid (for example a cut for one month/color).
router.get("/", async (_req, res, next) => {
  try {
    const [[rules], [metals], [stones], [charms]] = await Promise.all([
      pool.query("SELECT definition FROM design_catalog_rule ORDER BY position, rule_key"),
      pool.query("SELECT DISTINCT metal FROM material ORDER BY metal"),
      pool.query("SELECT stoneID, gem, color, cut, purity, colorHex FROM stone WHERE qty > 0 ORDER BY stoneID"),
      pool.query("SELECT charmID, design, color FROM charm WHERE qty > 0 ORDER BY charmID"),
    ]);
    if (!rules.length) return res.status(503).json({ error: "Design catalog needs initialization" });
    const inventory = { metals: metals.map(row => ({ value: row.metal })), ring_gems: [], ring_cuts: [], ring_colors: [],
      months: [], birth_colors: [], birth_cuts: [], charm_colors: [], charms: [] };
    for (const row of stones) {
      if (row.stoneID.startsWith("B") && row.colorHex) {
        inventory.months.push({ value: row.gem });
        inventory.birth_colors.push({ value: row.color, when: { birth_month: row.gem } });
        inventory.birth_cuts.push({ value: row.cut, when: { birth_month: row.gem, stone_color: row.color } });
      } else if (row.stoneID.startsWith("S")) {
        const stone = row.gem;
        inventory.ring_gems.push({ value: stone });
        inventory.ring_colors.push({ value: row.color, when: { stone } });
        inventory.ring_cuts.push({ value: row.cut, when: { stone, color: row.color } });
      }
    }
    for (const row of charms) {
      const color = row.color === "RoseGold" ? "Rose Gold" : row.color;
      inventory.charm_colors.push({ value: color });
      inventory.charms.push({ value: row.design + " · " + row.charmID, when: { charm_color: color },
        attributes: { charm_kind: row.design.split(" ")[0] } });
    }
    res.json({ rules: rules.map(row => row.definition), inventory });
  } catch (error) {
    next(error);
  }
});

module.exports = router;
