// src/models/accessoryInstanceModel.js
const pool = require("../config/db");

// --- helpers: ID generators (A001, R001, N001, B001, E001) ---
async function nextId(conn, table, idCol, prefix, pad = 3) {
  const [rows] = await conn.query(
    `SELECT ${idCol} AS id FROM ${table} WHERE ${idCol} LIKE ? ORDER BY ${idCol} DESC LIMIT 1`,
    [`${prefix}%`]
  );

  const last = rows.length ? rows[0].id : null;
  const lastNum = last ? parseInt(String(last).slice(prefix.length), 10) : 0;
  const nextNum = lastNum + 1;

  return `${prefix}${String(nextNum).padStart(pad, "0")}`;
}

function badRequest(msg) {
  const e = new Error(msg);
  e.status = 400;
  return e;
}

function norm(s) {
  return String(s || "").trim().toLowerCase();
}

/**
 * âœ… Fixed-price rules (ignores metal/material price for these cases)
 * You said:
 * - necklace + style "name" => 40
 * - ring style tennis => 70, aurora => 90, celeste => 80
 * - bracelet style "name bracelet" => 35
 * - earring style hoop square => 20, hoop round => 20, dangling => 45
 */
function getBasePrice(type, product = {}) {
  const t = norm(type);
  const style = norm(product?.style);

  // necklace
  if (t === "necklace" && style === "name") return 40;

  // ring
  if (t === "ring") {
    if (style === "tennis") return 70;
    if (style === "aurora") return 90;
    if (style === "celeste") return 80;
  }

  // bracelet
  if (t === "bracelet" && style === "name bracelet") return 35;

  // earring
  if (t === "earring") {
    if (style === "hoop square") return 20;
    if (style === "hoop round") return 20;
    if (style === "dangling") return 45;
  }

  return 0; // not a fixed-price product
}

async function reserveAndDecrementCharms(conn, charms) {
  if (!Array.isArray(charms) || charms.length === 0) return;

  const req = new Map();
  for (const it of charms) {
    if (!it?.charmID) continue;
    const q = it.quantity == null ? 1 : Number(it.quantity);
    if (!Number.isFinite(q) || q <= 0) continue;
    req.set(it.charmID, (req.get(it.charmID) || 0) + q);
  }

  const ids = [...req.keys()];
  if (ids.length === 0) return;

  const placeholders = ids.map(() => "?").join(",");

  const [rows] = await conn.query(
    `SELECT charmID, qty FROM charm WHERE charmID IN (${placeholders}) FOR UPDATE`,
    ids
  );

  if (rows.length !== ids.length) throw badRequest("One or more charmIDs do not exist");

  const stock = new Map(rows.map((r) => [r.charmID, Number(r.qty)]));
  for (const [id, needed] of req.entries()) {
    const available = stock.get(id) ?? 0;
    if (available < needed) {
      throw badRequest(`Charm ${id} out of stock (need ${needed}, have ${available})`);
    }
  }

  for (const [id, needed] of req.entries()) {
    await conn.query(`UPDATE charm SET qty = qty - ? WHERE charmID = ?`, [needed, id]);
  }
}

async function reserveAndDecrementStones(conn, stones) {
  if (!Array.isArray(stones) || stones.length === 0) return;

  const req = new Map();
  for (const it of stones) {
    if (!it?.stoneID) continue;
    const q = it.quantity == null ? 1 : Number(it.quantity);
    if (!Number.isFinite(q) || q <= 0) continue;
    req.set(it.stoneID, (req.get(it.stoneID) || 0) + q);
  }

  const ids = [...req.keys()];
  if (ids.length === 0) return;

  const placeholders = ids.map(() => "?").join(",");

  const [rows] = await conn.query(
    `SELECT stoneID, qty FROM stone WHERE stoneID IN (${placeholders}) FOR UPDATE`,
    ids
  );

  if (rows.length !== ids.length) throw badRequest("One or more stoneIDs do not exist");

  const stock = new Map(rows.map((r) => [r.stoneID, Number(r.qty)]));
  for (const [id, needed] of req.entries()) {
    const available = stock.get(id) ?? 0;
    if (available < needed) {
      throw badRequest(`Stone ${id} out of stock (need ${needed}, have ${available})`);
    }
  }

  for (const [id, needed] of req.entries()) {
    await conn.query(`UPDATE stone SET qty = qty - ? WHERE stoneID = ?`, [needed, id]);
  }
}

