// Helpers that let the form and the YAML editor share one source of truth: the YAML text.
// Form edits are applied to the parsed YAML document and written back, so comments survive.
import { Document, LineCounter, isNode, isScalar, parseDocument, type Node } from "yaml";

export type SpecPath = (string | number)[];

export interface StateFieldData {
  name?: string;
  type?: string;
  initial?: unknown;
  values?: unknown[];
  max_length?: number;
  min?: number;
  max?: number;
}

export interface RobustnessData {
  oversized_write?: boolean;
  short_payloads?: boolean;
  unknown_commands?: number;
  write_access?: boolean;
  concurrent_clients?: number;
}

export interface CommandData {
  name?: string;
  kind?: string;
  field?: string;
  value?: unknown;
}

export interface SpecData {
  name?: string;
  description?: string;
  path?: string;
  permissions?: string;
  state?: StateFieldData[];
  read?: { format?: string };
  write?: { target?: string | null } | null;
  commands?: CommandData[];
  robustness?: RobustnessData | null;
}

export interface Parsed {
  doc: Document;
  data: SpecData | null;
  /** YAML syntax problems, already located. */
  syntaxErrors: { message: string; line: number; col: number }[];
}

export function parseSpec(text: string): Parsed {
  const lineCounter = new LineCounter();
  const doc = parseDocument(text, { lineCounter, prettyErrors: false });
  const syntaxErrors = doc.errors.map((e) => {
    const pos = lineCounter.linePos(e.pos[0]);
    return { message: e.message.split("\n")[0], line: pos.line, col: pos.col };
  });
  let data: SpecData | null = null;
  if (syntaxErrors.length === 0) {
    const js = doc.toJS();
    data = js && typeof js === "object" && !Array.isArray(js) ? (js as SpecData) : null;
  }
  return { doc, data, syntaxErrors };
}

const toText = (doc: Document) => doc.toString({ lineWidth: 0, flowCollectionPadding: false });

/** Set a value in the YAML text, keeping everything else (including comments) as it was. */
export function setIn(text: string, path: SpecPath, value: unknown): string {
  const doc = parseDocument(text);
  if (value === undefined || value === null) {
    if (doc.hasIn(path)) doc.deleteIn(path);
  } else {
    const existing = doc.getIn(path, true);
    if (isScalar(existing) && typeof value !== "object") {
      existing.value = value;
    } else {
      const node = doc.createNode(value);
      if (Array.isArray(value) && isNode(node)) (node as Node & { flow?: boolean }).flow = true;
      doc.setIn(path, node);
    }
  }
  return toText(doc);
}

/** Append an item to a list, creating the list if it does not exist. */
export function addItem(text: string, path: SpecPath, item: Record<string, unknown>): string {
  const doc = parseDocument(text);
  if (!doc.hasIn(path) || doc.getIn(path) === null) doc.setIn(path, doc.createNode([]));
  doc.addIn(path, doc.createNode(item));
  return toText(doc);
}

export function removeItem(text: string, path: SpecPath): string {
  const doc = parseDocument(text);
  doc.deleteIn(path);
  return toText(doc);
}

/** "state[1].initial" -> ["state", 1, "initial"] */
export function parseIssuePath(path: string): SpecPath {
  const out: SpecPath = [];
  for (const m of path.matchAll(/([^.[\]]+)|\[(\d+)\]/g)) {
    if (m[2] !== undefined) out.push(Number(m[2]));
    else if (m[1] !== undefined) out.push(m[1]);
  }
  return out;
}

export interface Range {
  startLine: number;
  startCol: number;
  endLine: number;
  endCol: number;
}

/** Where an issue path points in the text: the deepest node that exists along that path. */
export function locate(text: string, path: string): Range | null {
  const lineCounter = new LineCounter();
  const doc = parseDocument(text, { lineCounter });
  if (doc.errors.length) return null;
  const parts = parseIssuePath(path);
  let node: unknown = null;
  for (let i = parts.length; i > 0 && !node; i--) {
    const found = doc.getIn(parts.slice(0, i), true);
    if (isNode(found) && found.range) node = found;
    // For a key that exists without a usable value, point at the key itself.
    if (!node && i === parts.length) {
      const parent = doc.getIn(parts.slice(0, i - 1), true) as { items?: { key: unknown }[] } | undefined;
      const pair = parent?.items?.find((p) => isScalar(p.key) && p.key.value === parts[i - 1]);
      if (pair && isNode(pair.key) && pair.key.range) node = pair.key;
    }
  }
  if (!node || !isNode(node) || !node.range) {
    return { startLine: 1, startCol: 1, endLine: 1, endCol: 200 };
  }
  const [start, valueEnd] = node.range;
  const a = lineCounter.linePos(start);
  const b = lineCounter.linePos(Math.max(start + 1, valueEnd));
  // Keep multi-line nodes (whole list items) to their first line, so the underline stays readable.
  return b.line === a.line
    ? { startLine: a.line, startCol: a.col, endLine: b.line, endCol: b.col }
    : { startLine: a.line, startCol: a.col, endLine: a.line, endCol: 1000 };
}

export const STATE_TYPES = ["int32", "uint32", "bool", "enum", "string"] as const;
export const COMMAND_KINDS = ["get", "set", "action"] as const;

/** A sensible starting value when a field's type changes. */
export function defaultInitial(type: string, values?: unknown[]): unknown {
  switch (type) {
    case "bool":
      return false;
    case "enum":
      return values?.[0] ?? "off";
    case "string":
      return "ready";
    default:
      return 0;
  }
}
