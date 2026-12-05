const router = require("express").Router();
const pool = require("../config/db");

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
    const inventory = { metals: metals.map(row => ({ value: row.metal })), ring_gems: [], ring_cuts: [],
      months: [], birth_colors: [], birth_cuts: [], charm_colors: [], charms: [] };
    for (const row of stones) {
      if (row.stoneID.startsWith("B") && row.colorHex) {
        inventory.months.push({ value: row.gem });
        inventory.birth_colors.push({ value: row.color, when: { birth_month: row.gem } });
        inventory.birth_cuts.push({ value: row.cut, when: { birth_month: row.gem, stone_color: row.color } });
      } else if (row.stoneID.startsWith("S")) {
        const stone = row.purity === "lab grown" ? "Lab-grown " + row.color : row.gem;
        inventory.ring_gems.push({ value: stone });
        inventory.ring_cuts.push({ value: row.cut, when: { stone } });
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
