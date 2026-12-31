// The Worker "clark-hub" at clark.aston4215.com (D-HQ): gives each account its address and tunnel, sends the pushes
// of every Main PC, and passes everything else on to the Main PC it is for. It stores and logs nothing.
import { issue } from "./address.js";
import { pushKey, pushUser, Refused, userOf } from "./auth.js";
import { sendPush } from "./push.js";
import { relay } from "./relay.js";

const MAX_BODY = 4096;

async function within(limit, user) {
  if (!(await limit.limit({ key: user })).success) throw new Refused(429, "too_many");
}

async function bodyOf(request) {
  if (Number(request.headers.get("Content-Length")) > MAX_BODY) throw new Refused(413, "too_large");
  const text = await request.text();
  if (text.length > MAX_BODY) throw new Refused(413, "too_large");
  try {
    return JSON.parse(text);
  } catch {
    throw new Refused(400, "message");
  }
}

const HUB = {
  async "/hub/address"(request, env) {
    const user = await userOf(request, env);
    await within(env.ADDRESS_LIMIT, user);
    const body = await bodyOf(request);
    const given = await issue(user, body?.move === true, env);
    return Response.json({ ...given, push_key: await pushKey(user, env) });
  },
  async "/hub/push"(request, env) {
    const user = await pushUser(request, env);
    await within(env.PUSH_LIMIT, user);
    await sendPush(await bodyOf(request), env);
    return new Response(null, { status: 204 });
  },
};

export default {
  async fetch(request, env) {
    const path = new URL(request.url).pathname;
    if (!Object.hasOwn(HUB, path) || request.method !== "POST") return relay(request, env);
    let response;
    try {
      response = await HUB[path](request, env);
    } catch (e) {
      const known = e instanceof Refused;
      response = Response.json({ error: known ? e.code : "internal" }, { status: known ? e.status : 500 });
    }
    response.headers.set("Cache-Control", "no-store");
    return response;
  },
};
