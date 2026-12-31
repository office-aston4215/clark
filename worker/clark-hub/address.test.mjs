import test, { beforeEach } from "node:test";
import assert from "node:assert/strict";
import { idOf, issue, originOf } from "./address.js";

const USER = "0b9f6c1e-3f63-4c8e-9a51-2f6f0f2f7a10";
const OWNER = "99999999-2222-4333-8444-555555555555";
const env = {
  CF_TOKEN: "cf-token", CF_ACCOUNT: "acc", CF_ZONE: "zone", PUBLIC_HOST: "clark.example.com", BASE_DOMAIN: "example.com",
  MAX_TUNNELS: "20", OWNER_ID: OWNER, OWNER_TUNNEL: "owner-tunnel",
};
const id = await idOf(USER);
const internal = `${id}-clark.example.com`;
let cf;

/** Cloudflare in memory. `failAt`: the number of the call that fails, counted from 0. */
const fresh = (more = {}) => ({ tunnels: [], ingress: {}, records: [], calls: [], secrets: {}, failAt: -1, ...more });
beforeEach(() => {
  cf = fresh();
});

const tunnel = (status, more = {}) => ({ id: "t1", name: `clark-${USER}`, status, ...more });
const good = (result) => Response.json({ success: true, result });
const bad = (status) => Response.json({ success: false, errors: [{ message: "secret detail" }] }, { status });

globalThis.fetch = async (url, init = {}) => {
  const { pathname, searchParams } = new URL(url);
  const method = init.method ?? "GET";
  const body = init.body ? JSON.parse(init.body) : undefined;
  assert.equal(init.headers.Authorization, "Bearer cf-token");
  const [, , , scope, scopeId, kind, one, part] = pathname.split("/");
  assert.equal(`${scope}/${scopeId}`, kind === "cfd_tunnel" ? "accounts/acc" : "zones/zone");
  cf.calls.push(`${method} ${part ?? (kind === "cfd_tunnel" ? (one ? "tunnel" : "tunnels") : "record")}`);
  if (cf.calls.length - 1 === cf.failAt) return bad(500);
  await new Promise((r) => setImmediate(r)); // two requests at once take turns
  if (kind === "dns_records") {
    if (method === "GET") return good(cf.records.filter((r) => r.name === searchParams.get("name")));
    if (method === "POST") {
      if (cf.records.some((r) => r.name === body.name)) return bad(400);
      cf.records.push({ id: `r${cf.records.length}`, ...body });
    } else Object.assign(cf.records.find((r) => r.id === one), body);
    return good({});
  }
  if (!one && method === "GET") {
    assert.equal(searchParams.get("is_deleted"), "false");
    return good(cf.tunnels.filter((t) => t.name.startsWith(searchParams.get("include_prefix"))));
  }
  if (!one) {
    assert.equal(body.config_src, "cloudflare");
    if (cf.tunnels.some((t) => t.name === body.name)) return bad(409);
    cf.tunnels.push({ id: `t${cf.tunnels.length + 1}`, name: body.name, status: "inactive" });
    return good(cf.tunnels.at(-1));
  }
  const found = cf.tunnels.find((t) => t.id === one);
  if (part === "configurations") cf.ingress[one] = body.config.ingress;
  if (method === "PATCH") cf.secrets[one] = body.tunnel_secret;
  return good(found);
};
/** What cloudflared runs with: the account, the tunnel and its secret of now. */
const tokenOf = (t) => Buffer.from(JSON.stringify({ a: "acc", t, s: cf.secrets[t] })).toString("base64");
const records = () => cf.records.map(({ id: _, ...r }) => r);

test("a first request makes one tunnel, its routes and its record", async () => {
  assert.match(id, /^[a-z2-7]{10}$/);
  assert.equal(originOf(id, env), internal);
  const got = await issue(USER, false, env);
  assert.deepEqual(got, { host: `clark.example.com/${id}`, tunnel_token: tokenOf("t1") });
  assert.deepEqual(cf.tunnels.map((t) => t.name), [`clark-${USER}`]);
  assert.deepEqual(cf.ingress.t1, [
    { hostname: internal, path: "^/devices", service: "http://localhost:56330" },
    { hostname: internal, path: "^/hooks/", service: "http://localhost:56326" },
    { hostname: internal, path: "^/ui", service: "http://localhost:56337" },
    { service: "http_status:404" },
  ]);
  assert.deepEqual(records(), [
    { type: "CNAME", name: internal, content: "t1.cfargotunnel.com", proxied: true, ttl: 1, comment: "clark-hub" },
  ]);
});

