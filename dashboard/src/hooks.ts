import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type CheckResult,
  type DriverRequest,
  type RunDetail,
  type RunEvent,
  type RunSummary,
  type SpecIssue,
  type SpecSummary,
  type StageName,
  type TargetStatus,
} from "./api";

const TARGET_POLL_MS = 10_000;
const SPEC_DEBOUNCE_MS = 350;

/** The QNX target status, refreshed every 10 seconds (spec §8.1, screen 5). */
export function useTarget() {
  const [status, setStatus] = useState<TargetStatus | null>(null);
  const [serverDown, setServerDown] = useState(false);
  const [checking, setChecking] = useState(false);

  const refresh = useCallback(async (force = false) => {
    setChecking(true);
    try {
      setStatus(await api.target(force));
      setServerDown(false);
    } catch {
      setServerDown(true);
    } finally {
      setChecking(false);
    }
  }, []);

  useEffect(() => {
    refresh();
    const timer = window.setInterval(() => refresh(), TARGET_POLL_MS);
    return () => window.clearInterval(timer);
  }, [refresh]);

  return { status, serverDown, checking, refresh };
}

export interface SpecState {
  checking: boolean;
  valid: boolean | null;
  issues: SpecIssue[];
  summary: SpecSummary | null;
  files: Record<string, string>;
  /** The YAML the files were generated from. */
  filesFrom: string | null;
}

/** Validate and generate as the user types, debounced; slow answers to old text are ignored. */
export function useSpecCheck(yaml: string): SpecState {
  const [state, setState] = useState<SpecState>({
    checking: true, valid: null, issues: [], summary: null, files: {}, filesFrom: null,
  });

  useEffect(() => {
    const controller = new AbortController();
    setState((s) => ({ ...s, checking: true }));
    const timer = window.setTimeout(async () => {
      try {
        const result = await api.validate(yaml, controller.signal);
        if (!result.valid) {
          setState((s) => ({ ...s, checking: false, valid: false, issues: result.issues, summary: null }));
          return;
        }
        const generated = await api.generate(yaml, controller.signal);
        setState({
          checking: false, valid: true, issues: [], summary: result.spec ?? null,
          files: generated.files ?? {}, filesFrom: yaml,
        });
      } catch (err) {
        if ((err as Error).name === "AbortError") return;
        setState((s) => ({
          ...s, checking: false, valid: false,
          issues: [{ path: "", message: `Could not reach the ResMgr Studio server: ${(err as Error).message}` }],
        }));
      }
    }, SPEC_DEBOUNCE_MS);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [yaml]);

  return state;
}

export type StageStatus = "pending" | "running" | "passed" | "failed" | "skipped";

export interface RunView {
  id: string | null;
  summary: RunSummary | null;
  phase: "idle" | "queued" | "running" | "finished";
  queueMessage: string | null;
  stages: Record<StageName, { status: StageStatus; message?: string; duration_ms?: number; hint?: string }>;
  checks: CheckResult[];
  log: { stage: string; text: string; kind: "log" | "info" | "error" }[];
  detail: RunDetail | null;
  connectionLost: boolean;
}

const freshStages = (): RunView["stages"] => ({
  validate: { status: "pending" }, generate: { status: "pending" }, build: { status: "pending" },
  deploy: { status: "pending" }, start: { status: "pending" }, test: { status: "pending" },
  stop: { status: "pending" }, report: { status: "pending" },
});

const idle = (): RunView => ({
  id: null, summary: null, phase: "idle", queueMessage: null, stages: freshStages(),
  checks: [], log: [], detail: null, connectionLost: false,
});

/** Start a run and follow its event stream until the end (spec §8.1, screens 3 and 4). */
export function useRun() {
  const [view, setView] = useState<RunView>(idle);
  const source = useRef<EventSource | null>(null);

  const close = () => {
    source.current?.close();
    source.current = null;
  };
  useEffect(() => close, []);

  const apply = useCallback((event: RunEvent) => {
    setView((v) => {
      const next: RunView = { ...v, connectionLost: false };
      if (event.stage === "queue") {
        next.phase = "queued";
        next.queueMessage = event.message ?? null;
        return next;
      }
      next.phase = "running";
      const stage = event.stage as StageName;
      const stages = { ...v.stages };
      const log = [...v.log];
      switch (event.status) {
        case "started":
          stages[stage] = { status: "running" };
          break;
        case "passed":
        case "failed":
        case "skipped":
          stages[stage] = { status: event.status, message: event.message, duration_ms: event.duration_ms, hint: event.hint };
          if (event.message) log.push({ stage, text: event.message, kind: event.status === "failed" ? "error" : "info" });
          if (event.hint) log.push({ stage, text: `Hint: ${event.hint}`, kind: "info" });
          break;
        case "log":
          if (event.line !== undefined) log.push({ stage, text: event.line, kind: "log" });
          break;
        case "check":
          if (event.check) next.checks = [...v.checks, event.check];
          break;
        case "finished":
          next.phase = "finished";
          break;
      }
      next.stages = stages;
      next.log = log.slice(-500);
      return next;
    });
  }, []);

  const follow = useCallback((id: string) => {
    close();
    const es = new EventSource(api.eventsUrl(id));
    source.current = es;
    es.onmessage = (msg) => apply(JSON.parse(msg.data) as RunEvent);
    es.addEventListener("end", async (msg) => {
      close();
      const summary = JSON.parse((msg as MessageEvent).data) as RunSummary;
      let detail: RunDetail | null = null;
      try {
        detail = await api.run(id);
      } catch {
        /* the summary is still enough to show the outcome */
      }
      setView((v) => ({ ...v, phase: "finished", summary, detail }));
    });
    // EventSource reconnects by itself and resumes with Last-Event-ID; just say so meanwhile.
    es.onerror = () => setView((v) => (v.phase === "finished" ? v : { ...v, connectionLost: true }));
  }, [apply]);

  const start = useCallback(async (yaml: string, driver?: DriverRequest) => {
    close();
    setView({ ...idle(), phase: "queued", queueMessage: "sending…" });
    try {
      const summary = await api.startRun(yaml, driver);
      setView((v) => ({ ...v, id: summary.run_id, summary }));
      follow(summary.run_id);
    } catch (err) {
      setView({ ...idle(), phase: "finished", log: [{ stage: "queue", text: (err as Error).message, kind: "error" }] });
    }
  }, [follow]);

  const reset = useCallback(() => {
    close();
    setView(idle());
  }, []);

  return { view, start, reset };
}
