// An account's own address and tunnel, both named after its user id: asking again finds what the last request left.
import { Refused } from "./auth.js";

const API = "https://api.cloudflare.com/client/v4";
const MINE = "clark-hub"; // the comment on every DNS record made here; no other record is touched

/** What a person's tunnel serves on their Main PC. No `^/mem`: only the owner's memory is open to outside AI apps. */
export const ROUTES = [
  ["^/devices", 56330],
  ["^/hooks/", 56326],
  ["^/ui", 56337],
];
export const ID = /^[a-z2-7]{10}$/;

/** The 10 characters of a person's address: 50 bits of the user id's hash, in base32. */
export async function idOf(user) {
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(user)));
  const bits = [...hash.slice(0, 7)].map((b) => b.toString(2).padStart(8, "0")).join("");
  return Array.from({ length: 10 }, (_, i) => "abcdefghijklmnopqrstuvwxyz234567"[parseInt(bits.slice(i * 5, i * 5 + 5), 2)]).join("");
}

/** The hostname the tunnel answers at. Only this Worker uses it: one hostname leads to one tunnel. */
export const originOf = (id, env) => `${id}-clark.${env.BASE_DOMAIN}`;

async function cloudflare(env, method, path, body) {
  const headers = { Authorization: `Bearer ${env.CF_TOKEN}`, "Content-Type": "application/json" };
  let answer;
  try {
    const response = await fetch(API + path, { method, headers, body: body && JSON.stringify(body) });
    answer = response.ok && (await response.json());
  } catch {
    // no answer, or not JSON: as a refusal. What Cloudflare said stays here.
  }
  if (!answer?.success) throw new Refused(502, "cloudflare");
  return answer.result;
}

/** Makes what `find` does not find. Another request may have made it meanwhile: it is then found after the failure. */
async function ensure(find, make) {
  const found = await find();
  if (found) return found;
  try {
    return await make();
  } catch (e) {
    const theirs = await find();
    if (!theirs) throw e;
    return theirs;
  }
}

async function tunnelOf(user, env) {
  const name = `clark-${user}`;
  const tunnels = `/accounts/${env.CF_ACCOUNT}/cfd_tunnel`;
  let count = 0;
  return ensure(
    async () => {
      const all = await cloudflare(env, "GET", `${tunnels}?is_deleted=false&include_prefix=clark-&per_page=1000`);
      count = all.length;
      return all.find((t) => t.name === name);
    },
    () => {
      if (count >= Number(env.MAX_TUNNELS)) throw new Refused(503, "full");
      return cloudflare(env, "POST", tunnels, { name, config_src: "cloudflare" });
    },
  );
}

async function pointAt(tunnel, hostname, env) {
  const records = `/zones/${env.CF_ZONE}/dns_records`;
  const record = {
    type: "CNAME", name: hostname, content: `${tunnel.id}.cfargotunnel.com`, proxied: true, ttl: 1, comment: MINE,
  };
  const found = await ensure(
    async () => {
      const [first, more] = await cloudflare(env, "GET", `${records}?name=${hostname}`);
      if (first && (more || first.type !== "CNAME" || first.comment !== MINE)) throw new Refused(409, "name_taken");
      return first;
    },
    async () => {
      await cloudflare(env, "POST", records, record);
      return record;
    },
  );
  if (found.content !== record.content) await cloudflare(env, "PUT", `${records}/${found.id}`, record);
}

/**
 * The address and the tunnel token of `user`. A tunnel that ever ran belongs to a Main PC: only with `move` does it go to
 * the one asking. Each answer has a new secret, so of two PCs only the last one's token works. The owner's routes and DNS record are the owner's own.
 */
export async function issue(user, move, env) {
  const owner = user === env.OWNER_ID;
  const one = (id) => `/accounts/${env.CF_ACCOUNT}/cfd_tunnel/${id}`;
  const tunnel = owner ? await cloudflare(env, "GET", one(env.OWNER_TUNNEL)) : await tunnelOf(user, env);
  const used = tunnel.status !== "inactive";
  if (used && !move) throw new Refused(409, "main_pc_exists");
  let host = env.PUBLIC_HOST;
  if (!owner) {
    const id = await idOf(user);
    const hostname = originOf(id, env);
    const ingress = ROUTES.map(([path, port]) => ({ hostname, path, service: `http://localhost:${port}` }));
    ingress.push({ service: "http_status:404" });
    await cloudflare(env, "PUT", `${one(tunnel.id)}/configurations`, { config: { ingress } });
    await pointAt(tunnel, hostname, env);
    host += `/${id}`;
  }
  const secret = btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(32))));
  await cloudflare(env, "PATCH", one(tunnel.id), { tunnel_secret: secret });
  if (used) await cloudflare(env, "DELETE", `${one(tunnel.id)}/connections`);
  // cloudflared's own form. Asking for the token here could give the secret of a request that came in between.
  return { host, tunnel_token: btoa(JSON.stringify({ a: env.CF_ACCOUNT, t: tunnel.id, s: secret })) };
}
