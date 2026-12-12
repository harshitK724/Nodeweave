import { SignJWT } from "jose";
import { env } from "./env.js";

const key = new TextEncoder().encode(env.INTERNAL_JWT_SECRET);

/** Gateway -> engine call with a 60-second internal JWT carrying tenant_id + user_id. */
export async function callEngine<T = any>(
  path: string,
  body: unknown,
  ctx: { orgId: string; userId?: string },
): Promise<{ status: number; data: T }> {
  const token = await new SignJWT({ tenant_id: ctx.orgId, user_id: ctx.userId })
    .setProtectedHeader({ alg: "HS256" })
    .setAudience("engine")
    .setExpirationTime("60s")
    .sign(key);
  const res = await fetch(`${env.ENGINE_URL}${path}`, {
    method: "POST",
    headers: { "content-type": "application/json", authorization: `Bearer ${token}` },
    body: JSON.stringify(body),
  });
  return { status: res.status, data: (await res.json()) as T };
}
