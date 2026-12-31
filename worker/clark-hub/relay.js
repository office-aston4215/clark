// PUBLIC_HOST/<id>/... goes to that person's tunnel without the id, PUBLIC_HOST/... to the owner's.
import { ID, idOf, originOf } from "./address.js";

const OPEN = /^\/(devices$|hooks\/|ui$|ui\/)/; // what a person's tunnel serves (address.js ROUTES)
const OWNER_OPEN = /^\/(devices$|hooks\/|ui$|ui\/|mem$|mem\/)/;
const ESCAPED = /%2e|%2f|%5c/i; // a dot or slash the Main PC could read as another path than the one checked here

/** Null for a path that leads to nobody. */
async function target(url, env) {
  if (ESCAPED.test(url.pathname)) return null;
  const [, id] = url.pathname.split("/", 2);
  const theirs = ID.test(id);
  const path = theirs ? url.pathname.slice(id.length + 1) : url.pathname;
  if (!(theirs ? OPEN : OWNER_OPEN).test(path)) return null;
  return `https://${originOf(theirs ? id : await idOf(env.OWNER_ID), env)}${path}${url.search}`;
}

export async function relay(request, env) {
  const to = await target(new URL(request.url), env);
  if (!to) return new Response("Not found", { status: 404 });
  let response = null;
  try {
    // Within one zone this goes straight to the tunnel, past every Worker, and CF-Connecting-IP stays the caller's
    // (not with the flag global_fetch_strictly_public: see wrangler.toml).
    response = await fetch(new Request(new Request(to, request), { redirect: "manual" }));
  } catch {
    // no such host: as a tunnel that is off
  }
  if (!response || response.status === 530) return new Response("The Main PC did not answer.", { status: 502 });
  if (response.status === 101) return response; // a copy would lose the socket
  // Every Main PC answers under one origin: none may set a cookie or a service worker over another's pages.
  const answer = new Response(response.body, response);
  answer.headers.delete("Set-Cookie");
  answer.headers.delete("Service-Worker-Allowed");
  return answer;
}
