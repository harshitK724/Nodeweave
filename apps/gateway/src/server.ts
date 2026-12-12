import cors from "@fastify/cors";
import websocket from "@fastify/websocket";
import Fastify from "fastify";
import { ZodError } from "zod";
import { env } from "./env.js";
import { authRoutes } from "./routes/auth.js";
import { runRoutes } from "./routes/runs.js";
import { workflowRoutes } from "./routes/workflows.js";

const app = Fastify({
  logger: process.env.NODE_ENV === "production" ? true : { transport: { target: "pino-pretty" } },
});

await app.register(cors, { origin: env.WEB_ORIGIN, credentials: true });
await app.register(websocket);

app.setErrorHandler((err, req, reply) => {
  if (err instanceof ZodError) return reply.code(400).send({ error: "invalid body", issues: err.issues });
  req.log.error(err);
  return reply.code(500).send({ error: "internal error" });
});

app.get("/health", async () => ({ ok: true }));
await app.register(authRoutes);
await app.register(workflowRoutes);
await app.register(runRoutes);

await app.listen({ port: env.GATEWAY_PORT, host: "0.0.0.0" });