function normalizeDesignComponents({ charms = [], stones = [] } = {}, { requireExplicitQuantities = false } = {}) {
  function normalize(items, idKey, label) {
    if (!Array.isArray(items)) { if (requireExplicitQuantities) throw badRequest(label + " must be an array of confirmed selections"); return []; }
    const totals = new Map();
    for (const item of items) {
      const id = item?.[idKey];
      if (requireExplicitQuantities && (!item || typeof item !== "object" || Array.isArray(item) || typeof id !== "string" || !id.trim() || id !== id.trim())) throw badRequest(label + " selections require an exact component ID");
      if (requireExplicitQuantities && (!Number.isSafeInteger(item.quantity) || item.quantity <= 0)) throw badRequest(label + " selections require an explicitly confirmed positive whole-number quantity");
      if (!requireExplicitQuantities && !id) continue;
      const q = requireExplicitQuantities ? item.quantity : (item.quantity == null ? 1 : Number(item.quantity));
      if (!Number.isFinite(q) || q <= 0) { if (requireExplicitQuantities) throw badRequest(label + " quantity is invalid"); continue; }
      const total = (totals.get(id) || 0) + q;
      if (requireExplicitQuantities && !Number.isSafeInteger(total)) throw badRequest(label + " quantity total is invalid");
      totals.set(id, total);
    }
    return [...totals.entries()].map(([id, requestedQuantity]) => ({ [idKey]: id, requestedQuantity, storedQuantity: Math.max(1, Math.trunc(requestedQuantity)) }));
  }
  return { charms: normalize(charms, "charmID", "Charm"), stones: normalize(stones, "stoneID", "Stone") };
}

/** Shared calculation using the existing base-price policy and live database prices. */
async function calculateDesignPrice(conn, design = {}, normalized = null, { requireExplicitQuantities = false } = {}) {
  const { type, materialID, product = {}, charms = [], stones = [] } = design;
  if (!["ring", "necklace", "bracelet", "earring"].includes(type)) throw badRequest("Unsupported accessory type");
  if (typeof materialID !== "string" || !materialID.trim() || materialID !== materialID.trim()) throw badRequest("An explicitly selected materialID is required");
  const components = normalized || normalizeDesignComponents({ charms, stones }, { requireExplicitQuantities });
  const basePrice = getBasePrice(type, product), materialIncluded = basePrice <= 0;
  const [[material]] = await conn.query("SELECT materialID, price FROM material WHERE materialID = ?", [materialID]);
  if (!material) throw badRequest("Selected materialID does not exist");
  const checkedPrice = (value, label) => { const n = Number(value); if (!Number.isFinite(n) || n < 0) throw badRequest("Invalid database price for " + label); return n; };
  async function prices(table, idCol, entries) {
    if (!entries.length) return new Map();
    const ids = entries.map((x) => x[idCol]), marks = ids.map(() => "?").join(",");
    const [rows] = await conn.query("SELECT " + idCol + ", price FROM " + table + " WHERE " + idCol + " IN (" + marks + ")", ids);
    if (rows.length !== ids.length) throw badRequest("One or more selected components do not exist");
    return new Map(rows.map((row) => [row[idCol], checkedPrice(row.price, table)]));
  }
  const cp=await prices("charm","charmID",components.charms), sp=await prices("stone","stoneID",components.stones), cents=(n)=>Math.round(n*100);
  const charmLines=components.charms.map(({charmID,storedQuantity})=>{const unitPrice=cp.get(charmID);return {charmID,quantity:storedQuantity,unitPrice,lineTotal:cents(unitPrice*storedQuantity)/100};});
  const stoneLines=components.stones.map(({stoneID,storedQuantity})=>{const unitPrice=sp.get(stoneID);return {stoneID,quantity:storedQuantity,unitPrice,lineTotal:cents(unitPrice*storedQuantity)/100};});
  const charmTotal=charmLines.reduce((sum,x)=>sum+cents(x.lineTotal),0), stoneTotal=stoneLines.reduce((sum,x)=>sum+cents(x.lineTotal),0);
  const materialPrice=checkedPrice(material.price,"material"), materialCost=materialIncluded?materialPrice:0;
  return { totalPrice:(cents(basePrice)+cents(materialCost)+charmTotal+stoneTotal)/100, breakdown:{basePrice,material:{materialID,unitPrice:materialPrice,included:materialIncluded,lineTotal:materialCost},charms:charmLines,charmsTotal:charmTotal/100,stones:stoneLines,stonesTotal:stoneTotal/100} };
}

