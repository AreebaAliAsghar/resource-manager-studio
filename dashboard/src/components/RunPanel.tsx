import {
  Alert, Anchor, Badge, Button, Center, Loader, ScrollArea, Stack, Table, Tabs, Text, Tooltip,
} from "@mantine/core";
import {
  IconAlertTriangle, IconCircleCheckFilled, IconCircleDashed, IconCircleXFilled, IconDownload,
  IconPlayerPlayFilled, IconPlayerSkipForward, IconRocket,
} from "@tabler/icons-react";
import { useEffect, useRef, useState, type ReactElement } from "react";
import { GROUP_LABELS, STAGES, STAGE_LABELS, api, type CheckGroup, type CheckResult, type RunDetail } from "../api";
import type { RunView, StageStatus } from "../hooks";
import { Compare, Coverage, Violations, type Reveal } from "./Report";

interface Props {
  view: RunView;
  onRun: () => void;
  blockedReason: string | null;
  mode: "generated" | "mine";
  yaml: string;
  onReveal: Reveal;
  compare: { generated: RunDetail | null; handwritten: RunDetail | null };
}

export function RunPanel({ view, onRun, blockedReason, mode, yaml, onReveal, compare }: Props) {
  const busy = view.phase === "queued" || view.phase === "running";
  const [tab, setTab] = useState<string | null>("checks");
  const report = view.detail?.report ?? null;
  const violations = (report?.tests?.checks ?? []).filter((c) => c.status === "fail").length
    + (report && report.result === "fail" && !report.tests?.checks.some((c) => c.status === "fail") && report.error ? 1 : 0);

  // Follow the action: the log while building, the checks while testing, the violations at the end.
  const currentStage = STAGES.find((s) => view.stages[s].status === "running");
  useEffect(() => {
    if (currentStage === "build" || currentStage === "generate") setTab("log");
    if (currentStage === "test") setTab("checks");
  }, [currentStage]);
  useEffect(() => {
    if (view.phase !== "finished" || !report) return;
    if (violations > 0) setTab("violations");
    else if (report.result !== "pass" && !report.tests?.checks.length) setTab("log");
  }, [view.phase, report, violations]);

  const idleLabel = mode === "mine" ? "Check my driver on QNX" : "Run on QNX";
  const button = (
    <Button
      size="md" fullWidth leftSection={busy ? <Loader size={16} color="white" /> : <IconPlayerPlayFilled size={16} />}
      onClick={onRun} disabled={busy || !!blockedReason} color={mode === "mine" ? "orange" : undefined}
    >
      {view.phase === "queued" ? "Waiting for the target…" : busy ? "Running on QNX…" : idleLabel}
    </Button>
  );

  return (
    <div className="column">
      <div className="column-head">
        <Text className="column-title">Run on QNX</Text>
        {view.id && <Text size="xs" c="dimmed" className="mono">{view.id}</Text>}
      </div>

      <Stack gap="sm" p="md" pb={0}>
        {blockedReason && !busy ? (
          <Tooltip label={blockedReason} multiline w={340} withArrow>
            <div>{button}</div>
          </Tooltip>
        ) : button}
        {blockedReason && !busy && (
          <Text size="xs" c="dimmed" ta="center">{blockedReason}</Text>
        )}
        {view.phase === "queued" && view.queueMessage && (
          <Text size="xs" c="dimmed" ta="center">Queued: {view.queueMessage}</Text>
        )}
        {view.connectionLost && busy && (
          <Text size="xs" c="yellow" ta="center">Connection to the server lost. Reconnecting…</Text>
        )}
        <Outcome view={view} />
      </Stack>

      {view.phase === "idle" ? (
        <EmptyState />
      ) : (
        <>
          <StageList view={view} />
          <Tabs value={tab} onChange={setTab} style={{ flex: 1, minHeight: 0, display: "flex", flexDirection: "column" }}>
            <Tabs.List px="xs">
              <Tabs.Tab value="checks">
                Checks {view.checks.length > 0 && <Badge size="xs" ml={4} variant="light" color={view.checks.every((c) => c.status === "pass") ? "teal" : "red"}>{view.checks.filter((c) => c.status === "pass").length}/{view.checks.length}</Badge>}
              </Tabs.Tab>
              <Tabs.Tab value="violations" disabled={!report} color="red">
                Violations {report && <Badge size="xs" ml={4} variant={violations ? "filled" : "light"} color={violations ? "red" : "teal"}>{violations}</Badge>}
              </Tabs.Tab>
              <Tabs.Tab value="coverage" disabled={!report?.coverage?.length}>Coverage</Tabs.Tab>
              <Tabs.Tab value="compare">Compare</Tabs.Tab>
              <Tabs.Tab value="log">Log</Tabs.Tab>
              <Tabs.Tab value="driver" disabled={!report?.driver_log}>Driver</Tabs.Tab>
              {report && view.id && (
                <Tooltip label="Download report.json">
                  <Anchor href={api.reportUrl(view.id)} download ml="auto" mr="xs" size="xs" style={{ alignSelf: "center" }} aria-label="Download report.json">
                    <IconDownload size={16} />
                  </Anchor>
                </Tooltip>
              )}
            </Tabs.List>
            <div className="column-body">
              <Tabs.Panel value="checks" className="fill"><ChecksTable checks={view.checks} running={view.stages.test.status === "running"} /></Tabs.Panel>
              <Tabs.Panel value="violations" className="fill">
                {report && <Violations report={report} yaml={yaml} onReveal={onReveal} />}
              </Tabs.Panel>
              <Tabs.Panel value="coverage" className="fill">{report && <Coverage report={report} onReveal={onReveal} />}</Tabs.Panel>
              <Tabs.Panel value="compare" className="fill"><Compare {...compare} /></Tabs.Panel>
              <Tabs.Panel value="log" className="fill"><LogView view={view} /></Tabs.Panel>
              <Tabs.Panel value="driver" className="fill">
                <ScrollArea className="fill"><pre className="log-view" style={{ margin: 0 }}>{report?.driver_log}</pre></ScrollArea>
              </Tabs.Panel>
            </div>
          </Tabs>
        </>
      )}
    </div>
  );
}

