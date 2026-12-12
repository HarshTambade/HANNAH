const assert = require("node:assert/strict");
const { once } = require("node:events");
const { test, before, after } = require("node:test");

process.env.NODE_ENV = "test";
process.env.HANNAH_API_TOKEN = "account-devices-test-token-0123456789-abcdef";
process.env.DATABASE_URL = process.env.HANNAH_TEST_DB === "pglite" ? "postgres://pglite.local/hannah" : "sqlite::memory:";
process.env.HANNAH_VAULT_KEY = "c".repeat(64);

let server;
let baseUrl;
let clockServer;
let clockUrl;
let clock = Date.now();

before(async () => {
  if (process.env.HANNAH_TEST_DB === "pglite") await require("./db").useDatabase(await require("./db/pglite-adapter").createPgliteAdapter());
  const app = require("./index");
  server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  baseUrl = `http://127.0.0.1:${server.address().port}`;

  // The same routes with a clock the test moves, for expiry (same database).
  const express = require("express");
  const { accountAuth } = require("./accounts");
  const { createDeviceTaskRouter } = require("./device-tasks");
  const { createAccountDevicesRouter } = require("./account-devices");
  const timed = express();
  timed.use(express.json());
  timed.use(accountAuth());
  timed.use("/api", createDeviceTaskRouter({ now: () => clock, emit: async () => {} }));
  timed.use("/api", createAccountDevicesRouter({ now: () => clock }));
  clockServer = timed.listen(0, "127.0.0.1");
  await once(clockServer, "listening");
  clockUrl = `http://127.0.0.1:${clockServer.address().port}`;
});

after(async () => {
  server?.close();
  clockServer?.close();
  await require("./db").resetDatabase();
});

const PASSWORD = "correct horse battery";

async function signUp(email) {
  const response = await fetch(`${baseUrl}/api/account/register`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email, password: PASSWORD }) });
  assert.equal(response.status, 200, await response.clone().text());
  return response.headers.get("set-cookie").split(";")[0];
}

/** Another session for the same account: a second device signing in. */
async function signIn(email) {
  const response = await fetch(`${baseUrl}/api/account/login`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email, password: PASSWORD }) });
  assert.equal(response.status, 200, await response.clone().text());
  return response.headers.get("set-cookie").split(";")[0];
}

function device(cookie, info, url = () => baseUrl) {
  const call = async (path, init = {}) => {
    const response = await fetch(`${url()}/api${path}`, { ...init, headers: { "Content-Type": "application/json", Cookie: cookie, ...(init.headers || {}) } });
    return { status: response.status, body: await response.json() };
  };
  const post = (path, body = {}) => call(path, { method: "POST", body: JSON.stringify({ deviceId: info.id, ...body }) });
  return {
    info,
    call,
    register: (extra = {}) => call(`/account/devices/${info.id}`, { method: "PUT", body: JSON.stringify({ name: info.name, kind: info.kind, platform: info.platform || "", appVersion: "1.9.0", capabilities: info.capabilities || [], ...extra }) }),
    devices: () => call("/account/devices"),
    rename: (id, name) => call(`/account/devices/${id}`, { method: "PATCH", body: JSON.stringify({ name }) }),
    signOut: (id) => call(`/account/devices/${id}`, { method: "DELETE" }),
    send: (body) => post("/account/requests", body),
    inbox: () => call(`/account/requests?deviceId=${info.id}`),
    request: (id) => call(`/account/requests/${id}`),
    claim: (id) => post(`/account/requests/${id}/claim`),
    decline: (id, reason) => post(`/account/requests/${id}/decline`, { reason }),
    report: (id, status, detail) => post(`/account/requests/${id}/result`, { status, detail }),
    cancel: (id) => post(`/account/requests/${id}/cancel`),
  };
}

const laptopInfo = { id: "dev-laptop-000000001", name: "Harsh's MacBook", kind: "desktop", platform: "macOS", capabilities: ["computer_control", "files", "local_model"] };
const phoneInfo = { id: "dev-phone-0000000001", name: "Pixel 9", kind: "android", platform: "Android", capabilities: ["phone_call", "sms", "camera"] };

async function pair(email) {
  const laptop = device(await signUp(email), laptopInfo);
  const phone = device(await signIn(email), phoneInfo);
  assert.equal((await laptop.register()).status, 201);
  assert.equal((await phone.register()).status, 201);
  return { laptop, phone };
}

