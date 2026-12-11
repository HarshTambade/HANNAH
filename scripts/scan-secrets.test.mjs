// node --test scripts/scan-secrets.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const script = resolve(import.meta.dirname, "scan-secrets.mjs");

function scan(...files) {
  try {
    const stdout = execFileSync(process.execPath, [script, ...files.flatMap((file) => ["--file", file])], { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
    return { code: 0, output: stdout };
  } catch (error) {
    return { code: error.status, output: `${error.stdout}${error.stderr}` };
  }
}

function fixture(text) {
  const file = join(mkdtempSync(join(tmpdir(), "scan-secrets-")), "config.env");
  writeFileSync(file, text);
  return file;
}

test("a database URL with a real password fails even when its host or database name looks like a placeholder", () => {
  for (const url of [
    "postgresql://app:Zq8vP2kLm4Rt@db.example-prod.neon.tech/main",
    "postgresql://app:Zq8vP2kLm4Rt@db.internal/latest",
    "mysql://app:Zq8vP2kLm4Rt@test-db.internal:3306/app",
  ]) {
    const result = scan(fixture(`DATABASE_URL=${url}\n`));
    assert.equal(result.code, 1, url);
    assert.match(result.output, /database-url-with-password/);
  }
});

test("a database URL whose password is a placeholder still passes", () => {
  assert.equal(scan(fixture("DATABASE_URL=postgresql://app:your-password@db.internal/main\n")).code, 0);
  assert.equal(scan(fixture("DATABASE_URL=postgresql://user:password@host:5432/hannah\n")).code, 0, "allowlisted full URL");
});

test("a file named with --file that can't be read fails the scan instead of passing it", () => {
  const result = scan(join(tmpdir(), "scan-secrets-does-not-exist", "missing.env"));
  assert.equal(result.code, 1);
  assert.match(result.output, /could not be read/);
});

test("committed build output (a dist/ or build/ folder) is scanned, not skipped", () => {
  const key = ["gsk", "Q7m2Rk9Vw4Lp8Zt3Nc6Hy1Bd5Fj0Gs"].join("_");
  for (const folder of ["dist", "build"]) {
    const dir = join(mkdtempSync(join(tmpdir(), "scan-secrets-")), folder);
    mkdirSync(dir);
    const file = join(dir, "bundle.mjs");
    writeFileSync(file, `const key = "${key}";\n`);
    const result = scan(file);
    assert.equal(result.code, 1, folder);
    assert.match(result.output, /groq-key/);
  }
});
