import test from "node:test";
import assert from "node:assert/strict";
import worker, { mapPath } from "./worker.js";

const env = { ORIGIN: "https://clark.aston4215.com" };

async function forward(url, init, reply = new Response("ok", { status: 201 })) {
  const seen = [];
  const real = globalThis.fetch;
  globalThis.fetch = async (req, opts) => {
    seen.push({ req, opts, body: await req.clone().text() });
    return reply;
  };
  try {
    const res = await worker.fetch(new Request(url, init), env);
    return { res, call: seen[0] };
  } finally {
    globalThis.fetch = real;
  }
}

test("mapPath routes", () => {
  assert.equal(mapPath("/projects/clark/clark-mem"), "/mem");
  assert.equal(mapPath("/projects/clark/clark-mem/"), "/mem/");
  assert.equal(mapPath("/projects/clark/clark-mem/a/b"), "/mem/a/b");
  assert.equal(
    mapPath("/.well-known/oauth-protected-resource/projects/clark/clark-mem"),
    "/mem/.well-known/oauth-protected-resource",
  );
  for (const p of [
    "/clark/", "/clark", "/apps/clark/", "/projects/clark/", "/projects/clark/clark-memx", "/projects/clark/clark-mem-foo", "/",
    "/clark/clark-mem", "/.well-known/oauth-protected-resource/clark/clark-mem", // the addresses before D-HT
  ]) {
    assert.equal(mapPath(p), null, p);
  }
});

test("forwards method, headers, body, query and status", async () => {
  const { res, call } = await forward("https://aston4215.com/projects/clark/clark-mem/x?a=1", {
    method: "POST",
    headers: { authorization: "Bearer t", "content-type": "application/json" },
    body: '{"k":1}',
  });
  assert.equal(call.req.url, "https://clark.aston4215.com/mem/x?a=1");
  assert.equal(call.req.method, "POST");
  assert.equal(call.req.headers.get("authorization"), "Bearer t");
  assert.equal(call.req.headers.get("content-type"), "application/json");
  assert.equal(call.body, '{"k":1}');
  assert.equal(res.status, 201);
  assert.equal(await res.text(), "ok");
});

test("well-known path goes to the origin well-known path", async () => {
  const { call } = await forward("https://aston4215.com/.well-known/oauth-protected-resource/projects/clark/clark-mem");
  assert.equal(
    call.req.url,
    "https://clark.aston4215.com/mem/.well-known/oauth-protected-resource",
  );
});

test("redirects are not followed", async () => {
  const redirect = new Response(null, { status: 302, headers: { location: "https://elsewhere.example/" } });
  const { res, call } = await forward("https://aston4215.com/projects/clark/clark-mem", {}, redirect);
  assert.equal(call.opts.redirect, "manual");
  assert.equal(res.status, 302);
  assert.equal(res.headers.get("location"), "https://elsewhere.example/");
});

test("path escapes are 404 and never fetched", async () => {
  const bad = [
    "/projects/clark/clark-mem/../hooks",
    "/projects/clark/clark-mem/%2e%2e/hooks",
    "/projects/clark/clark-mem/%2E%2E/hooks",
    "/projects/clark/clark-mem/.%2e/hooks",
    "/projects/clark/clark-mem/a%2f..%2fhooks",
    "/projects/clark/clark-mem/a%2Fb",
    "/projects/clark/clark-mem/a%5c..%5chooks",
    "/projects/clark/clark-mem/a%5Cb",
    "/projects/clark/clark-mem%2f..%2fhooks",
  ];
  for (const p of bad) {
    const { res, call } = await forward("https://aston4215.com" + p);
    assert.equal(call, undefined, p);
    assert.equal(res.status, 404, p);
  }
});

test("forwarding and hop-by-hop headers are dropped", async () => {
  const h = {
    "x-forwarded-for": "1.2.3.4",
    "x-forwarded-host": "evil",
    "x-real-ip": "1.2.3.4",
    forwarded: "for=1.2.3.4",
    "keep-alive": "timeout=5",
    te: "trailers",
    "proxy-authorization": "x",
    upgrade: "websocket",
    authorization: "Bearer t",
    "mcp-session-id": "s1",
  };
  const { call } = await forward("https://aston4215.com/projects/clark/clark-mem", { headers: h });
  for (const k of Object.keys(h)) {
    if (k === "authorization" || k === "mcp-session-id") assert.equal(call.req.headers.get(k), h[k]);
    else assert.equal(call.req.headers.has(k), false, k);
  }
});

test("never cached: cf options and response headers", async () => {
  const upstream = new Response("ok", { headers: { vary: "Accept", "cache-control": "max-age=600" } });
  const { res, call } = await forward("https://aston4215.com/projects/clark/clark-mem", {}, upstream);
  assert.deepEqual(call.opts.cf, { cacheTtl: 0, cacheEverything: false });
  assert.equal(res.headers.get("cache-control"), "private, no-store");
  assert.match(res.headers.get("vary"), /Accept/);
  assert.match(res.headers.get("vary"), /Authorization/);
  assert.equal(await res.text(), "ok");
});

test("other paths are 404 and never fetched", async () => {
  for (const p of ["/clark/", "/apps/clark/", "/projects/clark/clark-mem-foo"]) {
    const { res, call } = await forward("https://aston4215.com" + p);
    assert.equal(res.status, 404, p);
    assert.equal(call, undefined, p);
  }
});
