const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const { mock, test } = require("node:test");
const { verifyJwt } = require("./channel-drivers");

const pem = (key) => key.export({ format: "pem", type: "spki" });
const sign = (privateKey, kid, claims) => {
  const head = Buffer.from(JSON.stringify({ alg: "RS256", kid, typ: "JWT" })).toString("base64url");
  const body = Buffer.from(JSON.stringify(claims)).toString("base64url");
  return `${head}.${body}.${crypto.sign("RSA-SHA256", Buffer.from(`${head}.${body}`), privateKey).toString("base64url")}`;
};

test("a signing key rotated in after the key set was cached is fetched, but not on every forged key id", async () => {
  const first = crypto.generateKeyPairSync("rsa", { modulusLength: 2048 });
  const second = crypto.generateKeyPairSync("rsa", { modulusLength: 2048 });
  let published = { k1: pem(first.publicKey) };
  let fetches = 0;
  const fetchImpl = async () => { fetches += 1; return Response.json(published); };
  const keysUrl = "https://certs.example/rotation";
  const options = { keysUrl, kind: "x509", issuer: "chat@system.gserviceaccount.com", audience: "1234567" };
  const claims = () => ({ iss: options.issuer, aud: options.audience, exp: Math.floor(Date.now() / 1000) + 600 });

  mock.timers.enable({ apis: ["Date"], now: Date.parse("2026-12-01T10:00:00Z") });
  try {
    assert.ok(await verifyJwt(fetchImpl, sign(first.privateKey, "k1", claims()), options));
    assert.equal(fetches, 1);

    // The platform starts signing with a new key.
    published = { k1: pem(first.publicKey), k2: pem(second.publicKey) };
    mock.timers.tick(10 * 60_000);
    assert.ok(await verifyJwt(fetchImpl, sign(second.privateKey, "k2", claims()), options), "the new key is picked up long before the hour-long cache ends");
    assert.equal(fetches, 2);

    // Unknown key ids right after a fetch don't send another request each.
    const stranger = crypto.generateKeyPairSync("rsa", { modulusLength: 2048 });
    for (let index = 0; index < 5; index += 1) assert.equal(await verifyJwt(fetchImpl, sign(stranger.privateKey, `forged${index}`, claims()), options), null);
    assert.equal(fetches, 2);
    // A forged signature on a known key id is still refused.
    assert.equal(await verifyJwt(fetchImpl, sign(stranger.privateKey, "k2", claims()), options), null);
  } finally {
    mock.timers.reset();
  }
});