test("each signed-in install registers, shows online, and keeps the name it was given from another device", async () => {
  const { laptop, phone } = await pair("devices@example.com");
  const listed = await laptop.devices();
  assert.equal(listed.status, 200);
  assert.equal(listed.body.devices.length, 2);
  const me = listed.body.devices.find((item) => item.id === laptopInfo.id);
  const other = listed.body.devices.find((item) => item.id === phoneInfo.id);
  assert.equal(me.current, true);
  assert.equal(other.current, false);
  assert.equal(other.online, true);
  assert.equal(other.kind, "android");
  assert.deepEqual(other.capabilities, ["camera", "phone_call", "sms"]);

  // Renamed from the laptop; the phone's heartbeat doesn't put the old name back.
  assert.equal((await laptop.rename(phoneInfo.id, "Harsh's Pixel")).body.device.name, "Harsh's Pixel");
  const beat = await phone.register({ name: "Pixel 9", capabilities: ["phone_call", "sms", "camera", "teleport"] });
  assert.equal(beat.status, 200);
  assert.equal(beat.body.device.name, "Harsh's Pixel");
  assert.deepEqual(beat.body.device.capabilities, ["camera", "phone_call", "sms"]);
  assert.equal((await laptop.register({ kind: "toaster" })).status, 400);
  assert.equal((await laptop.rename("dev-nobody-0000001", "X")).status, 404);
});

test("a chat handed off from the laptop is opened once on the phone, and the laptop sees it was", async () => {
  const { laptop, phone } = await pair("handoff@example.com");
  const sent = await laptop.send({ type: "handoff", target: { deviceId: phoneInfo.id }, title: "Trip to Lisbon", payload: { view: "chat", chatId: "chat-123", lastMessageId: "msg-9", title: "Trip to Lisbon" } });
  assert.equal(sent.status, 201, JSON.stringify(sent.body));
  const { request } = sent.body;
  assert.equal(request.status, "pending");
  assert.equal(request.payload.chatId, "chat-123");
  assert.deepEqual(sent.body.candidates.map((item) => item.name), ["Pixel 9"]);

  const inbox = await phone.inbox();
  assert.deepEqual(inbox.body.incoming.map((item) => item.id), [request.id]);
  assert.equal(inbox.body.incoming[0].from.name, "Harsh's MacBook");
  assert.equal((await laptop.inbox()).body.incoming.length, 0);

  const opened = await phone.claim(request.id);
  assert.equal(opened.status, 200);
  assert.equal(opened.body.request.status, "done");
  assert.equal((await phone.claim(request.id)).status, 409);
  const seen = await laptop.inbox();
  assert.equal(seen.body.sent[0].status, "done");
  assert.equal(seen.body.sent[0].claimedBy.name, "Pixel 9");
  assert.equal((await phone.inbox()).body.incoming.length, 0);

  // Links only over http(s); a handoff names its chat.
  assert.equal((await laptop.send({ type: "send", target: { deviceId: phoneInfo.id }, payload: { kind: "link", url: "javascript:alert(1)" } })).status, 400);
  assert.equal((await laptop.send({ type: "handoff", target: { deviceId: phoneInfo.id }, payload: { view: "chat" } })).status, 400);
  assert.equal((await laptop.send({ type: "send", target: { deviceId: laptopInfo.id }, payload: { kind: "text", text: "hi" } })).status, 404);
  const link = await laptop.send({ type: "send", target: { deviceId: phoneInfo.id }, payload: { kind: "link", url: "https://example.com/menu" } });
  assert.equal(link.body.request.payload.url, "https://example.com/menu");
});

test("an action goes to the device with the capability, runs there once and reports back", async () => {
  const { laptop, phone } = await pair("actions@example.com");
  const asked = await laptop.send({ type: "action", target: { capability: "phone_call" }, payload: { instruction: "Call Mum" } });
  assert.equal(asked.status, 201, JSON.stringify(asked.body));
  const id = asked.body.request.id;
  assert.equal(asked.body.request.title, "Call Mum");
  assert.equal((await laptop.claim(id)).status, 403);

  const taken = await phone.claim(id);
  assert.equal(taken.body.request.status, "running");
  assert.equal((await phone.inbox()).body.running[0].id, id);
  // Only the device that took it reports, and only once.
  assert.equal((await laptop.report(id, "done", "Called")).status, 409);
  const reported = await phone.report(id, "done", "The dialer opened with Mum (+44 7700 900123). Tap Call on the phone.");
  assert.equal(reported.status, 200);
  assert.equal(reported.body.request.result.detail, "The dialer opened with Mum (+44 7700 900123). Tap Call on the phone.");
  assert.equal((await phone.report(id, "failed", "again")).status, 409);
  assert.equal((await laptop.request(id)).body.request.status, "done");

  // Nothing of the account can make calls except the phone; the phone can't control a computer.
  const none = await phone.send({ type: "action", target: { capability: "phone_call" }, payload: { instruction: "Call Dad" } });
  assert.equal(none.status, 409);
  assert.equal(none.body.reason, "no-capable-device");
  const notCapable = await laptop.send({ type: "action", target: { deviceId: phoneInfo.id, capability: "computer_control" }, payload: { instruction: "Organise Downloads" } });
  assert.equal(notCapable.body.reason, "not-capable");

  const declined = await phone.send({ type: "action", target: { capability: "computer_control" }, payload: { instruction: "Organise my Downloads folder" } });
  assert.equal((await laptop.decline(declined.body.request.id, "Not now")).body.request.status, "declined");
  const withdrawn = await phone.send({ type: "action", target: { capability: "files" }, payload: { instruction: "Find the lease PDF" } });
  assert.equal((await phone.cancel(withdrawn.body.request.id)).body.request.status, "cancelled");
  assert.equal((await laptop.claim(withdrawn.body.request.id)).status, 409);
});

