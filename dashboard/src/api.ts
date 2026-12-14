// Typed client for the ResMgr Studio API (spec §8.2).

export interface SpecIssue {
  path: string;
  message: string;
}

export interface SpecSummary {
  name: string;
  path: string;
  description: string;
  state_fields: number;
  commands: number;
  read_only: boolean;
  write_target: string | null;
}

export interface ValidateResponse {
  valid: boolean;
  issues: SpecIssue[];
  spec?: SpecSummary;
}

export interface GenerateResponse {
  valid: boolean;
  name?: string;
  files?: Record<string, string>;
  issues?: SpecIssue[];
}

export interface TargetStatus {
  connected: boolean;
  address?: string;
  checked_at: string;
  system?: string;
  release?: string;
  arch?: string;
  hostname?: string;
  rtt_ms?: number;
  error?: string;
  hint?: string;
}

export interface Template {
  name: string;
  description: string;
}

export type CheckGroup = "basics" | "read" | "write" | "devctl" | "range" | "robustness";

export interface CheckResult {
  check: string;
  status: "pass" | "fail" | "skip";
  expected: string;
  actual: string;
  detail: string;
  ms: number;
  group?: CheckGroup | "";
  /** The contract term this check verifies, e.g. "state[0].max". */
  contract?: string;
  /** Where that term is written in the YAML (1-based). */
  contract_line?: number | null;
}

export interface ContractPromise {
  term: string;
  description: string;
  status: "verified" | "failed" | "skipped" | "not_verified" | "off";
  line: number | null;
  checks: string[];
  reason: string;
}

export interface Implementation {
  kind: "generated" | "hand-written";
  build?: "qcc" | "makefile";
  files: { path: string; sha256: string | null }[];
  cflags?: string;
  args?: string;
}

export interface BugInfo {
  flag: string;
  title: string;
  description: string;
  caught_by: string[];
}

export interface ReferenceDriver {
  contract: string;
  files: Record<string, string>;
  bugs: BugInfo[];
}

export interface DriverRequest {
  files: Record<string, string>;
  bugs: string[];
}

export type StageName = "validate" | "generate" | "build" | "deploy" | "start" | "test" | "stop" | "report";

export interface RunEvent {
  seq: number;
  run_id: string;
  stage: StageName | "queue";
  status: "queued" | "started" | "log" | "check" | "passed" | "failed" | "skipped" | "finished";
  ts: string;
  message?: string;
  line?: string;
  check?: CheckResult;
  duration_ms?: number;
  hint?: string;
  result?: "pass" | "fail" | "error";
  position?: number;
}

export interface RunSummary {
  run_id: string;
  command: string;
  name: string | null;
  status: "queued" | "running" | "finished";
  requested_at: string;
  result: "pass" | "fail" | "error" | null;
  exit_code: number | null;
  duration_ms: number | null;
  passed: number | null;
  total: number | null;
  position?: number;
  driver?: "generated" | "hand-written";
  bugs?: string[];
}

export interface StageRecord {
  stage: StageName;
  status: "pending" | "passed" | "failed" | "skipped";
  duration_ms: number;
  message: string;
}

export interface RunReport {
  run_id: string;
  name: string | null;
  path: string | null;
  result: "pass" | "fail" | "error";
  exit_code: number;
  failed_stage: string | null;
  error: string | null;
  hint: string | null;
  started_at: string;
  duration_ms: number;
  target: (TargetStatus & Record<string, unknown>) | null;
  stages: StageRecord[];
  tests: {
    ok: boolean;
    complete: boolean;
    passed: number;
    failed: number;
    skipped: number;
    checks: CheckResult[];
    stray_lines: string[];
  } | null;
  spec_issues: SpecIssue[];
  build_log: string[];
  driver_log: string;
  driver_exit: string | null;
  command?: string;
  spec?: string;
  coverage?: ContractPromise[];
  coverage_summary?: Record<ContractPromise["status"], number> | null;
  implementation?: Implementation | null;
  contract?: { path: string; sha256: string | null } | null;
  test_client?: { source_sha256: string | null; binary_sha256: string | null } | null;
  notes?: string[];
}

export interface RunDetail extends RunSummary {
  report: RunReport | null;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init);
  const body = await response.json().catch(() => ({}));
  if (!response.ok && response.status !== 422) {
    const detail = typeof body?.detail === "string" ? body.detail : `HTTP ${response.status}`;
    throw new Error(detail);
  }
  return body as T;
}

const postJson = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "content-type": "application/json" },
  body: JSON.stringify(body),
});

export const api = {
  target: (refresh = false) => request<TargetStatus>(`/api/target${refresh ? "?refresh=true" : ""}`),
  templates: () => request<Template[]>("/api/templates"),
  template: (name: string) => request<{ name: string; yaml: string }>(`/api/templates/${encodeURIComponent(name)}`),
  validate: (yaml: string, signal?: AbortSignal) =>
    request<ValidateResponse>("/api/spec/validate", { ...postJson({ yaml }), signal }),
  generate: (yaml: string, signal?: AbortSignal) =>
    request<GenerateResponse>("/api/generate", { ...postJson({ yaml }), signal }),
  startRun: (yaml: string, driver?: DriverRequest) =>
    request<RunSummary>("/api/runs", postJson(driver ? { yaml, driver } : { yaml })),
  referenceDrivers: () => request<ReferenceDriver[]>("/api/drivers/reference"),
  run: (id: string) => request<RunDetail>(`/api/runs/${encodeURIComponent(id)}`),
  runs: () => request<RunSummary[]>("/api/runs"),
  reportUrl: (id: string) => `/api/runs/${encodeURIComponent(id)}/report.json`,
  eventsUrl: (id: string) => `/api/runs/${encodeURIComponent(id)}/events`,
};

export const STAGES: StageName[] = ["validate", "generate", "build", "deploy", "start", "test", "stop", "report"];

export const GROUP_LABELS: Record<CheckGroup, string> = {
  basics: "Basics",
  read: "read()",
  write: "write()",
  devctl: "devctl()",
  range: "Ranges",
  robustness: "Robustness",
};

export const STAGE_LABELS: Record<StageName, string> = {
  validate: "Validate",
  generate: "Generate",
  build: "Build",
  deploy: "Deploy",
  start: "Start",
  test: "Test",
  stop: "Stop",
  report: "Report",
};
