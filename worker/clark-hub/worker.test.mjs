import test, { beforeEach } from "node:test";
import assert from "node:assert/strict";
import { generateKeyPairSync, verify } from "node:crypto";
import worker from "./worker.js";
import { idOf } from "./address.js";
import { forgetKeys, pushKey } from "./auth.js";
import { forgetAccess } from "./push.js";

const USER = "0b9f6c1e-3f63-4c8e-9a51-2f6f0f2f7a10";
const OWNER = "99999999-2222-4333-8444-555555555555";
const ownerId = await idOf(OWNER);
const google = generateKeyPairSync("rsa", { modulusLength: 2048 });
const limiter = () => ({ left: Infinity, keys: [], async limit({ key }) {
  this.keys.push(key);
  return { success: this.left-- > 0 };
} });
let env, fcm, relayed, answer;

beforeEach(() => {
  forgetKeys();
  forgetAccess();
  fcm = { calls: 0, tokens: 0, last: null, answer: () => Response.json({ name: "m" }) };
  relayed = [];
  answer = () => new Response("from the Main PC");
  env = {
    PUBLIC_HOST: "clark.example.com", BASE_DOMAIN: "example.com", OWNER_ID: OWNER, INVITED: USER, PUSH_SECRET: "secret", MAX_TUNNELS: "20",
    AUTH_URL: "https://project.example.com", ADDRESS_LIMIT: limiter(), PUSH_LIMIT: limiter(),
    FCM_ACCOUNT: JSON.stringify({ project_id: "p1", client_email: "push@p1.example", private_key_id: "g1",
      private_key: google.privateKey.export({ type: "pkcs8", format: "pem" }) }),
  };
});

globalThis.fetch = async (input, init = {}) => {
  const url = String(input.url ?? input);
  if (url === "https://oauth2.googleapis.com/token") {
    fcm.tokens++;
    const [head, claims, signature] = new URLSearchParams(init.body).get("assertion").split(".");
    assert.ok(verify("sha256", Buffer.from(`${head}.${claims}`), google.publicKey, Buffer.from(signature, "base64url")));
    const said = JSON.parse(Buffer.from(claims, "base64url"));
    assert.equal(said.scope, "https://www.googleapis.com/auth/firebase.messaging");
    assert.equal(said.iss, "push@p1.example");
    return Response.json({ access_token: "google-token", expires_in: 3600 });
  }
  if (url.startsWith("https://fcm.googleapis.com/")) {
    fcm.calls++;
    assert.equal(init.headers.Authorization, "Bearer google-token");
    fcm.last = { url, body: JSON.parse(init.body) };
    return fcm.answer();
  }
  relayed.push({ url, request: input, init });
  return answer();
};

const get = (path, init) => worker.fetch(new Request(`https://clark.example.com${path}`, init), env);
const relayedTo = async (path) => {
  relayed = [];
  await get(path);
  return relayed[0]?.url;
};
async function send(body, key) {
  const headers = { Authorization: `Bearer ${key ?? (await pushKey(USER, env))}` };
  return get("/hub/push", { method: "POST", headers, body: typeof body === "string" ? body : JSON.stringify(body) });
}
const push = { token: "t", data: { version: "3" }, priority: "high" };

test("a push has the one form Clark sends", async () => {
  assert.equal((await send(push)).status, 204);
  assert.deepEqual(fcm.last, {
    url: "https://fcm.googleapis.com/v1/projects/p1/messages:send",
    body: { message: { token: "t", data: { version: "3" }, android: { priority: "high", collapse_key: "clark" } } },
  });
});

test("anything else is refused before Google is asked", async () => {
  for (const body of [{}, "no json", "null", { ...push, data: { a: 1 } }, { ...push, data: ["a"] }, { ...push, priority: "max" },
    { ...push, token: "" }, { ...push, notification: {} }]) assert.equal((await send(body)).status, 400);
  assert.equal((await send({ ...push, data: { a: "x".repeat(5000) } })).status, 413);
  assert.equal((await send(push, "v1.x.y")).status, 401);
  assert.equal(fcm.calls + fcm.tokens, 0);
});