async function previewAccessoryPrice(design) {
  const currency = String(process.env.SHECRAFT_PRICE_CURRENCY || "").trim().toUpperCase();
  if (!/^[A-Z]{3}$/.test(currency)) {
    const error = new Error("Accessory price currency is not configured.");
    error.status = 503;
    throw error;
  }
  const conn=await pool.getConnection(); let began=false;
  try { await conn.beginTransaction(); began=true; const quote=await calculateDesignPrice(conn,design,null,{requireExplicitQuantities:true}); await conn.commit(); began=false; return { ...quote, currency }; }
  catch(err) { if(began) await conn.rollback(); throw err; }
  finally { conn.release(); }
}

async function upsertOrnaments(conn, accessoryID, charms) {
  if (!Array.isArray(charms) || charms.length === 0) return;

  const map = new Map();
  for (const it of charms) {
    if (!it?.charmID) continue;
    const q = it.quantity == null ? 1 : Number(it.quantity);
    if (!Number.isFinite(q) || q <= 0) continue;
    map.set(it.charmID, (map.get(it.charmID) || 0) + q);
  }

  const entries = [...map.entries()];
  if (entries.length === 0) return;

  const rows = entries.map(([charmID, quantity]) => [
    accessoryID,
    charmID,
    Math.max(1, Math.trunc(quantity)),
  ]);

  const placeholders = rows.map(() => "(?,?,?)").join(", ");
  const flat = rows.flat();

  await conn.query(
    `
    INSERT INTO ornaments (accessoryID, charmID, quantity)
    VALUES ${placeholders}
    ON DUPLICATE KEY UPDATE quantity = VALUES(quantity)
    `,
    flat
  );
}

async function upsertGems(conn, accessoryID, stones) {
  if (!Array.isArray(stones) || stones.length === 0) return;

  const map = new Map();
  for (const it of stones) {
    if (!it?.stoneID) continue;
    const q = it.quantity == null ? 1 : Number(it.quantity);
    if (!Number.isFinite(q) || q <= 0) continue;
    map.set(it.stoneID, (map.get(it.stoneID) || 0) + q);
  }

  const entries = [...map.entries()];
  if (entries.length === 0) return;

  const rows = entries.map(([stoneID, quantity]) => [
    accessoryID,
    stoneID,
    Math.max(1, Math.trunc(quantity)),
  ]);

  const placeholders = rows.map(() => "(?,?,?)").join(", ");
  const flat = rows.flat();

  await conn.query(
    `
    INSERT INTO gems (accessoryID, stoneID, quantity)
    VALUES ${placeholders}
    ON DUPLICATE KEY UPDATE quantity = VALUES(quantity)
    `,
    flat
  );
}

