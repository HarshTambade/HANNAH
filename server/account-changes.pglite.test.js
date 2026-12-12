// The live sync change feed again, on embedded Postgres (PGlite), to check the
// upsert, RETURNING and the counter row lock on the Postgres dialect used by
// Neon, Supabase and other hosts.
process.env.HANNAH_TEST_DB = "pglite";
require("./account-changes.test.js");
