import { useEffect, useState } from "react";
import { api, getToken, setToken } from "./api";
import { Builder } from "./Builder";

function AuthForm({ onDone }: { onDone: () => void }) {
  const [mode, setMode] = useState<"login" | "signup">("signup");
  const [form, setForm] = useState({ email: "", password: "", orgName: "" });
  const [err, setErr] = useState("");
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    try {
      const r = await api("POST", `/auth/${mode}`, mode === "login" ? { email: form.email, password: form.password } : form);
      setToken(r.accessToken);
      onDone();
    } catch (e: any) { setErr(e.message); }
  }
  return (
    <form className="auth" onSubmit={submit}>
      <h1>Nodeweave</h1>
      <input placeholder="Email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} />
      <input placeholder="Password (10+ chars)" type="password" value={form.password}
        onChange={(e) => setForm({ ...form, password: e.target.value })} />
      {mode === "signup" && <input placeholder="Organization name" value={form.orgName}
        onChange={(e) => setForm({ ...form, orgName: e.target.value })} />}
      <button type="submit">{mode === "signup" ? "Create account" : "Sign in"}</button>
      <a onClick={() => setMode(mode === "login" ? "signup" : "login")}>
        {mode === "login" ? "Need an account? Sign up" : "Have an account? Sign in"}</a>
      {err && <p className="err">{err}</p>}
    </form>
  );
}

export function App() {
  const [authed, setAuthed] = useState(!!getToken());
  const [orgs, setOrgs] = useState<any[]>([]);
  const [orgId, setOrgId] = useState("");
  const [workflows, setWorkflows] = useState<any[]>([]);
  const [open, setOpen] = useState<string | null>(null);

  useEffect(() => {
    if (!authed) return;
    api("GET", "/me/orgs")
      .then((o) => { setOrgs(o); setOrgId(o[0]?.id ?? ""); })
      .catch(() => setAuthed(false)); // expired token -> back to login (refresh flow: Phase 1)
  }, [authed]);

  useEffect(() => { if (orgId) api("GET", `/orgs/${orgId}/workflows`).then(setWorkflows); }, [orgId, open]);

  if (!authed) return <AuthForm onDone={() => setAuthed(true)} />;
  if (open) return <Builder orgId={orgId} workflowId={open} onBack={() => setOpen(null)} />;

  return (
    <div className="list">
      <header>
        <select value={orgId} onChange={(e) => setOrgId(e.target.value)}>
          {orgs.map((o) => <option key={o.id} value={o.id}>{o.name} ({o.role})</option>)}
        </select>
        <button onClick={() => { setToken(""); setAuthed(false); }}>Sign out</button>
      </header>
      <button onClick={async () => {
        const name = prompt("Workflow name");
        if (name) setOpen((await api("POST", `/orgs/${orgId}/workflows`, { name })).id);
      }}>+ New workflow</button>
      {workflows.length === 0 && <p>No workflows yet.</p>}
      <ul>{workflows.map((w) => (
        <li key={w.id}><a onClick={() => setOpen(w.id)}>{w.name}</a> {w.active_version_id ? "· published" : "· draft"}</li>
      ))}</ul>
    </div>
  );
}
