// Forwards the public clark-mem endpoint to Clark's tunnel host (D-CG). Nothing is stored here.
//
// /projects/clark/clark-mem[/rest]  ->  <ORIGIN>/mem[/rest]   (the MCP streamable HTTP endpoint)
// well-known request       ->  <ORIGIN><WELL_KNOWN_ORIGIN_PATH>
//
// The MCP Python SDK registers the protected-resource metadata at the root path derived from
// AuthSettings.resource_server_url (https://aston4215.com/projects/clark/clark-mem), i.e.
// /.well-known/oauth-protected-resource/projects/clark/clark-mem, which the tunnel's ^/mem rule does not reach. clark-mem
// serves the same metadata under /mem too (core/src/clark/memory/server/app.py METADATA_PATH); the public well-known path maps
// there.
export const WELL_KNOWN_PUBLIC_PATH = "/.well-known/oauth-protected-resource/projects/clark/clark-mem";
export const WELL_KNOWN_ORIGIN_PATH = "/mem/.well-known/oauth-protected-resource";

export function mapPath(pathname) {
  if (pathname === WELL_KNOWN_PUBLIC_PATH) return WELL_KNOWN_ORIGIN_PATH;
  // The route pattern is clark-mem*; clark-memx and the like are not ours.
  if (pathname === "/projects/clark/clark-mem" || pathname.startsWith("/projects/clark/clark-mem/")) {
    return "/mem" + pathname.slice("/projects/clark/clark-mem".length);
  }
  return null;
}

// Headers never forwarded: client-supplied forwarding claims and hop-by-hop headers.
const DROP = /^(x-forwarded-.*|x-real-ip|forwarded|connection|keep-alive|te|trailer|transfer-encoding|upgrade|proxy-.*)$/i;

// The raw path (before URL normalization) must not hide dots or slashes.
function rawPathIsSafe(requestUrl) {
  const path = requestUrl.replace(/^[a-z][a-z0-9+.-]*:\/\/[^/?#]*/i, "").split(/[?#]/)[0];
  if (/%2e|%2f|%5c/i.test(path)) return false;
  return !path.split("/").some((seg) => seg === "." || seg === "..");
}

export default {
  async fetch(request, env) {
    const notFound = () => new Response("Not found", { status: 404 });
    if (!rawPathIsSafe(request.url)) return notFound();
    const url = new URL(request.url);
    const path = mapPath(url.pathname);
    if (path === null) return notFound();
    // Check the outbound URL after normalization, not only the mapping.
    const out = new URL(path + url.search, env.ORIGIN);
    const inside =
      path === WELL_KNOWN_ORIGIN_PATH
        ? out.pathname === WELL_KNOWN_ORIGIN_PATH
        : out.pathname === "/mem" || out.pathname.startsWith("/mem/");
    if (!inside) return notFound();
    const headers = new Headers(request.headers);
    for (const name of [...headers.keys()]) if (DROP.test(name)) headers.delete(name);
    const req = new Request(out, { method: request.method, headers, body: request.body, redirect: "manual", duplex: "half" });
    // cf option names per the Cloudflare Workers docs (RequestInitCfProperties); cacheTtl 0 expires at once.
    const upstream = await fetch(req, { redirect: "manual", cf: { cacheTtl: 0, cacheEverything: false } });
    // Same body stream, so streaming still works; the copy has mutable headers.
    const res = new Response(upstream.body, upstream);
    res.headers.set("Cache-Control", "private, no-store");
    res.headers.append("Vary", "Authorization");
    return res;
  },
};