test("after a failure at any call the next request finishes with one tunnel and one record", async () => {
  await issue(USER, false, env);
  const [calls, done] = [cf.calls.length, records()];
  for (let failAt = 0; failAt < calls; failAt++) {
    cf = fresh({ failAt });
    await issue(USER, false, env).catch((e) => {
      assert.equal(e.code, "cloudflare");
      assert.doesNotMatch(e.message, /secret detail/);
    });
    await issue(USER, false, env);
    assert.equal(cf.tunnels.length, 1);
    assert.deepEqual(records(), done);
  }
});

test("two requests at once leave one tunnel, one record and one token that works", async () => {
  const [a, b] = await Promise.all([issue(USER, false, env), issue(USER, false, env)]);
  assert.equal(a.host, b.host);
  assert.equal([a, b].filter((x) => x.tunnel_token === tokenOf("t1")).length, 1);
  assert.equal(cf.tunnels.length, 1);
  assert.equal(cf.records.length, 1);
});

test("a tunnel that ever ran is kept until the move is confirmed", async () => {
  for (const status of ["healthy", "degraded", "down"]) {
    cf = fresh({ tunnels: [tunnel(status)] });
    await assert.rejects(issue(USER, false, env), { status: 409, code: "main_pc_exists" });
    assert.deepEqual(cf.calls, ["GET tunnels"]);
  }
});

test("a move changes the secret, ends the connections, and gives the new token", async () => {
  cf = fresh({ tunnels: [tunnel("down")] });
  assert.equal((await issue(USER, true, env)).tunnel_token, tokenOf("t1"));
  assert.deepEqual(cf.calls.slice(-2), ["PATCH tunnel", "DELETE connections"]);
  assert.equal(Buffer.from(cf.secrets.t1, "base64").length, 32);
});

test("a second PC that asks before the first one connected gets a token of its own", async () => {
  const first = await issue(USER, false, env);
  const second = await issue(USER, false, env);
  assert.notEqual(first.tunnel_token, second.tunnel_token);
  assert.equal(second.tunnel_token, tokenOf("t1"));
});

test("a record that is not ours is never touched", async () => {
  for (const other of [
    { type: "A", content: "192.0.2.1", comment: "clark-hub" }, { type: "CNAME", content: "x.example.net" },
  ]) {
    cf = fresh({ records: [{ id: "r0", name: internal, ...other }] });
    await assert.rejects(issue(USER, false, env), { status: 409, code: "name_taken" });
    assert.deepEqual(cf.records, [{ id: "r0", name: internal, ...other }]);
  }
});

test("our record of a deleted tunnel is pointed at the new one", async () => {
  cf = fresh({ records: [{ id: "r0", type: "CNAME", name: internal, content: "gone.cfargotunnel.com", comment: "clark-hub" }] });
  await issue(USER, false, env);
  assert.deepEqual(cf.records.map((r) => r.content), ["t1.cfargotunnel.com"]);
});

test("the owner gets PUBLIC_HOST without a path and the present tunnel", async () => {
  cf = fresh({ tunnels: [{ id: "owner-tunnel", name: "main", status: "healthy" }] });
  await assert.rejects(issue(OWNER, false, env), { status: 409, code: "main_pc_exists" });
  assert.deepEqual(await issue(OWNER, true, env), { host: "clark.example.com", tunnel_token: tokenOf("owner-tunnel") });
  assert.ok(!cf.calls.some((c) => /configurations|record|POST/.test(c)), cf.calls.join());
});

test("a new user over MAX_TUNNELS is refused, a known one is not", async () => {
  const two = { ...env, MAX_TUNNELS: "2" };
  cf = fresh({ tunnels: [tunnel("inactive"), { id: "t2", name: "clark-x", status: "healthy" }] });
  assert.equal((await issue(USER, false, two)).tunnel_token, tokenOf("t1"));
  cf = fresh({ tunnels: [{ id: "t8", name: "clark-y" }, { id: "t9", name: "clark-x" }] });
  await assert.rejects(issue(USER, false, two), { status: 503, code: "full" });
  assert.equal(cf.tunnels.length, 2);
});
