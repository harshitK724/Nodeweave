import { randomUUID } from "node:crypto";
import type { FastifyInstance } from "fastify";
import { z } from "zod";
import { hashPassword, issueTokens, requireUser, verifyPassword, verifyToken } from "../auth.js";
import { pool, withTenant } from "../db.js";

const Signup = z.object({
  email: z.string().email(),
  password: z.string().min(10),
  orgName: z.string().min(1).max(80),
});
const Login = z.object({ email: z.string().email(), password: z.string() });

export async function authRoutes(app: FastifyInstance) {
  // Creates user + first organization + owner membership in ONE transaction.
  app.post("/auth/signup", async (req, reply) => {
    const body = Signup.parse(req.body);
    const orgId = randomUUID();
    try {
      const userId = await withTenant({ orgId }, async (db) => {
        const u = await db.query(
          "INSERT INTO users (email, password_hash) VALUES ($1, $2) RETURNING id",
          [body.email, await hashPassword(body.password)],
        );
        await db.query("INSERT INTO organizations (id, name) VALUES ($1, $2)", [orgId, body.orgName]);
        await db.query("INSERT INTO memberships (user_id, org_id, role) VALUES ($1, $2, 'owner')", [u.rows[0].id, orgId]);
        return u.rows[0].id as string;
      });
      return reply.code(201).send({ userId, orgId, ...(await issueTokens(userId)) });
    } catch (e: any) {
      if (e.code === "23505") return reply.code(409).send({ error: "email already registered" });
      throw e;
    }
  });

  app.post("/auth/login", async (req, reply) => {
    const body = Login.parse(req.body);
    // users is not tenant-scoped, so the plain pool is fine here
    const { rows } = await pool.query("SELECT id, password_hash FROM users WHERE email = $1", [body.email]);
    // Same error for "no such user" and "wrong password" so emails can't be enumerated.
    if (!rows[0] || !(await verifyPassword(body.password, rows[0].password_hash))) {
      return reply.code(401).send({ error: "invalid email or password" });
    }
    return issueTokens(rows[0].id);
  });

  app.post("/auth/refresh", async (req, reply) => {
    const { refreshToken } = z.object({ refreshToken: z.string() }).parse(req.body);
    try {
      return await issueTokens(await verifyToken(refreshToken, "refresh"));
    } catch {
      return reply.code(401).send({ error: "invalid refresh token" });
    }
  });

  // Org switcher: every org the current user belongs to.
  app.get("/me/orgs", { preHandler: requireUser }, async (req) =>
    withTenant({ userId: req.userId }, async (db) =>
      (await db.query(
        `SELECT o.id, o.name, m.role FROM memberships m JOIN organizations o ON o.id = m.org_id
         WHERE m.user_id = $1 ORDER BY o.name`,
        [req.userId],
      )).rows,
    ),
  );
}