test("another account can't see, take or target someone's devices and requests", async () => {
  const { laptop } = await pair("owner-devices@example.com");
  const stranger = device(await signUp("stranger-devices@example.com"), { ...phoneInfo, id: "dev-stranger-0000001", name: "Stranger" });
  assert.equal((await stranger.register()).status, 201);
  assert.equal((await stranger.devices()).body.devices.length, 1);
  const asked = await laptop.send({ type: "action", target: { capability: "phone_call" }, payload: { instruction: "Call Mum" } });
  const id = asked.body.request.id;
  assert.equal((await stranger.inbox()).body.incoming.length, 0);
  assert.equal((await stranger.request(id)).status, 404);
  assert.equal((await stranger.claim(id)).status, 404);
  assert.equal((await stranger.cancel(id)).status, 404);
  assert.equal((await stranger.rename(laptopInfo.id, "Mine now")).status, 404);
  assert.equal((await stranger.signOut(laptopInfo.id)).status, 404);
  assert.equal((await stranger.send({ type: "send", target: { deviceId: laptopInfo.id }, payload: { kind: "text", text: "hi" } })).status, 404);
  assert.equal((await laptop.request(id)).body.request.status, "pending");

  // Another session of the same account can't act as the laptop, and can't
  // register as it either while the laptop's session is live.
  const otherSession = device(await signIn("owner-devices@example.com"), laptopInfo);
  assert.equal((await otherSession.inbox()).status, 409);
  assert.equal((await otherSession.claim(id)).body.reason, "device-unregistered");
  const takeover = await otherSession.register();
  assert.equal(takeover.status, 409);
  assert.equal(takeover.body.reason, "device-id-in-use");
  assert.equal((await otherSession.inbox()).body.reason, "device-unregistered");
  const listed = (await laptop.devices()).body.devices.find((item) => item.id === laptopInfo.id);
  assert.equal(listed.current, true);
  assert.equal((await laptop.inbox()).status, 200);
});

test("the same install signing in again after its session ended keeps its id", async () => {
  const email = "again-devices@example.com";
  const first = device(await signUp(email), laptopInfo);
  assert.equal((await first.register()).status, 201);
  assert.equal((await first.call("/account/logout", { method: "POST" })).status, 200);
  const again = device(await signIn(email), laptopInfo);
  const back = await again.register();
  assert.equal(back.status, 200);
  assert.equal(back.body.device.current, true);
  assert.equal((await again.inbox()).status, 200);
});

test("signing a device out from another one ends its session and withdraws what waited for it", async () => {
  const { laptop, phone } = await pair("signout@example.com");
  const asked = await laptop.send({ type: "action", target: { deviceId: phoneInfo.id }, payload: { instruction: "Take a photo of the whiteboard" } });
  // Taken by capability, so aimed at no device in particular: still withdrawn when the phone is signed out.
  const taken = await laptop.send({ type: "action", target: { capability: "sms" }, payload: { instruction: "Text Sam I'm late" } });
  assert.equal((await phone.claim(taken.body.request.id)).body.request.status, "running");
  const out = await laptop.signOut(phoneInfo.id);
  assert.equal(out.status, 200);
  assert.equal(out.body.current, false);
  const refused = await phone.devices();
  assert.equal(refused.status, 401);
  assert.equal((await phone.inbox()).status, 401);
  assert.equal((await laptop.request(asked.body.request.id)).body.request.status, "cancelled");
  assert.equal((await laptop.request(taken.body.request.id)).body.request.status, "cancelled");
  assert.deepEqual((await laptop.devices()).body.devices.map((item) => item.id), [laptopInfo.id]);
  assert.equal((await laptop.send({ type: "send", target: { deviceId: phoneInfo.id }, payload: { kind: "text", text: "hi" } })).status, 404);

  // Signing in again on the phone brings it back as a new session.
  const again = device(await signIn("signout@example.com"), phoneInfo);
  const back = await again.register();
  assert.equal(back.status, 200);
  assert.equal(back.body.device.signedIn, true);
  assert.equal((await laptop.devices()).body.devices.length, 2);
});

