// Robot package installs and revocations again, on embedded Postgres (PGlite): migration 39 must work on both databases.
process.env.HANNAH_TEST_DB = "pglite";
require("./robotics.robot_packages.test.js");
