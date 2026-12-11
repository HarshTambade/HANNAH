const assert = require("node:assert/strict");
const { test } = require("node:test");
const { createMemoryBlobStore, createSyncFetchHandler, createSyncHandler, validateSyncPayload } = require("./cloud-sync");

const syncId = "sync_0123456789abcdef";

function call(handler, { body, query } = {}) {
  return new Promise((resolve) => {
    const res = { statusCode: 200, status(code) { this.statusCode = code; return this; }, json(payload) { resolve({ status: this.statusCode, body: payload }); } };
    handler({ body, query: query || {} }, res);
  });
}

test("the sync version is a whole number from 0 up", () => {
  assert.equal(validateSyncPayload({ syncId, blob: "x" }).value.version, 0);
  assert.equal(validateSyncPayload({ syncId, blob: "x", version: 1765000000000 }).value.version, 1765000000000);
  for (const version of [-5, 1.5, "abc", Number.MAX_SAFE_INTEGER + 2, {}]) {
    assert.equal(validateSyncPayload({ syncId, blob: "x", version }).ok, false, `version ${String(version)} is refused`);
  }
});

test("a stale version is refused, a newer one replaces the blob, and the blob comes back as sent", async () => {
  const store = createMemoryBlobStore();
  const save = createSyncHandler(store);
  const read = createSyncFetchHandler(store);
  assert.equal((await call(save, { body: { syncId, blob: "first", version: 10 } })).status, 200);
  const stale = await call(save, { body: { syncId, blob: "older", version: 9 } });
  assert.equal(stale.status, 409);
  assert.equal(stale.body.version, 10);
  // A negative version used to be stored and then let any later write through.
  assert.equal((await call(save, { body: { syncId, blob: "negative", version: -1 } })).status, 400);
  assert.equal((await call(save, { body: { syncId, blob: "second", version: 11 } })).status, 200);
  const fetched = await call(read, { query: { syncId } });
  assert.equal(fetched.body.blob, "second");
  assert.equal(fetched.body.version, 11);
  assert.equal((await call(read, { query: { syncId: "short" } })).status, 400);
});
