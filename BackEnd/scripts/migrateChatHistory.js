const fs = require("node:fs");
const path = require("node:path");

process.chdir(path.resolve(__dirname, ".."));
const pool = require("../shecraft-backend/src/config/db");
const migrationPath = path.resolve(__dirname, "../sql/Chat History.sql");

async function main() {
  const sql = fs.readFileSync(migrationPath, "utf8");
  const statements = sql
    .split(/;\s*(?:\r?\n|$)/)
    .map((statement) => statement.replace(/^\s*--.*$/gm, "").trim())
    .filter(Boolean);

  try {
    for (const statement of statements) await pool.query(statement);
    console.log("Chat history database migration completed.");
  } finally {
    await pool.end();
  }
}

main().catch((error) => {
  console.error(`Chat history migration failed (${error.code || error.name}).`);
  process.exitCode = 1;
});
