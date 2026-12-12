import nodeTypes from "@nodeweave/shared-schema/node-types.json";
import {
  Background, Controls, Handle, MiniMap, Position, ReactFlow, type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { useEffect, useRef, useState } from "react";
import { create } from "zustand";
import { api, getToken } from "./api";
import { fromDefinition, toDefinition, useCanvas, type NwNode } from "./store";

type Spec = { label: string; inputs: string[]; outputs: string[]; config: any };
const TYPES = nodeTypes as Record<string, Spec>;
const STATUS_COLORS: Record<string, string> = {
  running: "#3b82f6", retrying: "#f59e0b", succeeded: "#16a34a", failed: "#dc2626", skipped: "#9ca3af",
};

// ---- one custom node component for every node type; ports come from the registry ----
function NwNodeView({ id, data, selected }: NodeProps<NwNode>) {
  const spec = TYPES[data.type];
  const status = useRunStatus((s) => s[id]);
  return (
    <div className="nw-node" style={{ borderColor: STATUS_COLORS[status] ?? (selected ? "#111" : "#d4d4d8") }}>
      {spec.inputs.map((p) => <Handle key={p} id={p} type="target" position={Position.Left} />)}
      <div className="nw-node-type">{spec.label}</div>
      <div className="nw-node-id">{id}{status ? ` · ${status}` : ""}</div>
      {spec.outputs.map((p, i) => (
        <Handle key={p} id={p} type="source" position={Position.Right}
          style={{ top: `${((i + 1) / (spec.outputs.length + 1)) * 100}%` }} title={p} />
      ))}
      {spec.outputs.length > 1 && <div className="nw-ports">{spec.outputs.join(" / ")}</div>}
    </div>
  );
}
const NODE_TYPES = { nw: NwNodeView };

// Node status for the live run view (tiny store shared with the node component)
const useRunStatus = create<Record<string, string>>(() => ({}));

// ---- config form generated from each node type's JSON Schema (FR-4) ------------------
function ConfigForm({ node }: { node: NwNode }) {
  const update = useCanvas((s) => s.updateConfig);
  const schema = TYPES[node.data.type].config;
  const cfg = node.data.config;
  const set = (k: string, v: unknown) => update(node.id, { ...cfg, [k]: v });
  return (
    <div className="nw-form">
      <h3>{node.id} <small>{node.data.type}</small></h3>
      {Object.entries<any>(schema.properties ?? {}).map(([key, prop]) => {
        const label = `${prop.title ?? key}${schema.required?.includes(key) ? " *" : ""}`;
        const value = cfg[key] ?? prop.default ?? "";
        if (prop.enum) return (
          <label key={key}>{label}
            <select value={String(value)} onChange={(e) => set(key, e.target.value)}>
              {prop.enum.map((o: string) => <option key={o}>{o}</option>)}
            </select></label>);
        if (prop.type === "string") return (
          <label key={key}>{label}
            <textarea rows={key === "prompt" ? 5 : 2} value={String(value)} onChange={(e) => set(key, e.target.value)} />
          </label>);
        if (prop.type === "number" || prop.type === "integer") return (
          <label key={key}>{label}
            <input type="number" value={value as number} onChange={(e) => set(key, Number(e.target.value))} /></label>);
        return <JsonField key={key} label={label} value={cfg[key]} onChange={(v) => set(key, v)} />;
      })}
    </div>
  );
}

function JsonField({ label, value, onChange }: { label: string; value: unknown; onChange: (v: unknown) => void }) {
  const [text, setText] = useState(JSON.stringify(value ?? null, null, 2));
  const [bad, setBad] = useState(false);
  return (
    <label>{label} (JSON)
      <textarea rows={5} className={bad ? "bad" : ""} value={text} onChange={(e) => {
        setText(e.target.value);
        try { onChange(JSON.parse(e.target.value)); setBad(false); } catch { setBad(true); }
      }} />
    </label>
  );
}

// ---- the page -----------------------------------------------------------------------
export function Builder({ orgId, workflowId, onBack }: { orgId: string; workflowId: string; onBack: () => void }) {
  const c = useCanvas();
  const [revision, setRevision] = useState(0);
  const [msg, setMsg] = useState("");
  const [errors, setErrors] = useState<any[]>([]);
  const ws = useRef<WebSocket | null>(null);
  const base = `/orgs/${orgId}/workflows/${workflowId}`;

  useEffect(() => {
    api("GET", base).then((wf) => { c.load(fromDefinition(wf.draft)); setRevision(wf.draft_revision); });
    useRunStatus.setState({}, true);
    return () => ws.current?.close();
  }, [workflowId]);

  // Ctrl/Cmd+Z, Shift+Ctrl/Cmd+Z
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z" && !(e.target instanceof HTMLTextAreaElement)) {
        e.preventDefault(); e.shiftKey ? c.redo() : c.undo();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  async function save() {
    try {
      const r = await api("PUT", `${base}/draft`, { definition: toDefinition(c.nodes, c.edges), revision });
      setRevision(r.revision); setMsg("Draft saved");
    } catch (e: any) { setMsg(e.message); }
  }

  async function publish() {
    await save();
    try {
      const v = await api("POST", `${base}/publish`);
      setErrors([]); setMsg(`Published v${v.version}`);
    } catch (e: any) { setErrors(e.data?.errors ?? []); setMsg(e.message); }
  }

  async function run() {
    useRunStatus.setState({}, true);
    const { runId } = await api("POST", `${base}/runs`, { name: "world" });
    setMsg(`Run ${runId.slice(0, 8)} queued`);
    // Live updates over WebSocket...
    ws.current?.close();
    const proto = location.protocol === "https:" ? "wss" : "ws";
    ws.current = new WebSocket(`${proto}://${location.host}/api/orgs/${orgId}/runs/${runId}/stream?token=${getToken()}`);
    ws.current.onmessage = (ev) => {
      const e = JSON.parse(ev.data);
      if (e.type === "node.status") useRunStatus.setState({ [e.nodeId]: e.status });
      if (e.type === "run.status") setMsg(`Run ${e.status}`);
    };
    // ...plus polling as the fallback the PRD asks for (proxies sometimes eat WebSockets).
    for (let i = 0; i < 120; i++) {
      await new Promise((r) => setTimeout(r, i < 10 ? 500 : 5000));
      const r = await api("GET", `/orgs/${orgId}/runs/${runId}`);
      useRunStatus.setState(Object.fromEntries(r.nodes.map((n: any) => [n.node_id, n.status])));
      if (!["queued", "running"].includes(r.status)) {
        setMsg(`Run ${r.status}${r.error ? `: ${r.error}` : ""}`);
        console.table(r.nodes.map((n: any) => ({ node: n.node_id, status: n.status, output: JSON.stringify(n.output) })));
        break;
      }
    }
  }

  const selected = c.nodes.find((n) => n.id === c.selectedId);
  return (
    <div className="builder">
      <aside className="palette">
        <button onClick={onBack}>← Workflows</button>
        <h4>Add node</h4>
        {Object.entries(TYPES).map(([type, spec]) => (
          <button key={type} onClick={() => c.addNode(type, {})}>{spec.label}</button>
        ))}
        <hr />
        <button onClick={c.undo}>Undo</button> <button onClick={c.redo}>Redo</button>
        <hr />
        <button onClick={save}>Save draft</button>
        <button onClick={publish}>Publish</button>
        <button onClick={run}>Run ▶</button>
        <p className="msg">{msg}</p>
        {errors.map((e, i) => <p key={i} className="err">{e.code}: {e.message}</p>)}
      </aside>
      <main>
        <ReactFlow
          nodes={c.nodes} edges={c.edges} nodeTypes={NODE_TYPES}
          onNodesChange={c.onNodesChange} onEdgesChange={c.onEdgesChange} onConnect={c.onConnect}
          onNodeClick={(_, n) => c.select(n.id)} onPaneClick={() => c.select(null)}
          snapToGrid snapGrid={[16, 16]} fitView
        >
          <Background /><Controls /><MiniMap />
        </ReactFlow>
      </main>
      <aside className="inspector">{selected ? <ConfigForm key={selected.id} node={selected} /> : <p>Select a node</p>}</aside>
    </div>
  );
}
