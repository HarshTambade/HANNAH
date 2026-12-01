"use strict";

// VDA 5050 broker addresses go through the server's private-network guard
// (net-guard.js via workflows/http.js), like workflow HTTP, connectors and
// webhooks: refused by default, allowed with WORKFLOW_ALLOW_PRIVATE_NETWORK=true,
// checked when the vehicle is registered and again on the address the socket
// actually connects to (DNS rebinding). DNS is stubbed; the broker is an
// in-process MQTT broker (aedes) on 127.0.0.1.
const assert = require("node:assert/strict");
const dns = require("node:dns");
const net = require("node:net");
const { once } = require("node:events");
const test = require("node:test");

delete process.env.WORKFLOW_ALLOW_PRIVATE_NETWORK;
const { testDatabase } = require("./test-fixtures/trust-db");
const { createVda5050Adapter } = require("./interop/vda5050/adapter");

const realLookup = dns.lookup;
let answers = {}; // host name → the address the stub resolves it to
dns.lookup = function lookup(hostname, options, callback) {
  const done = typeof options === "function" ? options : callback;
  const opts = typeof options === "object" && options ? options : {};
  if (!Object.hasOwn(answers, hostname)) return realLookup.call(dns, hostname, options, callback);
  const address = answers[hostname];
  const family = net.isIPv6(address) ? 6 : 4;
  return process.nextTick(() => (opts.all ? done(null, [{ address, family }]) : done(null, address, family)));
};

let db;
let broker;
let server;
let port;
let accepted = 0;
const vehicle = (host, serialNumber, extra = {}) => ({ name: serialNumber, simulated: true, manufacturer: "Acme", serialNumber, broker: { host, port }, ...extra });

test.before(async () => {
  db = await testDatabase();
  const { Aedes } = await import("aedes");
  broker = await Aedes.createBroker();
  server = net.createServer((socket) => { accepted += 1; broker.handle(socket); });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  port = server.address().port;
});
test.after(async () => {
  dns.lookup = realLookup;
  delete process.env.WORKFLOW_ALLOW_PRIVATE_NETWORK;
  await new Promise((resolve) => broker.close(resolve));
  server.close();
});

test("by default an internal broker address is refused at registration", async () => {
  const vda = createVda5050Adapter();
  for (const host of ["127.0.0.1", "10.1.2.3", "192.168.1.20", "169.254.169.254", "::1", "::ffff:7f00:1", "fd00::5", "localhost", "broker.internal", "plc.local"]) {
    await assert.rejects(vda.register(db, "u_asha", vehicle(host, `S-${host.replace(/[^A-Za-z0-9]/g, "")}`)), (error) => error.status === 400 && error.reason === "blocked-address", host);
  }
  // A public-looking name that resolves to a private address is refused too.
  answers = { "broker.example.com": "10.0.0.7" };
  await assert.rejects(vda.register(db, "u_asha", vehicle("broker.example.com", "S-NAME")), (error) => error.reason === "blocked-address");
  assert.equal((await db.query("SELECT COUNT(*) AS n FROM hannah_interop_robots")).rows[0].n * 1, 0, "nothing was stored");
});

test("DNS rebinding: a name that was public at registration and resolves to loopback at connect time is not connected to", async () => {
  const logs = [];
  const vda = createVda5050Adapter({ log: (line) => logs.push(line) });
  answers = { "agv-broker.example.com": "93.184.216.34" };
  const registered = await vda.register(db, "u_asha", vehicle("agv-broker.example.com", "R-1"));
  assert.ok(registered.id);
  answers = { "agv-broker.example.com": "127.0.0.1" };
  accepted = 0;
  const result = await vda.connectAccount(db, "u_asha");
  assert.equal(result.brokers, 0);
  assert.equal(accepted, 0, "no TCP connection reached the local broker");
  assert.ok(logs.some((line) => /internal network address/.test(line)), logs.join("\n"));
  await vda.remove(db, "u_asha", registered.id);
  await vda.close();
});

test("a row that names an internal address (stored before this check) is refused at connect time too", async () => {
  const logs = [];
  const vda = createVda5050Adapter({ log: (line) => logs.push(line) });
  process.env.WORKFLOW_ALLOW_PRIVATE_NETWORK = "true";
  const registered = await vda.register(db, "u_bo", vehicle("127.0.0.1", "OLD-1"));
  delete process.env.WORKFLOW_ALLOW_PRIVATE_NETWORK;
  accepted = 0;
  assert.equal((await vda.connectAccount(db, "u_bo")).brokers, 0);
  assert.equal(accepted, 0);
  assert.ok(logs.some((line) => /internal network address/.test(line)));
  await vda.remove(db, "u_bo", registered.id);
  await vda.close();
});

test("with WORKFLOW_ALLOW_PRIVATE_NETWORK=true a broker on the local network is allowed and connected", async () => {
  process.env.WORKFLOW_ALLOW_PRIVATE_NETWORK = "true";
  try {
    const vda = createVda5050Adapter();
    const literal = await vda.register(db, "u_asha", vehicle("127.0.0.1", "LAN-1"));
    answers = { "agv-broker.example.com": "127.0.0.1" };
    const named = await vda.register(db, "u_asha", vehicle("agv-broker.example.com", "LAN-2"));
    accepted = 0;
    const result = await vda.connectAccount(db, "u_asha");
    assert.equal(result.brokers, 2);
    assert.equal(accepted, 2);
    for (const id of [literal.id, named.id]) await vda.remove(db, "u_asha", id);
    await vda.close();
  } finally {
    delete process.env.WORKFLOW_ALLOW_PRIVATE_NETWORK;
  }
});
