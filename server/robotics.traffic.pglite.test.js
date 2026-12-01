// Traffic coordination again, on embedded Postgres (PGlite): migration 39 and its advisory lock must work on both databases.
process.env.HANNAH_TEST_DB = "pglite";
require("./robotics.traffic.test.js");
