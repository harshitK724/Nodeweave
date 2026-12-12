// Phase 0 GATE TEST (PRD): "a user in org A gets 404 on every org B resource".
// Needs the gateway, engine and worker running.   Run: pnpm test:isolation
import assert from "node:assert/strict";
import { test } from "node:test";

const API = process.env.API_URL ?? "http://localhost:4000";
const uniq = Date.now();

async function call(method, path, token, body) {
  const res = await fetch(API + path, {
    method,
    headers: { "content-type": "application/json", ...(token && { authorization: `Bearer ${token}` }) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return { status: res.status, body: await res.json().catch(() => null) };
}

async function signup(name) {
  const r = await call("POST", "/auth/signup", null, {
    email: `${name}-${uniq}@test.dev`, password: "correct-horse-battery", orgName: `${name} org`,
  });
  assert.equal(r.status, 201, JSON.stringify(r.body));
  return r.body; // { userId, orgId, accessToken, refreshToken }
}

const SIMPLE = {
  schemaVersion: 1,
  nodes: [
    { id: "start", type: "trigger.manual", config: {} },
    { id: "shape", type: "transform", config: { output: { greeting: "hello {{trigger.name}}" } } },
  ],
  edges: [{ from: "start", to: "shape" }],
};

test("org A cannot see or touch anything in org B", async () => {
  const a = await signup("alice");
  const b = await signup("bob");

  // Bob builds, publishes and runs a workflow in his org.
  const wf = await call("POST", `/orgs/${b.orgId}/workflows`, b.accessToken, { name: "secret" });
  assert.equal(wf.status, 201);
  assert.equal((await call("PUT", `/orgs/${b.orgId}/workflows/${wf.body.id}/draft`, b.accessToken,
    { definition: SIMPLE, revision: 0 })).status, 200);
  assert.equal((await call("POST", `/orgs/${b.orgId}/workflows/${wf.body.id}/publish`, b.accessToken, {})).status, 200);
  const run = await call("POST", `/orgs/${b.orgId}/workflows/${wf.body.id}/runs`, b.accessToken, { name: "bob" });
  assert.equal(run.status, 202, JSON.stringify(run.body));

  // Alice tries every org-B resource, through B's org path...
  const bPaths = [
    ["GET", `/orgs/${b.orgId}/workflows`],
    ["POST", `/orgs/${b.orgId}/workflows`, { name: "x" }],
    ["GET", `/orgs/${b.orgId}/workflows/${wf.body.id}`],
    ["PUT", `/orgs/${b.orgId}/workflows/${wf.body.id}/draft`, { definition: SIMPLE, revision: 1 }],
    ["POST", `/orgs/${b.orgId}/workflows/${wf.body.id}/publish`, {}],
    ["POST", `/orgs/${b.orgId}/workflows/${wf.body.id}/runs`, {}],
    ["GET", `/orgs/${b.orgId}/runs`],
    ["GET", `/orgs/${b.orgId}/runs/${run.body.runId}`],
  ];
  for (const [m, p, body] of bPaths) {
    assert.equal((await call(m, p, a.accessToken, body)).status, 404, `${m} ${p}`);
  }
  // ...and through HER OWN org path with B's ids (this is what RLS catches).
  assert.equal((await call("GET", `/orgs/${a.orgId}/workflows/${wf.body.id}`, a.accessToken)).status, 404);
  assert.equal((await call("GET", `/orgs/${a.orgId}/runs/${run.body.runId}`, a.accessToken)).status, 404);
  assert.equal((await call("PUT", `/orgs/${a.orgId}/workflows/${wf.body.id}/draft`, a.accessToken,
    { definition: SIMPLE, revision: 1 })).status, 409); // 0 rows matched -> conflict/not found
  const aRuns = await call("POST", `/orgs/${a.orgId}/workflows/${wf.body.id}/runs`, a.accessToken, {});
  assert.equal(aRuns.status, 404);
});

test("the run actually executes end to end", async () => {
  const c = await signup("carol");
  const wf = await call("POST", `/orgs/${c.orgId}/workflows`, c.accessToken, { name: "hello" });
  await call("PUT", `/orgs/${c.orgId}/workflows/${wf.body.id}/draft`, c.accessToken, { definition: SIMPLE, revision: 0 });
  await call("POST", `/orgs/${c.orgId}/workflows/${wf.body.id}/publish`, c.accessToken, {});
  const { body } = await call("POST", `/orgs/${c.orgId}/workflows/${wf.body.id}/runs`, c.accessToken, { name: "carol" });

  let run;
  for (let i = 0; i < 40; i++) {
    run = (await call("GET", `/orgs/${c.orgId}/runs/${body.runId}`, c.accessToken)).body;
    if (["succeeded", "failed", "partial"].includes(run.status)) break;
    await new Promise((r) => setTimeout(r, 250));
  }
  assert.equal(run.status, "succeeded", JSON.stringify(run));
  const shape = run.nodes.find((n) => n.node_id === "shape");
  assert.deepEqual(shape.output, { greeting: "hello carol" });
});
