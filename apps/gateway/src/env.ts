import { z } from "zod";

// Fail fast at boot if config is missing, instead of failing on the first request.
const Env = z.object({
  APP_DB_URL: z.string().url(),
  REDIS_URL: z.string(),
  JWT_SECRET: z.string().min(32),
  INTERNAL_JWT_SECRET: z.string().min(32),
  ENGINE_URL: z.string().url(),
  WEB_ORIGIN: z.string().default("http://localhost:5173"),
  GATEWAY_PORT: z.coerce.number().default(4000),
});

export const env = Env.parse(process.env);
