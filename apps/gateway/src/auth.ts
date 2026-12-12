import { randomBytes, scrypt as _scrypt, timingSafeEqual } from "node:crypto";
import { promisify } from "node:util";
import type { FastifyReply, FastifyRequest } from "fastify";
import { jwtVerify, SignJWT } from "jose";
import { withTenant } from "./db.js";
import { env } from "./env.js";

const scrypt = promisify(_scrypt) as (pw: string, salt: Buffer, len: number) => Promise<Buffer>;
const key = new TextEncoder().encode(env.JWT_SECRET);

// --- passwords (scrypt is built into Node: no native build step) -------------------
export async function hashPassword(pw: string): Promise<string> {
  const salt = randomBytes(16);
  const hash = await scrypt(pw, salt, 64);
  return `scrypt$${salt.toString("base64")}$${hash.toString("base64")}`;
}

export async function verifyPassword(pw: string, stored: string | null): Promise<boolean> {
  if (!stored) return false;
  const [, saltB64, hashB64] = stored.split("$");
  const expected = Buffer.from(hashB64, "base64");
  const actual = await scrypt(pw, Buffer.from(saltB64, "base64"), expected.length);
  return timingSafeEqual(actual, expected);
}

// --- tokens --------------------------------------------------------------------------
// Access: 15 min, sent on every request. Refresh: 30 days, only used at /auth/refresh.
// Phase 0 follow-up: store refresh-token ids in a table so they can be rotated/revoked.
export async function issueTokens(userId: string) {
  const accessToken = await new SignJWT({ typ: "access" })
    .setProtectedHeader({ alg: "HS256" }).setSubject(userId).setIssuedAt().setExpirationTime("15m").sign(key);
  const refreshToken = await new SignJWT({ typ: "refresh" })
    .setProtectedHeader({ alg: "HS256" }).setSubject(userId).setIssuedAt().setExpirationTime("30d").sign(key);
  return { accessToken, refreshToken };
}

export async function verifyToken(token: string, typ: "access" | "refresh"): Promise<string> {
  const { payload } = await jwtVerify(token, key, { algorithms: ["HS256"] });
  if (payload.typ !== typ || !payload.sub) throw new Error("wrong token type");
  return payload.sub;
}

declare module "fastify" {
  interface FastifyRequest {
    userId?: string;
    org?: { id: string; role: Role };
  }
}

// --- request guards ------------------------------------------------------------------
export async function requireUser(req: FastifyRequest, reply: FastifyReply) {
  const header = req.headers.authorization;
  // Browsers can't set headers on a WebSocket, so the stream endpoint accepts ?token=
  const token = header?.startsWith("Bearer ") ? header.slice(7) : (req.query as any)?.token;
  if (!token) return reply.code(401).send({ error: "missing token" });
  try {
    req.userId = await verifyToken(token, "access");
  } catch {
    return reply.code(401).send({ error: "invalid or expired token" });
  }
}

export type Role = "viewer" | "editor" | "admin" | "owner";
const RANK: Record<Role, number> = { viewer: 0, editor: 1, admin: 2, owner: 3 };

/** Wall #1: membership + role check. Non-members get 404 (not 403) so org ids can't be probed. */
export function requireRole(min: Role) {
  return async (req: FastifyRequest, reply: FastifyReply) => {
    const { orgId } = req.params as { orgId: string };
    if (!/^[0-9a-f-]{36}$/i.test(orgId)) return reply.code(404).send({ error: "not found" });
    const row = await withTenant({ userId: req.userId }, async (db) =>
      (await db.query("SELECT role FROM memberships WHERE org_id=$1 AND user_id=$2", [orgId, req.userId])).rows[0],
    );
    if (!row) return reply.code(404).send({ error: "not found" });
    if (RANK[row.role as Role] < RANK[min]) return reply.code(403).send({ error: `requires ${min}` });
    req.org = { id: orgId, role: row.role };
  };
}
