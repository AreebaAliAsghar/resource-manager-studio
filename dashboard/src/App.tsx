import { useEffect, useState } from "react";
import { api, type Template } from "./api";
import { useRun, useSpecCheck, useTarget } from "./hooks";
import { Header } from "./components/Header";
import { SpecPanel } from "./components/SpecPanel";
import { CodePreview } from "./components/CodePreview";
import { RunPanel } from "./components/RunPanel";

const SAVED_SPEC = "resmgr-studio.spec";
const SAVED_TEMPLATE = "resmgr-studio.template";

export function App() {
  const [yaml, setYaml] = useState<string>(() => localStorage.getItem(SAVED_SPEC) ?? "");
  const [template, setTemplate] = useState<string | null>(() => localStorage.getItem(SAVED_TEMPLATE));
  const [templates, setTemplates] = useState<Template[]>([]);
  const target = useTarget();
  const check = useSpecCheck(yaml);
  const run = useRun();

  // Keep the user's work across page reloads.
  useEffect(() => {
    localStorage.setItem(SAVED_SPEC, yaml);
  }, [yaml]);

  const loadTemplate = async (name: string) => {
    const t = await api.template(name);
    setYaml(t.yaml);
    setTemplate(name);
    localStorage.setItem(SAVED_TEMPLATE, name);
    run.reset();
  };

  useEffect(() => {
    api.templates().then(setTemplates).catch(() => setTemplates([]));
    if (!localStorage.getItem(SAVED_SPEC)) loadTemplate("thermo").catch(() => undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const problems = check.issues.length;
  const blockedReason = target.serverDown
    ? "The ResMgr Studio server is not reachable. Start it with: resmgr serve"
    : !target.status
      ? "Checking the QNX target…"
      : !target.status.connected
        ? `The QNX target is not connected. ${target.status.hint ?? target.status.error ?? ""}`.trim()
        : check.valid === false
          ? `Fix the ${problems === 1 ? "problem" : `${problems} problems`} in the spec first.`
          : null;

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
      <main className="columns">
        <SpecPanel yaml={yaml} onChange={setYaml} check={check} />
        <CodePreview check={check} />
        <RunPanel view={run.view} blockedReason={blockedReason} onRun={() => run.start(yaml)} />
      </main>
    </div>
  );
}
