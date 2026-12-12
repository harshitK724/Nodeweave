import type { FastifyInstance } from "fastify";
import { Redis } from "ioredis";
import { requireRole, requireUser } from "../auth.js";
import { withTenant } from "../db.js";
import { env } from "../env.js";

type Params = { orgId: string; runId: string };

export async function runRoutes(app: FastifyInstance) {
  app.addHook("preHandler", requireUser);

  app.get("/orgs/:orgId/runs", { preHandler: requireRole("viewer") }, async (req) =>
    withTenant({ orgId: req.org!.id, userId: req.userId }, async (db) =>
      (await db.query(
        `SELECT id, workflow_version_id, status, trigger_type, started_at, finished_at, error
         FROM runs ORDER BY started_at DESC LIMIT 50`,
      )).rows,
    ),
  );

  app.get("/orgs/:orgId/runs/:runId", { preHandler: requireRole("viewer") }, async (req, reply) => {
    const { runId } = req.params as Params;
    const result = await withTenant({ orgId: req.org!.id, userId: req.userId }, async (db) => {
      const run = (await db.query("SELECT * FROM runs WHERE id = $1", [runId])).rows[0];
      if (!run) return null;
      const nodes = (await db.query(
        `SELECT node_id, attempt, status, input, output, error, started_at, duration_ms
         FROM node_runs WHERE run_id = $1 ORDER BY started_at, attempt`, [runId],
      )).rows;
      return { ...run, nodes };
    });
    return result ?? reply.code(404).send({ error: "not found" });
  });

  // Live node-status stream: Redis pub/sub -> WebSocket (PRD Phase 3; the UI also polls as fallback).
  app.get("/orgs/:orgId/runs/:runId/stream",
    { websocket: true, preHandler: requireRole("viewer") },
    async (socket, req) => {
      const { runId } = req.params as Params;
      const exists = await withTenant({ orgId: req.org!.id, userId: req.userId }, async (db) =>
        (await db.query("SELECT 1 FROM runs WHERE id = $1", [runId])).rowCount);
      if (!exists) return socket.close(4404, "not found");

      const sub = new Redis(env.REDIS_URL);  // a subscriber connection can't run other commands
      await sub.subscribe(`run:${runId}`);
      sub.on("message", (_ch, msg) => socket.send(msg));
      socket.on("close", () => sub.quit());
    });
}