function EmptyState() {
  return (
    <Center style={{ flex: 1 }} px="xl">
      <Stack align="center" gap="xs" maw={380}>
        <IconRocket size={40} color="#4a5263" />
        <Text fw={600}>Check the driver against its contract</Text>
        <Text size="sm" c="dimmed" ta="center">
          One click compiles the driver with qcc, copies it to the QNX target, starts it, and runs the test client
          derived from the contract against it. Every check appears here as it happens, and every broken promise
          gets a card that points at its line in the contract.
        </Text>
      </Stack>
    </Center>
  );
}

function Outcome({ view }: { view: RunView }) {
  if (view.phase !== "finished") return null;
  const r = view.detail?.report;
  const s = view.summary;
  if (!r) {
    const error = view.log.find((l) => l.kind === "error")?.text;
    return error ? <Alert color="red" icon={<IconAlertTriangle size={18} />} title="The run could not start">{error}</Alert> : null;
  }
  const seconds = (r.duration_ms / 1000).toFixed(1);
  const qnx = r.target?.release ? `QNX ${r.target.release}` : "QNX";
  const mine = r.implementation?.kind === "hand-written";
  const bugs = s?.bugs?.length ? ` with ${s.bugs.map((b) => `-D${b}`).join(" ")}` : "";
  if (r.result === "pass") {
    return (
      <Alert color="teal" variant="light" icon={<IconCircleCheckFilled size={20} />}
        title={<Text fw={700} size="md">PASS · {r.tests?.passed}/{r.tests?.checks.length} checks on {qnx}</Text>}>
        <Text size="sm">
          {mine ? `Your driver${bugs} met the ${r.name} contract` : `${r.name} ran at ${r.path} and answered every check correctly`},
          in {seconds} s.
        </Text>
      </Alert>
    );
  }
  const failedChecks = r.tests?.checks.filter((c) => c.status === "fail").length ?? 0;
  const progress = !r.tests ? ""
    : failedChecks === 0 && r.error
      ? ` · stopped answering after ${r.tests.passed} check${r.tests.passed === 1 ? "" : "s"}`
      : ` · ${r.tests.passed}/${r.tests.checks.length} checks passed`;
  const title = r.result === "fail"
    ? `${mine ? "CONTRACT BROKEN" : "FAIL"}${progress}`
    : `Stopped at ${r.failed_stage ?? "an unknown stage"}`;
  return (
    <Alert color={r.result === "fail" ? "red" : "orange"} variant="light" icon={<IconCircleXFilled size={20} />}
      title={<Text fw={700} size="md">{title}</Text>}>
      <Stack gap={4}>
        {mine && bugs && <Text size="sm">Your driver, built{bugs}.</Text>}
        {r.error && <Text size="sm">{r.error}</Text>}
        {r.driver_exit && !r.error?.includes(r.driver_exit) && <Text size="sm">The driver {r.driver_exit} during the run.</Text>}
        {r.hint && <Text size="sm" c="dimmed"><b>What to try:</b> {r.hint}</Text>}
        {r.spec_issues.length > 0 && <Text size="sm" c="dimmed">See the problems listed under the device editor.</Text>}
        {s && s.exit_code !== null && <Text size="xs" c="dimmed">exit code {s.exit_code} · {seconds} s</Text>}
      </Stack>
    </Alert>
  );
}

