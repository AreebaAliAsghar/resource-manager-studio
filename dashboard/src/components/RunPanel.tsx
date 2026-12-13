import {
  Alert, Anchor, Badge, Button, Center, Group, Loader, ScrollArea, Stack, Table, Tabs, Text, Tooltip,
} from "@mantine/core";
import {
  IconAlertTriangle, IconCircleCheckFilled, IconCircleDashed, IconCircleXFilled, IconDownload,
  IconPlayerPlayFilled, IconPlayerSkipForward, IconRocket,
} from "@tabler/icons-react";
import { useEffect, useRef, useState, type ReactElement } from "react";
import { STAGES, STAGE_LABELS, api, type CheckResult } from "../api";
import type { RunView, StageStatus } from "../hooks";

interface Props {
  view: RunView;
  onRun: () => void;
  blockedReason: string | null;
}

export function RunPanel({ view, onRun, blockedReason }: Props) {
  const busy = view.phase === "queued" || view.phase === "running";
  const [tab, setTab] = useState<string | null>("checks");
  const report = view.detail?.report ?? null;

  // Follow the action: show the log while building, the checks while testing.
  const currentStage = STAGES.find((s) => view.stages[s].status === "running");
  useEffect(() => {
    if (currentStage === "build" || currentStage === "generate") setTab("log");
    if (currentStage === "test") setTab("checks");
  }, [currentStage]);
  useEffect(() => {
    if (view.phase === "finished" && report && report.result !== "pass" && !report.tests?.checks.length) setTab("log");
  }, [view.phase, report]);

  const button = (
    <Button
      size="md" fullWidth leftSection={busy ? <Loader size={16} color="white" /> : <IconPlayerPlayFilled size={16} />}
      onClick={onRun} disabled={busy || !!blockedReason}
    >
      {view.phase === "queued" ? "Waiting for the target…" : busy ? "Running on QNX…" : "Run on QNX"}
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
              <Tabs.Tab value="log">Log</Tabs.Tab>
              <Tabs.Tab value="driver" disabled={!report?.driver_log}>Driver output</Tabs.Tab>
              {report && view.id && (
                <Anchor href={api.reportUrl(view.id)} download ml="auto" mr="xs" size="xs" style={{ alignSelf: "center" }}>
                  <Group gap={4}><IconDownload size={14} />report.json</Group>
                </Anchor>
              )}
            </Tabs.List>
            <div className="column-body">
              <Tabs.Panel value="checks" className="fill"><ChecksTable checks={view.checks} running={view.stages.test.status === "running"} /></Tabs.Panel>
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
        <Text fw={600}>Build it, run it, prove it</Text>
        <Text size="sm" c="dimmed" ta="center">
          One click compiles the driver with qcc, copies it to the QNX target, starts it, and runs the generated test
          client against it. Every check appears here as it happens.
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
  if (r.result === "pass") {
    return (
      <Alert color="teal" variant="light" icon={<IconCircleCheckFilled size={20} />}
        title={<Text fw={700} size="md">PASS · {r.tests?.passed}/{r.tests?.checks.length} checks on {qnx}</Text>}>
        <Text size="sm">{r.name} ran at {r.path} and answered every check correctly, in {seconds} s.</Text>
      </Alert>
    );
  }
  const title = r.result === "fail"
    ? `FAIL${r.tests ? ` · ${r.tests.passed}/${r.tests.checks.length} checks passed` : ""}`
    : `Stopped at ${r.failed_stage ?? "an unknown stage"}`;
  return (
    <Alert color={r.result === "fail" ? "red" : "orange"} variant="light" icon={<IconCircleXFilled size={20} />}
      title={<Text fw={700} size="md">{title}</Text>}>
      <Stack gap={4}>
        {r.error && <Text size="sm">{r.error}</Text>}
        {r.driver_exit && <Text size="sm">The driver {r.driver_exit} during the run.</Text>}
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
          {checks.map((c, i) => (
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
            </Table.Tr>
          ))}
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
