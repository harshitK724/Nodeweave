import pg from "pg";
import { env } from "./env.js";

export const pool = new pg.Pool({ connectionString: env.APP_DB_URL, max: 20 });

/**
 * Run `fn` inside a transaction with app.tenant_id / app.user_id set for THIS
 * transaction only (set_config(..., true) == SET LOCAL). Postgres RLS uses these,
 * so even a query that forgets `WHERE org_id = ...` can't see another tenant's rows.
 * Never run tenant queries on the pool directly — always go through this.
 */
export async function withTenant<T>(
  ctx: { orgId?: string; userId?: string },
  fn: (db: pg.PoolClient) => Promise<T>,
): Promise<T> {
  const client = await pool.connect();
  try {
    await client.query("BEGIN");
    await client.query(
      "SELECT set_config('app.tenant_id', $1, true), set_config('app.user_id', $2, true)",
      [ctx.orgId ?? "", ctx.userId ?? ""],
    );
    const result = await fn(client);
    await client.query("COMMIT");
    return result;
  } catch (err) {
    await client.query("ROLLBACK");
    throw err;
  } finally {
    client.release();
  }
}