// --- main transactional creator ---
async function createAccessoryInstance({
  type, // "ring" | "necklace" | "bracelet" | "earring"
  materialID, // âœ… MUST be provided by controller
  nbOfCharms = 0,
  nbOfStones = 0,
  product,
  charms = [],
  stones = [],
}) {
  const conn = await pool.getConnection();
  try {
    await conn.beginTransaction();

    if (!materialID) throw badRequest("materialID is required");

    // 1) create accessoryID
    const accessoryID = await nextId(conn, "accessory", "accessoryID", "X", 3);

    // 2) insert accessory
    await conn.query(
      `INSERT INTO accessory (accessoryID, price, materialID, status)
       VALUES (?, 0, ?, 'reserved')`,
      [accessoryID, materialID]
    );

    // 3) insert child row based on type
    if (type === "ring") {
      const ringID = await nextId(conn, "ring", "ringID", "R", 3);
      const { bandType, diameter, style } = product || {};
      await conn.query(
        `INSERT INTO ring (ringID, bandType, diameter, accessoryID) VALUES (?, ?, ?, ?)`,
        [ringID, bandType, diameter, accessoryID]
      );
    } else if (type === "necklace") {
      const necklaceID = await nextId(conn, "necklace", "necklaceID", "N", 3);
      const { chain, style, length } = product || {};
      await conn.query(
        `INSERT INTO necklace (necklaceID, chain, style, length, accessoryID) VALUES (?, ?, ?, ?, ?)`,
        [necklaceID, chain, style, length, accessoryID]
      );
    } else if (type === "bracelet") {
      const braceletID = await nextId(conn, "bracelet", "braceletID", "B", 3);
      const { chain, style, length } = product || {};
      await conn.query(
        `INSERT INTO bracelet (braceletID, chain, style, length, accessoryID) VALUES (?, ?, ?, ?, ?)`,
        [braceletID, chain, style, length, accessoryID]
      );
    } else if (type === "earring") {
      const earringID = await nextId(conn, "earring", "earringID", "E", 3);
      const { backing, style, size } = product || {};
      await conn.query(
        `INSERT INTO earring (earringID, backing, style, size, accessoryID) VALUES (?, ?, ?, ?, ?)`,
        [earringID, backing, style, size, accessoryID]
      );
    } else {
      throw badRequest(`Unsupported type: ${type}`);
    }

    // 4) reserve + decrement inventory, then insert ornaments/gems
    await reserveAndDecrementCharms(conn, charms);
    await reserveAndDecrementStones(conn, stones);

    await upsertOrnaments(conn, accessoryID, charms);
    await upsertGems(conn, accessoryID, stones);

    // 5) compute price and update accessory
    const { totalPrice: computedPrice } = await calculateDesignPrice(conn, { type, materialID, product, charms, stones });

    await conn.query(`UPDATE accessory SET price = ? WHERE accessoryID = ?`, [
      computedPrice,
      accessoryID,
    ]);

    await conn.commit();
    return { accessoryID, computedPrice };
  } catch (err) {
    await conn.rollback();
    throw err;
  } finally {
    conn.release();
  }
}

async function cancelAccessoryReservation(accessoryID) {
  const conn = await pool.getConnection();
  try {
    await conn.beginTransaction();

    const [[acc]] = await conn.query(
      `SELECT accessoryID, status FROM accessory WHERE accessoryID = ? FOR UPDATE`,
      [accessoryID]
    );

    if (!acc) {
      const e = new Error("Accessory not found");
      e.status = 404;
      throw e;
    }

    if (acc.status === "cancelled") {
      const e = new Error("Accessory already cancelled");
      e.status = 409;
      throw e;
    }

    if (acc.status === "ordered") {
      const e = new Error("Cannot cancel: accessory already ordered");
      e.status = 409;
      throw e;
    }

    const [chRows] = await conn.query(
      `SELECT charmID, quantity FROM ornaments WHERE accessoryID = ?`,
      [accessoryID]
    );

    for (const r of chRows) {
      await conn.query(`UPDATE charm SET qty = qty + ? WHERE charmID = ?`, [
        Number(r.quantity),
        r.charmID,
      ]);
    }

    const [stRows] = await conn.query(
      `SELECT stoneID, quantity FROM gems WHERE accessoryID = ?`,
      [accessoryID]
    );

    for (const r of stRows) {
      await conn.query(`UPDATE stone SET qty = qty + ? WHERE stoneID = ?`, [
        Number(r.quantity),
        r.stoneID,
      ]);
    }

    await conn.query(`UPDATE accessory SET status = 'cancelled' WHERE accessoryID = ?`, [
      accessoryID,
    ]);

    await conn.commit();
    return {
      accessoryID,
      releasedCharms: chRows.length,
      releasedStones: stRows.length,
    };
  } catch (err) {
    await conn.rollback();
    throw err;
  } finally {
    conn.release();
  }
}

module.exports = {
  calculateDesignPrice,
  previewAccessoryPrice,
  createAccessoryInstance,
  cancelAccessoryReservation,
};
