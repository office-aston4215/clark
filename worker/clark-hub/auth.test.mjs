import test, { beforeEach } from "node:test";
import assert from "node:assert/strict";
import { forgetKeys, pushKey, pushUser, userOf } from "./auth.js";

const USER = "0b9f6c1e-3f63-4c8e-9a51-2f6f0f2f7a10";
const OTHER = "11111111-2222-4333-8444-555555555555";
const env = { AUTH_URL: "https://project.example.com", PUSH_SECRET: "s".repeat(43), INVITED: `x, ${USER}` };
const now = Date.now();
const seconds = Math.floor(now / 1000);
const b64 = (bytes) => Buffer.from(bytes).toString("base64url");
const pair = () => crypto.subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, true, ["sign", "verify"]);
const key = await pair();
const otherKey = await pair();
const jwk = { ...(await crypto.subtle.exportKey("jwk", key.publicKey)), kid: "k1", alg: "ES256", use: "sig" };
let reads = 0;
globalThis.fetch = async (url) => {
  assert.equal(String(url), "https://project.example.com/auth/v1/.well-known/jwks.json");
  reads++;
  return Response.json({ keys: [jwk] });
};
beforeEach(() => {
  forgetKeys();
  reads = 0;
});

async function token(changes = {}, by = key, header = {}) {
  const claims = {
    sub: USER, aud: "authenticated", iss: `${env.AUTH_URL}/auth/v1`, aal: "aal2", exp: seconds + 600, ...changes,
  };
  const text = `${b64(JSON.stringify({ alg: "ES256", kid: "k1", ...header }))}.${b64(JSON.stringify(claims))}`;
  const by_ = { name: "ECDSA", hash: "SHA-256" };
  return `${text}.${b64(await crypto.subtle.sign(by_, by.privateKey, Buffer.from(text)))}`;
}
const bearer = (t) => new Request("https://clark.example.com/hub/address", { headers: { Authorization: `Bearer ${t}` } });

test("only a live aal2 token of this project is a user", async () => {
  assert.equal(await userOf(bearer(await token()), env, now), USER);
  assert.equal(await userOf(bearer(await token({ exp: seconds - 20 })), env, now), USER, "30 s of clock skew");
  for (const [changes, code] of [
    [{ exp: seconds - 40 }, "expired"], [{ exp: undefined }, "expired"], [{ aal: "aal1" }, "aal1"],
    [{ aal: undefined }, "no_aal"], [{ client_id: "c" }, "oauth_client"], [{ aud: "anon" }, "audience"],
    [{ iss: "https://other.supabase.co/auth/v1" }, "issuer"], [{ sub: "x" }, "malformed"],
  ]) await assert.rejects(userOf(bearer(await token(changes)), env, now), { status: 401, code });
  await assert.rejects(userOf(bearer(await token({}, otherKey)), env, now), { status: 401, code: "bad_signature" });
  await assert.rejects(userOf(bearer(await token({}, key, { kid: "k2" })), env, now), { status: 401, code: "unknown_key" });
  await assert.rejects(userOf(new Request("https://x.example"), env, now), { status: 401, code: "malformed" });
});

test("alg none and HS256 are refused before any key is read", async () => {
  for (const alg of ["none", "HS256"])
    await assert.rejects(userOf(bearer(await token({}, key, { alg })), env, now), { status: 401, code: "malformed" });
  for (const junk of ["", "a.b", "a.b.c", "ey.ey.ey.ey"])
    await assert.rejects(userOf(bearer(junk), env, now), { status: 401, code: "malformed" });
  assert.equal(reads, 0);
});

test("the project's keys are read once, and again for a key not seen before", async () => {
  await userOf(bearer(await token()), env, now);
  await userOf(bearer(await token()), env, now);
  assert.equal(reads, 1);
  await assert.rejects(userOf(bearer(await token({}, key, { kid: "k2" })), env, now + 20_000), { code: "unknown_key" });
  assert.equal(reads, 2);
});

test("only the owner and invited people are let in: anyone can sign up", async () => {
  const no = { status: 403, code: "not_invited" };
  for (const INVITED of [undefined, "", OTHER, USER.slice(0, -1)])
    await assert.rejects(userOf(bearer(await token()), { ...env, INVITED, OWNER_ID: OTHER }, now), no);
  assert.equal(await userOf(bearer(await token()), { ...env, INVITED: undefined, OWNER_ID: USER }, now), USER);
});

test("a push key names its user, and a changed or uninvited one is refused", async () => {
  const mine = await pushKey(USER, env);
  assert.equal(await pushUser(bearer(mine), env), USER);
  const bad = { status: 401, code: "bad_key" };
  await assert.rejects(pushUser(bearer(mine.replace(USER, OTHER)), env), bad);
  await assert.rejects(pushUser(bearer(mine), { ...env, PUSH_SECRET: "other" }), bad);
  for (const junk of ["", "v1", `v1.${USER}`, `v1.${USER}.`, `v2.${USER}.x`, `v1.${USER}.%%`])
    await assert.rejects(pushUser(bearer(junk), env), bad);
  await assert.rejects(pushUser(bearer(mine), { ...env, INVITED: OTHER }), { status: 403, code: "not_invited" });
});
