// Tiny fetch wrapper. Tokens live in memory + localStorage for this first slice;
// Phase 4 hardening: move the refresh token to an httpOnly cookie.
let token = localStorage.getItem("nw.access") ?? "";

export function setToken(t: string) {
  token = t;
  localStorage.setItem("nw.access", t);
}
export const getToken = () => token;

export async function api<T = any>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(`/api${path}`, {
    method,
    headers: { "content-type": "application/json", ...(token && { authorization: `Bearer ${token}` }) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => null);
  if (!res.ok) throw Object.assign(new Error(data?.error ?? res.statusText), { status: res.status, data });
  return data as T;
}
