import { Alert, Badge, Group, Loader, ScrollArea, SegmentedControl, Stack, Text } from "@mantine/core";
import { IconAlertTriangle, IconCircleCheck } from "@tabler/icons-react";
import Editor, { type OnMount } from "@monaco-editor/react";
import { useEffect, useMemo, useRef, useState } from "react";
import type { SpecState } from "../hooks";
import { locate, parseSpec } from "../specDoc";
import { FormEditor } from "./FormEditor";
import type { monaco as Monaco } from "../monaco";

type EditorInstance = Parameters<OnMount>[0];

interface Props {
  yaml: string;
  onChange: (yaml: string) => void;
  check: SpecState;
  /** A contract line to show and highlight, e.g. from a violation card. The nonce makes repeats count. */
  focus: { line: number; nonce: number } | null;
}

export function SpecPanel({ yaml, onChange, check, focus }: Props) {
  const [mode, setMode] = useState<"form" | "yaml">("form");
  const parsed = useMemo(() => parseSpec(yaml), [yaml]);
  const editorRef = useRef<EditorInstance | null>(null);
  const monacoRef = useRef<typeof Monaco | null>(null);
  const [pendingReveal, setPendingReveal] = useState<number | null>(null);
  const [editorEpoch, setEditorEpoch] = useState(0); // bumps when Monaco has mounted
  const [highlight, setHighlight] = useState<number | null>(null);
  const decorations = useRef<string[]>([]);

  // A violation card or coverage entry asked to show a contract line.
  useEffect(() => {
    if (!focus) return;
    setHighlight(focus.line);
    setPendingReveal(focus.line);
    setMode("yaml");
  }, [focus]);

  // Mark the highlighted contract line in the editor.
  useEffect(() => {
    const editor = editorRef.current;
    const monaco = monacoRef.current;
    if (!editor || !monaco || mode !== "yaml") return;
    decorations.current = editor.deltaDecorations(decorations.current, highlight ? [{
      range: new monaco.Range(highlight, 1, highlight, 1),
      options: { isWholeLine: true, className: "contract-highlight", linesDecorationsClassName: "contract-highlight-gutter" },
    }] : []);
  }, [highlight, editorEpoch, mode]);

  // Problems to show: YAML syntax errors found in the browser, otherwise the server's validation issues.
  const problems = useMemo(() => {
    if (parsed.syntaxErrors.length) {
      return parsed.syntaxErrors.map((e) => ({
        path: `line ${e.line}`, message: `YAML syntax: ${e.message}`,
        range: { startLine: e.line, startCol: e.col, endLine: e.line, endCol: e.col + 1 },
      }));
    }
    if (check.valid !== false) return [];
    return check.issues.map((i) => ({ ...i, range: i.path ? locate(yaml, i.path) : null }));
  }, [parsed, check, yaml]);

  // Underline every problem in the YAML editor.
  useEffect(() => {
    const editor = editorRef.current;
    const monaco = monacoRef.current;
    const model = editor?.getModel();
    if (!monaco || !model) return;
    monaco.editor.setModelMarkers(model, "resmgr", problems.map((p) => {
      const r = p.range ?? { startLine: 1, startCol: 1, endLine: 1, endCol: 2 };
      return {
        severity: monaco.MarkerSeverity.Error,
        message: p.path ? `${p.path}: ${p.message}` : p.message,
        startLineNumber: r.startLine, startColumn: r.startCol, endLineNumber: r.endLine, endColumn: Math.max(r.endCol, r.startCol + 1),
      };
    }));
  }, [problems, editorEpoch]);

  // Clicking a problem opens the YAML view at the right line.
  useEffect(() => {
    if (mode !== "yaml" || pendingReveal === null || !editorRef.current) return;
    editorRef.current.revealLineInCenter(pendingReveal);
    editorRef.current.setPosition({ lineNumber: pendingReveal, column: 1 });
    editorRef.current.focus();
    setPendingReveal(null);
  }, [mode, pendingReveal, editorEpoch]);

  const reveal = (line: number) => {
    setPendingReveal(line);
    setMode("yaml");
  };

  const switchMode = (next: "form" | "yaml") => {
    if (next === "form") editorRef.current = null; // the editor is disposed when the form is shown
    setMode(next);
  };

  return (
    <div className="column">
      <div className="column-head">
        <Text className="column-title">Contract</Text>
        <SegmentedControl size="xs" value={mode} onChange={(v) => switchMode(v as "form" | "yaml")}
          data={[{ value: "form", label: "Form" }, { value: "yaml", label: "YAML" }]} />
      </div>

      <div className="column-body">
        {mode === "form" ? (
          <ScrollArea className="fill" type="auto">
            {parsed.data ? (
              <FormEditor yaml={yaml} data={parsed.data} onChange={onChange} />
            ) : (
              <Alert m="md" color="yellow" icon={<IconAlertTriangle size={18} />} title="The YAML cannot be read as a form">
                Fix the YAML syntax error below, then come back to the form.
              </Alert>
            )}
          </ScrollArea>
        ) : (
          <div className="fill">
            <Editor
              language="yaml"
              theme="studio-dark"
              value={yaml}
              onChange={(v) => onChange(v ?? "")}
              onMount={(editor, monaco) => {
                editorRef.current = editor;
                decorations.current = [];
                monacoRef.current = monaco as unknown as typeof Monaco;
                setEditorEpoch((n) => n + 1);
              }}
              options={{
                fontSize: 13, minimap: { enabled: false }, scrollBeyondLastLine: false, tabSize: 2,
                fontFamily: "'JetBrains Mono', 'Cascadia Code', Consolas, monospace", renderLineHighlight: "line",
                padding: { top: 12 }, automaticLayout: true,
              }}
            />
          </div>
        )}
      </div>

      <ValidationBar check={check} problems={problems} onReveal={reveal} />
    </div>
  );
}

function ValidationBar({ check, problems, onReveal }: {
  check: SpecState;
  problems: { path: string; message: string; range: { startLine: number } | null }[];
  onReveal: (line: number) => void;
}) {
  if (problems.length === 0) {
    return (
      <Group gap={8} px="md" py={10} style={{ borderTop: "1px solid #232838", background: "#12151d" }}>
        {check.checking ? <Loader size={14} /> : <IconCircleCheck size={18} color="#20c997" />}
        <Text size="sm" c={check.checking ? "dimmed" : "teal.3"}>
          {check.checking ? "Checking…" : check.summary
            ? `Valid contract · ${check.summary.path} · ${check.summary.state_fields} fields · ${check.summary.commands} commands`
            : "Valid contract"}
        </Text>
      </Group>
    );
  }
  return (
    <div style={{ borderTop: "1px solid #3b2228", background: "#1a1418", maxHeight: 220, display: "flex", flexDirection: "column" }}>
      <Group gap={8} px="md" pt={10} pb={4}>
        <IconAlertTriangle size={17} color="#ff8787" />
        <Text size="sm" fw={600} c="red.3">{problems.length === 1 ? "1 problem" : `${problems.length} problems`}</Text>
        <Text size="xs" c="dimmed">click one to jump to it</Text>
      </Group>
      <ScrollArea type="auto" px={6} pb={8}>
        <Stack gap={0}>
          {problems.map((p, i) => (
            <div key={i} className="issue" onClick={() => onReveal(p.range?.startLine ?? 1)}>
              {p.path && <Badge size="xs" variant="light" color="red" mr={8} className="mono" style={{ textTransform: "none" }}>{p.path}</Badge>}
              <Text span size="sm">{p.message}</Text>
            </div>
          ))}
        </Stack>
      </ScrollArea>
    </div>
  );
}
