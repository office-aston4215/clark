// Who is asking: the sign-in project's access token (the rules of `clark.common.hosted.Verifier.claims`, and its
// issuer), and the push key, which is the user id signed with this Worker's secret, so none has to be stored.

export class Refused extends Error {
  constructor(status, code) {
    super(code);
    this.status = status;
    this.code = code;
  }
}

const USER = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const LEEWAY = 30; // seconds of clock skew, as in hosted.py
const KEYS_FOR = 600_000;
const KEYS_AGAIN = 10_000; // an unknown key id reads the keys again, not more often than this
const encoder = new TextEncoder();
let keys = { at: 0, url: "", list: [] };

/** For the tests: the next token reads the keys again. */
export const forgetKeys = () => {
  keys = { at: 0, url: "", list: [] };
};

const refuse = (code) => {
  throw new Refused(401, code);
};

function bytes(text) {
  if (!/^[A-Za-z0-9_-]+$/.test(text)) throw new Error("not base64url");
  return Uint8Array.from(atob(text.replaceAll("-", "+").replaceAll("_", "/")), (c) => c.charCodeAt(0));
}

export const base64url = (buffer) =>
  btoa(String.fromCharCode(...new Uint8Array(buffer))).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");

const bearer = (request) => /^Bearer (\S+)$/.exec(request.headers.get("Authorization") ?? "")?.[1] ?? "";

/** Anyone can sign up in the sign-in project (it is the website's): only the owner and the people invited get further. */
function allowed(user, env) {
  if (user !== env.OWNER_ID && !(env.INVITED ?? "").split(",").some((id) => id.trim() === user))
    throw new Refused(403, "not_invited");
  return user;
}

async function readKeys(env, now) {
  const url = `${env.AUTH_URL}/auth/v1/.well-known/jwks.json`;
  const response = await fetch(url);
  if (!response.ok) throw new Refused(502, "sign_in_project");
  keys = { at: now, url: env.AUTH_URL, list: (await response.json()).keys ?? [] };
}

async function keyOf(kid, env, now) {
  const find = () => keys.list.find((k) => k.kid === kid && k.kty === "EC" && k.crv === "P-256");
  if (keys.url !== env.AUTH_URL || now - keys.at > KEYS_FOR) await readKeys(env, now);
  else if (!find() && now - keys.at > KEYS_AGAIN) await readKeys(env, now);
  const jwk = find() ?? refuse("unknown_key");
  const { kty, crv, x, y } = jwk;
  return crypto.subtle.importKey("jwk", { kty, crv, x, y }, { name: "ECDSA", namedCurve: "P-256" }, false, ["verify"]);
}

/** The user id of the request's access token; Refused otherwise. */
export async function userOf(request, env, now = Date.now()) {
  const parts = bearer(request).split(".");
  let header, claims, signature;
  try {
    if (parts.length !== 3) throw new Error("not a token");
    [header, claims] = parts.slice(0, 2).map((p) => JSON.parse(new TextDecoder().decode(bytes(p))));
    signature = bytes(parts[2]);
    if (header.alg !== "ES256" || !claims) throw new Error("not a token of the project");
  } catch {
    refuse("malformed");
  }
  const key = await keyOf(header.kid, env, now);
  const signed = encoder.encode(`${parts[0]}.${parts[1]}`);
  if (!(await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, key, signature, signed))) refuse("bad_signature");
  if (!(typeof claims.exp === "number" && claims.exp + LEEWAY > now / 1000)) refuse("expired");
  if (claims.iss !== `${env.AUTH_URL}/auth/v1`) refuse("issuer");
  if (![claims.aud].flat().includes("authenticated")) refuse("audience");
  if (claims.client_id) refuse("oauth_client");
  if (claims.aal !== "aal2") refuse(claims.aal ? "aal1" : "no_aal");
  if (!USER.test(claims.sub ?? "")) refuse("malformed");
  return allowed(claims.sub, env);
}

const pushSecret = (env) =>
  crypto.subtle.importKey("raw", encoder.encode(env.PUSH_SECRET), { name: "HMAC", hash: "SHA-256" }, false, [
    "sign",
    "verify",
  ]);
const pushText = (user) => encoder.encode(`push:${user}`);

export async function pushKey(user, env) {
  return `v1.${user}.${base64url(await crypto.subtle.sign("HMAC", await pushSecret(env), pushText(user)))}`;
}

/** The user a push key was made for; Refused otherwise. */
export async function pushUser(request, env) {
  const [version, user, signature, more] = bearer(request).split(".");
  let good = false;
  try {
    good =
      version === "v1" && more === undefined && USER.test(user) &&
      (await crypto.subtle.verify("HMAC", await pushSecret(env), bytes(signature), pushText(user)));
  } catch {
    // not a key: refused below
  }
  if (!good) refuse("bad_key");
  return allowed(user, env);
}
