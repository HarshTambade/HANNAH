// Universal search again, on embedded Postgres (PGlite): LIKE escaping and case-insensitive matching must behave the same on both databases.
process.env.HANNAH_TEST_DB = "pglite";
require("./search.test.js");
