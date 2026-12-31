// One push through the owner's Firebase project. The app is built for that project only, so every Main PC's pushes
// go through it; the message's form is fixed here (as in `clark.notifier.fcm`), and nothing of it is logged.
import { base64url, Refused } from "./auth.js";

const TOKEN_URL = "https://oauth2.googleapis.com/token";
const SCOPE = "https://www.googleapis.com/auth/firebase.messaging";
let access = { token: "", ends: 0 };

/** The next push asks Google for a new access token. */
export const forgetAccess = () => {
  access = { token: "", ends: 0 };
};

const encoded = (value) => base64url(new TextEncoder().encode(JSON.stringify(value)));

async function accessToken(account) {
  const now = Math.floor(Date.now() / 1000);
  if (access.ends > now) return access.token;
  const der = Uint8Array.from(atob(account.private_key.replace(/-----[^-]+-----|\s/g, "")), (c) => c.charCodeAt(0));
  const rsa = { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" };
  const key = await crypto.subtle.importKey("pkcs8", der, rsa, false, ["sign"]);
  const claims = { iss: account.client_email, scope: SCOPE, aud: TOKEN_URL, iat: now, exp: now + 3600 };
  const text = `${encoded({ alg: "RS256", typ: "JWT", kid: account.private_key_id })}.${encoded(claims)}`;
  const signature = await crypto.subtle.sign(rsa.name, key, new TextEncoder().encode(text));
  const response = await fetch(TOKEN_URL, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "urn:ietf:params:oauth:grant-type:jwt-bearer",
      assertion: `${text}.${base64url(signature)}`,
    }).toString(),
  });
  if (!response.ok) throw new Refused(502, "fcm");
  const { access_token: token, expires_in: seconds } = await response.json();
  access = { token, ends: now + seconds - 60 };
  return token;
}

/** `{token, data, priority}` and nothing else, or Refused(400). */
function checked(message) {
  const { token, data, priority, ...more } = message ?? {};
  const good =
    typeof token === "string" && token &&
    data && typeof data === "object" && !Array.isArray(data) &&
    Object.values(data).every((v) => typeof v === "string") &&
    ["high", "normal"].includes(priority) &&
    !Object.keys(more).length;
  if (!good) throw new Refused(400, "message");
  return { token, data, android: { priority, collapse_key: "clark" } };
}

export async function sendPush(message, env) {
  const body = JSON.stringify({ message: checked(message) });
  const account = JSON.parse(env.FCM_ACCOUNT);
  const response = await fetch(`https://fcm.googleapis.com/v1/projects/${account.project_id}/messages:send`, {
    method: "POST",
    headers: { Authorization: `Bearer ${await accessToken(account)}`, "Content-Type": "application/json" },
    body,
  });
  if (response.ok) return;
  if (response.status === 401) forgetAccess();
  const said = await response.json().catch(() => null);
  if (said?.error?.details?.some((d) => d.errorCode === "UNREGISTERED")) throw new Refused(410, "UNREGISTERED");
  throw new Refused(502, "fcm");
}