test("an ended device token is 410 UNREGISTERED, any other failure of Google 502 fcm", async () => {
  const failed = (status, errorCode) => () =>
    Response.json({ error: { status: "NOT_FOUND", message: "detail", details: [{ errorCode }] } }, { status });
  fcm.answer = failed(404, "UNREGISTERED");
  let response = await send(push);
  assert.deepEqual([response.status, await response.json()], [410, { error: "UNREGISTERED" }]);
  fcm.answer = failed(503, "UNAVAILABLE");
  response = await send(push);
  assert.deepEqual([response.status, await response.json()], [502, { error: "fcm" }]);
});

test("Google's access token is asked for once while it lives, and again after a 401", async () => {
  await send(push);
  await send(push);
  assert.equal(fcm.tokens, 1);
  fcm.answer = () => new Response("", { status: 401 });
  await send(push);
  fcm.answer = () => Response.json({});
  assert.equal((await send(push)).status, 204);
  assert.equal(fcm.tokens, 2);
});

test("over the limit is 429, counted per user", async () => {
  env.PUSH_LIMIT.left = 1;
  assert.equal((await send(push)).status, 204);
  assert.equal((await send(push)).status, 429);
  assert.deepEqual(env.PUSH_LIMIT.keys, [USER, USER]);
});

test("the address needs a sign-in; its answer is not cached", async () => {
  const response = await get("/hub/address", { method: "POST", body: "{}" });
  assert.deepEqual([response.status, await response.json()], [401, { error: "malformed" }]);
  assert.equal(response.headers.get("Cache-Control"), "no-store");
});

test("a user's path goes to that user's tunnel without the id", async () => {
  for (const [path, url] of [
    ["/abcdefghij/ui/pair?x=1", "https://abcdefghij-clark.example.com/ui/pair?x=1"],
    ["/abcdefghij/ui", "https://abcdefghij-clark.example.com/ui"],
    ["/abcdefghij/devices", "https://abcdefghij-clark.example.com/devices"],
    ["/abcdefghij/hooks/w/1", "https://abcdefghij-clark.example.com/hooks/w/1"],
    ["/ui", `https://${ownerId}-clark.example.com/ui`],
    ["/devices", `https://${ownerId}-clark.example.com/devices`],
    ["/mem/grants", `https://${ownerId}-clark.example.com/mem/grants`],
  ]) assert.equal(await relayedTo(path), url);
});

test("every other path is 404 and goes nowhere", async () => {
  for (const path of ["/", "/abcdefghij", "/abcdefghij/", "/abcdefghij/mem", "/abcdefghij/uix", "/abcdefghi1/ui",
    "/ABCDEFGHIJ/ui", "/abcdefghij/ui/..%2fmem", "/abcdefghij/ui%5cx", "/abcdefghij/devices/x", "/hooks", "/hub",
    "/hub/other", "/hub/push", "/hub/address", "/other", "//ui"]) assert.equal((await get(path)).status, 404, path);
  assert.deepEqual(relayed, []);
});

test("method, headers and body pass; a redirect is returned, not followed", async () => {
  answer = () => new Response(null, { status: 302, headers: { Location: "https://elsewhere.example/" } });
  const response = await get("/abcdefghij/hooks/w/1", { method: "POST", headers: { "X-Signature": "s" }, body: "hello" });
  assert.deepEqual([response.status, response.headers.get("Location")], [302, "https://elsewhere.example/"]);
  const { request } = relayed[0];
  assert.deepEqual([request.method, request.headers.get("X-Signature"), await request.text()], ["POST", "s", "hello"]);
  assert.equal(request.redirect, "manual");
});

test("a 101 answer is returned as it came, with its socket", async () => {
  const socket = { status: 101, webSocket: {}, headers: new Headers() };
  answer = () => socket;
  assert.equal(await get("/abcdefghij/ui", { headers: { Upgrade: "websocket" } }), socket);
});

test("Set-Cookie and Service-Worker-Allowed are taken out", async () => {
  answer = () => new Response("x", { headers: { "Set-Cookie": "a=b", "Service-Worker-Allowed": "/", "X-Kept": "1" } });
  const { headers } = await get("/abcdefghij/ui/pair");
  assert.deepEqual([headers.get("Set-Cookie"), headers.get("Service-Worker-Allowed"), headers.get("X-Kept")], [null, null, "1"]);
});

test("an unknown user or a tunnel that is off is one plain 502", async () => {
  for (const failing of [() => new Response("Cloudflare's page", { status: 530 }), () => { throw new Error("no host"); }]) {
    answer = failing;
    const response = await get("/abcdefghij/ui/pair");
    assert.deepEqual([response.status, await response.text()], [502, "The Main PC did not answer."]);
  }
});
