import { SegmentedControl } from "@mantine/core";
import { useCallback, useEffect, useState } from "react";
import { api, type ReferenceDriver, type RunDetail, type Template } from "./api";
import { useRun, useSpecCheck, useTarget } from "./hooks";
import { Header } from "./components/Header";
import { SpecPanel } from "./components/SpecPanel";
import { CodePreview } from "./components/CodePreview";
import { MyDriver } from "./components/MyDriver";
import { RunPanel } from "./components/RunPanel";
import { ResizableColumns } from "./components/ResizableColumns";

const SAVED_SPEC = "resmgr-studio.spec";
const SAVED_TEMPLATE = "resmgr-studio.template";
const SAVED_MODE = "resmgr-studio.driver-mode";
const SAVED_DRIVER = "resmgr-studio.driver-files";
const SAVED_BUGS = "resmgr-studio.driver-bugs";

type Mode = "generated" | "mine";

function loadJson<T>(key: string, fallback: T): T {
  try {
    const text = localStorage.getItem(key);
    return text ? (JSON.parse(text) as T) : fallback;
  } catch {
    return fallback;
  }
}

export function App() {
  const [yaml, setYaml] = useState<string>(() => localStorage.getItem(SAVED_SPEC) ?? "");
  const [template, setTemplate] = useState<string | null>(() => localStorage.getItem(SAVED_TEMPLATE));
  const [templates, setTemplates] = useState<Template[]>([]);
  const [mode, setMode] = useState<Mode>(() => (localStorage.getItem(SAVED_MODE) as Mode) || "generated");
  const [driverFiles, setDriverFiles] = useState<Record<string, string>>(() => loadJson(SAVED_DRIVER, {}));
  const [bugs, setBugs] = useState<string[]>(() => loadJson(SAVED_BUGS, []));
  const [references, setReferences] = useState<ReferenceDriver[]>([]);
  const [focus, setFocus] = useState<{ line: number; nonce: number } | null>(null);
  const [lastRuns, setLastRuns] = useState<{ generated: RunDetail | null; handwritten: RunDetail | null }>({
    generated: null, handwritten: null,
  });
  const target = useTarget();
  const check = useSpecCheck(yaml);
  const run = useRun();

  // Keep the user's work across page reloads.
  useEffect(() => localStorage.setItem(SAVED_SPEC, yaml), [yaml]);
  useEffect(() => localStorage.setItem(SAVED_MODE, mode), [mode]);
  useEffect(() => localStorage.setItem(SAVED_DRIVER, JSON.stringify(driverFiles)), [driverFiles]);
  useEffect(() => localStorage.setItem(SAVED_BUGS, JSON.stringify(bugs)), [bugs]);

  const loadTemplate = async (name: string) => {
    const t = await api.template(name);
    setYaml(t.yaml);
    setTemplate(name);
    localStorage.setItem(SAVED_TEMPLATE, name);
    run.reset();
  };

  useEffect(() => {
    api.templates().then(setTemplates).catch(() => setTemplates([]));
    api.referenceDrivers().then(setReferences).catch(() => setReferences([]));
    if (!localStorage.getItem(SAVED_SPEC)) loadTemplate("thermo").catch(() => undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Remember the last finished run of each kind, for the Compare tab.
  const detail = run.view.detail;
  useEffect(() => {
    if (!detail?.report) return;
    setLastRuns((r) => (detail.driver === "hand-written" ? { ...r, handwritten: detail } : { ...r, generated: detail }));
  }, [detail]);

  const reveal = useCallback((line: number) => setFocus({ line, nonce: Date.now() }), []);

  const contract = check.summary?.name;
  const reference = references.find((r) => r.contract === contract) ?? references[0] ?? null;
  const hasDriver = Object.keys(driverFiles).some((f) => f.endsWith(".c"));

  const problems = check.issues.length;
  const blockedReason = target.serverDown
    ? "The ResMgr Studio server is not reachable. Start it with: resmgr serve"
    : !target.status
      ? "Checking the QNX target…"
      : !target.status.connected
        ? `The QNX target is not connected. ${target.status.hint ?? target.status.error ?? ""}`.trim()
        : check.valid === false
          ? `Fix the ${problems === 1 ? "problem" : `${problems} problems`} in the contract first.`
          : mode === "mine" && !hasDriver
            ? "Open your driver's .c file, or load the reference driver, first."
            : null;

  const start = () => {
    if (mode === "mine") run.start(yaml, { files: driverFiles, bugs });
    else run.start(yaml);
  };

  const toggle = (
    <SegmentedControl size="xs" value={mode} onChange={(v) => setMode(v as Mode)}
      data={[{ value: "generated", label: "Generated" }, { value: "mine", label: "My driver" }]} />
  );

  return (
    <div className="app">
      <Header
        templates={templates}
        template={template}
        onTemplate={(name) => loadTemplate(name)}
        target={target.status}
        serverDown={target.serverDown}
        checking={target.checking}
        onRefresh={() => target.refresh(true)}
      />
      <ResizableColumns>
        <SpecPanel yaml={yaml} onChange={setYaml} check={check} focus={focus} />
        {mode === "generated" ? (
          <CodePreview check={check} toggle={toggle} />
        ) : (
          <MyDriver toggle={toggle} check={check} files={driverFiles} onFiles={setDriverFiles}
            bugs={bugs} onBugs={setBugs} reference={reference} />
        )}
        <RunPanel view={run.view} blockedReason={blockedReason} onRun={start} mode={mode} yaml={yaml}
          onReveal={reveal} compare={lastRuns} />
      </ResizableColumns>
    </div>
  );
}
