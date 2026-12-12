import {
  addEdge, applyEdgeChanges, applyNodeChanges,
  type Connection, type Edge, type EdgeChange, type Node, type NodeChange,
} from "@xyflow/react";
import { create } from "zustand";

export type NwNodeData = { type: string; config: Record<string, unknown> };
export type NwNode = Node<NwNodeData>;
type Snapshot = { nodes: NwNode[]; edges: Edge[] };

type State = Snapshot & {
  past: Snapshot[];
  future: Snapshot[];
  selectedId: string | null;
  load: (s: Snapshot) => void;
  onNodesChange: (c: NodeChange<NwNode>[]) => void;
  onEdgesChange: (c: EdgeChange[]) => void;
  onConnect: (c: Connection) => void;
  addNode: (type: string, config: Record<string, unknown>) => void;
  updateConfig: (id: string, config: Record<string, unknown>) => void;
  select: (id: string | null) => void;
  undo: () => void;
  redo: () => void;
};

export const useCanvas = create<State>((set, get) => {
  // Save an undo point before every structural change (not on every drag frame).
  const checkpoint = () => {
    const { nodes, edges, past } = get();
    set({ past: [...past.slice(-49), { nodes, edges }], future: [] });
  };
  return {
    nodes: [], edges: [], past: [], future: [], selectedId: null,
    load: (s) => set({ ...s, past: [], future: [], selectedId: null }),
    onNodesChange: (changes) => {
      if (changes.some((c) => c.type === "remove")) checkpoint();
      set({ nodes: applyNodeChanges(changes, get().nodes) });
    },
    onEdgesChange: (changes) => {
      if (changes.some((c) => c.type === "remove")) checkpoint();
      set({ edges: applyEdgeChanges(changes, get().edges) });
    },
    onConnect: (c) => {
      checkpoint();
      set({ edges: addEdge({ ...c, id: `${c.source}:${c.sourceHandle}->${c.target}` }, get().edges) });
    },
    addNode: (type, config) => {
      checkpoint();
      const base = type.split(".").pop()!.replace(/[^a-zA-Z]/g, "");
      let i = 1;
      while (get().nodes.some((n) => n.id === `${base}${i}`)) i++;
      const id = `${base}${i}`;
      const position = { x: 80 + get().nodes.length * 40, y: 80 + get().nodes.length * 60 };
      set({ nodes: [...get().nodes, { id, type: "nw", position, data: { type, config } }], selectedId: id });
    },
    updateConfig: (id, config) =>
      set({ nodes: get().nodes.map((n) => (n.id === id ? { ...n, data: { ...n.data, config } } : n)) }),
    select: (id) => set({ selectedId: id }),
    undo: () => {
      const { past, nodes, edges, future } = get();
      if (!past.length) return;
      set({ ...past[past.length - 1], past: past.slice(0, -1), future: [{ nodes, edges }, ...future] });
    },
    redo: () => {
      const { past, nodes, edges, future } = get();
      if (!future.length) return;
      set({ ...future[0], future: future.slice(1), past: [...past, { nodes, edges }] });
    },
  };
});

// ---- canvas <-> WorkflowDefinition (the JSON the engine understands) ----------------
export function toDefinition(nodes: NwNode[], edges: Edge[]) {
  return {
    schemaVersion: 1 as const,
    nodes: nodes.map((n) => ({ id: n.id, type: n.data.type, config: n.data.config, position: n.position })),
    edges: edges.map((e) => ({
      from: e.source, to: e.target,
      ...(e.sourceHandle && e.sourceHandle !== "out" && { fromPort: e.sourceHandle }),
    })),
    settings: {},
  };
}

export function fromDefinition(def: any): Snapshot {
  return {
    nodes: (def.nodes ?? []).map((n: any, i: number) => ({
      id: n.id, type: "nw", position: n.position ?? { x: 80, y: 80 + i * 100 },
      data: { type: n.type, config: n.config ?? {} },
    })),
    edges: (def.edges ?? []).map((e: any) => ({
      id: `${e.from}:${e.fromPort ?? "out"}->${e.to}`, source: e.from, target: e.to,
      sourceHandle: e.fromPort ?? "out", targetHandle: "in",
    })),
  };
}