const STAGE_ICON: Record<StageStatus, ReactElement> = {
  pending: <IconCircleDashed size={18} color="#4a5263" />,
  running: <Loader size={15} />,
  passed: <IconCircleCheckFilled size={18} color="#20c997" />,
  failed: <IconCircleXFilled size={18} color="#fa5252" />,
  skipped: <IconPlayerSkipForward size={16} color="#5c667a" />,
};

function StageList({ view }: { view: RunView }) {
  return (
    <Stack gap={1} px="md" py="sm">
      {STAGES.map((stage) => {
        const s = view.stages[stage];
        return (
          <div key={stage} className={`stage-row ${s.status}`}>
            {STAGE_ICON[s.status]}
            <Text size="sm" fw={600} c={s.status === "pending" ? "dimmed" : undefined}>{STAGE_LABELS[stage]}</Text>
            <Text size="xs" c={s.status === "failed" ? "red.3" : "dimmed"} truncate="end" title={s.message}>
              {s.status === "running" ? "…" : s.message ?? ""}
            </Text>
            <Text size="xs" c="dimmed" className="mono">
              {s.duration_ms !== undefined && s.status !== "skipped" ? formatMs(s.duration_ms) : ""}
            </Text>
          </div>
        );
      })}
    </Stack>
  );
}

function ChecksTable({ checks, running }: { checks: CheckResult[]; running: boolean }) {
  const end = useAutoScroll(checks.length);
  if (!checks.length) {
    return (
      <Center className="fill">
        <Text size="sm" c="dimmed">{running ? "Waiting for the first check…" : "Checks run once the driver is up on QNX."}</Text>
      </Center>
    );
  }
  return (
    <ScrollArea className="fill" type="auto">
      <Table stickyHeader verticalSpacing={6} horizontalSpacing="sm" fz="xs">
        <Table.Thead>
          <Table.Tr>
            <Table.Th w={26} />
            <Table.Th>Check</Table.Th>
            <Table.Th>Expected</Table.Th>
            <Table.Th>Actual</Table.Th>
            <Table.Th ta="right">ms</Table.Th>
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {checks.map((c, i) => [
            c.group && c.group !== checks[i - 1]?.group ? (
              <Table.Tr key={`g${i}`} className="group-row">
                <Table.Td colSpan={5}>{GROUP_LABELS[c.group as CheckGroup] ?? c.group}</Table.Td>
              </Table.Tr>
            ) : null,
            <Table.Tr key={i} className="check-row check-enter" bg={c.status === "fail" ? "rgba(250,82,82,0.08)" : undefined}>
              <Table.Td>
                {c.status === "pass" ? <IconCircleCheckFilled size={16} color="#20c997" />
                  : c.status === "fail" ? <IconCircleXFilled size={16} color="#fa5252" />
                  : <IconPlayerSkipForward size={14} color="#5c667a" />}
              </Table.Td>
              <Table.Td>
                {/* zero-width spaces let long names wrap after an underscore */}
                <Text size="xs" className="mono" fw={600}>{c.check.replace(/_/g, "_​")}</Text>
                {c.detail && <Text size="xs" c="dimmed">{c.detail}</Text>}
              </Table.Td>
              <Table.Td className="mono" style={{ overflowWrap: "break-word" }}>{c.expected}</Table.Td>
              <Table.Td className="mono" style={{ overflowWrap: "break-word", color: c.status === "fail" ? "#ff8787" : undefined }}>{c.actual}</Table.Td>
              <Table.Td ta="right" className="mono" c="dimmed">{c.ms.toFixed(2)}</Table.Td>
            </Table.Tr>,
          ])}
        </Table.Tbody>
      </Table>
      <div ref={end} />
    </ScrollArea>
  );
}

function LogView({ view }: { view: RunView }) {
  const end = useAutoScroll(view.log.length);
  return (
    <ScrollArea className="fill" type="auto">
      <div className="log-view">
        {view.log.length === 0 && <Text size="xs" c="dimmed">Build output and stage messages appear here.</Text>}
        {view.log.map((l, i) => (
          <div key={i} className={`log-line ${l.kind}`}>
            <span className="tag">{l.stage}</span>{l.text}
          </div>
        ))}
        <div ref={end} />
      </div>
    </ScrollArea>
  );
}

function useAutoScroll(count: number) {
  const ref = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    ref.current?.scrollIntoView({ block: "nearest" });
  }, [count]);
  return ref;
}

function formatMs(ms: number) {
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms)} ms`;
}
