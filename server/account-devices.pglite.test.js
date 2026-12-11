// The devices and requests suite again, on embedded Postgres (PGlite), to check
// the SQL (upserts, the session join, conditional claims) on the Postgres dialect.
process.env.HANNAH_TEST_DB = "pglite";
require("./account-devices.test.js");
