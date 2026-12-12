import type { FastifyInstance } from "fastify";
import { z } from "zod";
import { requireRole, requireUser } from "../auth.js";
import { withTenant } from "../db.js";
import { callEngine } from "../engine.js";

// Light shape check here; the engine does the deep graph validation on publish.
const Definition = z.object({
  schemaVersion: z.literal(1),
  nodes: z.array(z.object({ id: z.string(), type: z.string(), config: z.record(z.any()) }).passthrough()).max(200),
  edges: z.array(z.object({ from: z.string(), to: z.string() }).passthrough()),
  settings: z.record(z.any()).optional(),
});

type Params = { orgId: string; id: string };

export async function workflowRoutes(app: FastifyInstance) {
  app.addHook("preHandler", requireUser);
  const ctx = (req: any) => ({ orgId: req.org.id as string, userId: req.userId as string });

  app.get("/orgs/:orgId/workflows", { preHandler: requireRole("viewer") }, async (req) =>
    withTenant(ctx(req), async (db) =>
      (await db.query(
        `SELECT id, name, active_version_id, updated_at FROM workflows
         WHERE deleted_at IS NULL ORDER BY updated_at DESC`,   // no org_id filter needed: RLS
      )).rows,
    ),
  );

  app.post("/orgs/:orgId/workflows", { preHandler: requireRole("editor") }, async (req, reply) => {
    const { name } = z.object({ name: z.string().min(1).max(120) }).parse(req.body);
    const row = await withTenant(ctx(req), async (db) =>
      (await db.query("INSERT INTO workflows (org_id, name) VALUES ($1, $2) RETURNING *", [req.org!.id, name])).rows[0],
    );
    return reply.code(201).send(row);
  });

  app.get("/orgs/:orgId/workflows/:id", { preHandler: requireRole("viewer") }, async (req, reply) => {
    const { id } = req.params as Params;
    const row = await withTenant(ctx(req), async (db) =>
      (await db.query("SELECT * FROM workflows WHERE id = $1 AND deleted_at IS NULL", [id])).rows[0],
    );
    return row ?? reply.code(404).send({ error: "not found" });
  });

  // Save draft with optimistic locking: client sends the revision it loaded.
  app.put("/orgs/:orgId/workflows/:id/draft", { preHandler: requireRole("editor") }, async (req, reply) => {
    const { id } = req.params as Params;
    const body = z.object({ definition: Definition, revision: z.number().int() }).parse(req.body);
    const row = await withTenant(ctx(req), async (db) =>
      (await db.query(
        `UPDATE workflows SET draft = $1::jsonb, draft_revision = draft_revision + 1, updated_at = now()
         WHERE id = $2 AND draft_revision = $3 AND deleted_at IS NULL RETURNING draft_revision`,
        [JSON.stringify(body.definition), id, body.revision],
      )).rows[0],
    );
    if (!row) return reply.code(409).send({ error: "draft changed since you loaded it (or not found)" });
    return { revision: row.draft_revision };
  });

  app.post("/orgs/:orgId/workflows/:id/publish", { preHandler: requireRole("editor") }, async (req, reply) => {
    const { id } = req.params as Params;
    const wf = await withTenant(ctx(req), async (db) =>
      (await db.query("SELECT draft FROM workflows WHERE id = $1 AND deleted_at IS NULL", [id])).rows[0],
    );
    if (!wf) return reply.code(404).send({ error: "not found" });

    const { data } = await callEngine<{ errors: unknown[]; compiled: unknown }>(
      "/internal/validate", { definition: wf.draft }, ctx(req),
    );
    if (data.errors.length) return reply.code(422).send({ errors: data.errors });

    return withTenant(ctx(req), async (db) => {
      const v = await db.query(
        `INSERT INTO workflow_versions (org_id, workflow_id, version, definition, compiled)
         SELECT $1, $2, COALESCE(MAX(version), 0) + 1, $3::jsonb, $4::jsonb
         FROM workflow_versions WHERE workflow_id = $2
         RETURNING id, version`,
        [req.org!.id, id, JSON.stringify(wf.draft), JSON.stringify(data.compiled)],
      );
      await db.query("UPDATE workflows SET active_version_id = $1 WHERE id = $2", [v.rows[0].id, id]);
      return v.rows[0];
    });
  });

  // Manual / API trigger. Never waits for the run: returns 202 + runId immediately.
  app.post("/orgs/:orgId/workflows/:id/runs", { preHandler: requireRole("editor") }, async (req, reply) => {
    const { id } = req.params as Params;
    const payload = z.record(z.any()).default({}).parse(req.body ?? {});
    const { status, data } = await callEngine(
      "/internal/runs", { workflowId: id, triggerType: "manual", payload }, ctx(req),
    );
    return reply.code(status).send(data);
  });
}