test("a request nobody takes expires, and a taken one that never reports does too", async () => {
  const at = () => clockUrl;
  const email = "expiry@example.com";
  const laptop = device(await signUp(email), laptopInfo, at);
  const phone = device(await signIn(email), phoneInfo, at);
  clock = Date.now();
  await laptop.register();
  await phone.register();
  const first = await laptop.send({ type: "send", target: { deviceId: phoneInfo.id }, payload: { kind: "text", text: "Door code 4512" }, expiresInMs: 60_000 });
  const second = await laptop.send({ type: "action", target: { capability: "sms" }, payload: { instruction: "Text Sam I'm late" }, expiresInMs: 60_000 });
  assert.equal((await phone.claim(second.body.request.id)).body.request.status, "running");
  clock += 61_000;
  await phone.register();
  assert.equal((await phone.inbox()).body.incoming.length, 0);
  const stale = await phone.claim(first.body.request.id);
  assert.equal(stale.status, 409);
  assert.equal(stale.body.request.status, "expired");
  assert.equal((await laptop.request(second.body.request.id)).body.request.status, "running");
  clock += 60 * 60_000;
  await laptop.register();
  assert.equal((await laptop.request(second.body.request.id)).body.request.status, "expired");
  // The device list says who stopped sending heartbeats.
  const listed = (await laptop.devices()).body.devices.find((item) => item.id === phoneInfo.id);
  assert.equal(listed.online, false);
});

test("the change feed reports requests and registry changes (in the same transaction), not heartbeats", async () => {
  const { laptop, phone } = await pair("feed@example.com");
  const seq = async () => (await phone.call("/account/changes")).body.seq;
  const changes = async (since) => (await phone.call(`/account/changes?since=${since}&wait=0`)).body;

  // A plain heartbeat changes nothing another device shows: no bump.
  let start = await seq();
  assert.equal((await laptop.register()).status, 200);
  assert.deepEqual((await changes(start)).namespaces, []);

  // New capabilities, a rename: "devices".
  assert.equal((await laptop.register({ capabilities: ["computer_control", "files"] })).status, 200);
  assert.deepEqual((await changes(start)).namespaces, ["devices"]);
  start = await seq();
  await phone.rename(laptopInfo.id, "Work laptop");
  assert.deepEqual((await changes(start)).namespaces, ["devices"]);

  // A request: "deviceRequests" for every step (sent, taken, reported).
  start = await seq();
  const sent = await laptop.send({ type: "action", target: { deviceId: phoneInfo.id }, payload: { instruction: "Call Mum" } });
  assert.equal(sent.status, 201, JSON.stringify(sent.body));
  let feed = await changes(start);
  assert.deepEqual(feed.namespaces, ["deviceRequests"]);
  start = feed.seq;
  assert.equal((await phone.claim(sent.body.request.id)).status, 200);
  feed = await changes(start);
  assert.deepEqual(feed.namespaces, ["deviceRequests"]);
  start = feed.seq;
  assert.equal((await phone.report(sent.body.request.id, "done", "Called.")).status, 200);
  feed = await changes(start);
  assert.deepEqual(feed.namespaces, ["deviceRequests"]);
  start = feed.seq;
  // A refused write (reported twice) doesn't bump.
  assert.equal((await phone.report(sent.body.request.id, "done", "Again.")).status, 409);
  assert.deepEqual((await changes(start)).namespaces, []);

  // Signing a device out: both.
  const waiting = await phone.send({ type: "send", target: { deviceId: laptopInfo.id }, payload: { kind: "text", text: "hi" } });
  assert.equal(waiting.status, 201);
  start = (await changes(start)).seq;
  assert.equal((await phone.signOut(laptopInfo.id)).status, 200);
  assert.deepEqual((await changes(start)).namespaces.sort(), ["deviceRequests", "devices"]);
});

test("devices and requests need a signed-in session", async () => {
  assert.equal((await fetch(`${baseUrl}/api/account/devices`)).status, 401);
  assert.equal((await fetch(`${baseUrl}/api/account/devices`, { headers: { Authorization: `Bearer ${process.env.HANNAH_API_TOKEN}` } })).status, 401);
  const cookie = await signUp("unregistered@example.com");
  const loose = device(cookie, laptopInfo);
  const response = await loose.send({ type: "send", target: { capability: "sms" }, payload: { kind: "text", text: "hi" } });
  assert.equal(response.status, 409);
  assert.equal(response.body.reason, "device-unregistered");
  // The tasks list doesn't show requests.
  await loose.register();
  assert.equal((await loose.call("/account/tasks")).body.tasks.length, 0);
});
