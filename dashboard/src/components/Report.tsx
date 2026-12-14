import { Badge, Center, Group, ScrollArea, Stack, Table, Text, Tooltip, UnstyledButton } from "@mantine/core";
import {
  IconAlertOctagon, IconCircleCheckFilled, IconCircleDashed, IconCircleMinus, IconCircleXFilled, IconHeartbeat,
  IconPlayerSkipForward, IconShieldCheck, IconSkull,
} from "@tabler/icons-react";
import type { ReactElement } from "react";
import { GROUP_LABELS, type CheckGroup, type CheckResult, type ContractPromise, type RunDetail, type RunReport } from "../api";

export type Reveal = (line: number) => void;

const DRIVER_STOPPED = "the driver stopped running during this check";

/** The text of one line of the contract, for quoting it on a card. */
function lineText(yaml: string, line: number | null | undefined): string | null {
  if (!line) return null;
  const text = yaml.split("\n")[line - 1];
  return text === undefined ? null : text.replace(/\s+#.*$/, "").trimEnd();
}

function ContractLine({ yaml, line, term, onReveal }: {
  yaml: string; line: number | null | undefined; term?: string; onReveal: Reveal;
}) {
  const text = lineText(yaml, line);
  if (!line || text === null) return term ? <Text size="xs" className="mono" c="dimmed">{term}</Text> : null;
  return (
    <Tooltip label="Show this line in the contract" withArrow position="top-start">
      <UnstyledButton className="contract-line" onClick={() => onReveal(line)}>
        <span className="ln">{line}</span>
        <span className="code">{text.trim()}</span>
        {term && <span className="term">{term}</span>}
      </UnstyledButton>
    </Tooltip>
  );
}

// --------------------------------------------------------------------------
// Violation cards
// --------------------------------------------------------------------------

export function Violations({ report, yaml, onReveal }: { report: RunReport; yaml: string; onReveal: Reveal }) {
  const checks = report.tests?.checks ?? [];
  const failed = checks.filter((c) => c.status === "fail");
  const skipped = checks.filter((c) => c.status === "skip").length;
  const promises = new Map((report.coverage ?? []).map((p) => [p.term, p]));
  const hung = !failed.length && report.result === "fail" && !!report.error;

  if (!failed.length && !hung) {
    return (
      <Center className="fill" px="xl">
        <Stack align="center" gap={6}>
          <IconShieldCheck size={40} color="#20c997" />
          <Text fw={600}>No contract violations</Text>
          <Text size="sm" c="dimmed" ta="center">Every check derived from the contract passed on QNX.</Text>
        </Stack>
      </Center>
    );
  }

  return (
    <ScrollArea className="fill" type="auto">
      <Stack gap="sm" p="sm">
        {hung && (
          <div className="violation">
            <Group gap={8} mb={6}>
              <IconAlertOctagon size={18} color="#ff8787" />
              <Text fw={700} size="sm">The driver stopped answering</Text>
              <Badge size="sm" color="red" variant="light" style={{ textTransform: "none" }}>watchdog</Badge>
            </Group>
            <Text size="sm">{report.error}</Text>
            {report.hint && <Text size="xs" c="dimmed" mt={4}>{report.hint}</Text>}
            <Fate stopped label="Stopped by the watchdog: the client and the driver were killed" />
          </div>
        )}
        {failed.map((c) => (
          <ViolationCard key={c.check} check={c} promise={c.contract ? promises.get(c.contract) : undefined}
            report={report} yaml={yaml} onReveal={onReveal} />
        ))}
        {skipped > 0 && (
          <Group gap={8} px={4}>
            <IconPlayerSkipForward size={15} color="#5c667a" />
            <Text size="xs" c="dimmed">{skipped} later check{skipped === 1 ? " was" : "s were"} skipped: the driver was no longer running.</Text>
          </Group>
        )}
      </Stack>
    </ScrollArea>
  );
}

function ViolationCard({ check, promise, report, yaml, onReveal }: {
  check: CheckResult; promise?: ContractPromise; report: RunReport; yaml: string; onReveal: Reveal;
}) {
  const crashed = check.detail.startsWith(DRIVER_STOPPED);
  const detail = crashed ? check.detail.slice(DRIVER_STOPPED.length).replace(/^;\s*/, "") : check.detail;
  return (
    <div className="violation">
      <Group gap={8} mb={8} wrap="nowrap">
        <IconCircleXFilled size={18} color="#fa5252" style={{ flexShrink: 0 }} />
        <Text fw={700} size="sm" className="mono" style={{ overflowWrap: "anywhere" }}>{check.check}</Text>
        {check.group && (
          <Badge size="sm" variant="light" color="gray" style={{ textTransform: "none", flexShrink: 0 }}>
            {GROUP_LABELS[check.group as CheckGroup] ?? check.group}
          </Badge>
        )}
      </Group>
      {promise && <Text size="xs" c="dimmed" mb={6}>The contract promises: {promise.description}</Text>}
      <ContractLine yaml={yaml} line={check.contract_line} term={check.contract} onReveal={onReveal} />
      <div className="expect-grid">
        <div className="expect">
          <Text size="xs" c="dimmed" fw={600}>EXPECTED</Text>
          <Text size="sm" className="mono" c="teal.3">{check.expected || "—"}</Text>
        </div>
        <div className="actual">
          <Text size="xs" c="dimmed" fw={600}>ACTUAL</Text>
          <Text size="sm" className="mono" c="red.3">{check.actual || "—"}</Text>
        </div>
      </div>
      {detail && <Text size="xs" c="dimmed" mt={6}>{detail}</Text>}
      {crashed
        ? <Fate stopped label={`The driver ${report.driver_exit ?? "stopped running"} while handling this request`} />
        : <Fate label="The driver kept running" />}
    </div>
  );
}

function Fate({ stopped, label }: { stopped?: boolean; label: string }) {
  return (
    <Group gap={6} mt={8} className={`fate ${stopped ? "dead" : "alive"}`}>
      {stopped ? <IconSkull size={14} /> : <IconHeartbeat size={14} />}
      <Text size="xs" fw={600}>{label}</Text>
    </Group>
  );
}

// --------------------------------------------------------------------------
// Coverage map
// --------------------------------------------------------------------------

const PROMISE_ICON: Record<ContractPromise["status"], ReactElement> = {
  verified: <IconCircleCheckFilled size={16} color="#20c997" />,
  failed: <IconCircleXFilled size={16} color="#fa5252" />,
  skipped: <IconPlayerSkipForward size={15} color="#fab005" />,
  not_verified: <IconCircleDashed size={16} color="#8b93a7" />,
  off: <IconCircleMinus size={16} color="#5c667a" />,
};

const PROMISE_WORDS: Record<ContractPromise["status"], string> = {
  verified: "verified", failed: "broken", skipped: "not reached", not_verified: "not verifiable", off: "switched off",
};

export function Coverage({ report, onReveal }: { report: RunReport; onReveal: Reveal }) {
  const items = report.coverage ?? [];
  if (!items.length) {
    return <Center className="fill"><Text size="sm" c="dimmed">The coverage map appears once the checks have run.</Text></Center>;
  }
  const counts = report.coverage_summary ?? null;
  return (
    <ScrollArea className="fill" type="auto">
      <Stack gap={4} p="sm">
        {counts && (
          <Group gap={6} mb={6}>
            {(Object.keys(PROMISE_WORDS) as ContractPromise["status"][]).filter((k) => counts[k]).map((k) => (
              <Badge key={k} size="md" variant="light" leftSection={PROMISE_ICON[k]} style={{ textTransform: "none" }}
                color={k === "verified" ? "teal" : k === "failed" ? "red" : k === "skipped" ? "yellow" : "gray"}>
                {counts[k]} {PROMISE_WORDS[k]}
              </Badge>
            ))}
          </Group>
        )}
        {items.map((p) => (
          <div key={p.term} className={`promise ${p.status}`}>
            {PROMISE_ICON[p.status]}
            <div style={{ minWidth: 0 }}>
              <Group gap={8} wrap="nowrap">
                <Text size="xs" className="mono" fw={700}>{p.term}</Text>
                {p.line && (
                  <UnstyledButton onClick={() => onReveal(p.line!)}>
                    <Text size="xs" c="teal.4" className="mono">line {p.line}</Text>
                  </UnstyledButton>
                )}
              </Group>
              <Text size="xs" c="dimmed">{p.description}</Text>
              {p.reason && p.status !== "verified" && <Text size="xs" c="yellow.4">{p.reason}</Text>}
            </div>
            <Text size="xs" c="dimmed" className="mono" ta="right">
              {p.checks.length ? `${p.checks.length} check${p.checks.length === 1 ? "" : "s"}` : ""}
            </Text>
          </div>
        ))}
      </Stack>
    </ScrollArea>
  );
}

// --------------------------------------------------------------------------
// Compare: the generated driver and a hand-written one, side by side
// --------------------------------------------------------------------------

const STATUS_ICON = (s: CheckResult["status"] | undefined) =>
  s === "pass" ? <IconCircleCheckFilled size={15} color="#20c997" />
    : s === "fail" ? <IconCircleXFilled size={15} color="#fa5252" />
      : s === "skip" ? <IconPlayerSkipForward size={14} color="#5c667a" /> : <Text size="xs" c="dimmed">—</Text>;

function label(run: RunDetail): string {
  const bugs = run.bugs?.length ? ` + ${run.bugs.map((b) => b.replace(/^BUG_/, "")).join(", ")}` : "";
  return run.driver === "hand-written" ? `Hand-written${bugs}` : "Generated";
}

export function Compare({ generated, handwritten }: { generated: RunDetail | null; handwritten: RunDetail | null }) {
  if (!generated?.report || !handwritten?.report) {
    return (
      <Center className="fill" px="xl">
        <Stack align="center" gap={6} maw={380}>
          <Text fw={600}>Compare two drivers</Text>
          <Text size="sm" c="dimmed" ta="center">
            Run the generated driver, then check a hand-written one ({generated?.report ? "done" : "not yet"} ·{" "}
            {handwritten?.report ? "done" : "not yet"}). The two runs appear here side by side, check by check.
          </Text>
        </Stack>
      </Center>
    );
  }
  const runs = [generated, handwritten];
  const reports = runs.map((r) => r.report!);
  const names: string[] = [];
  for (const rep of reports) for (const c of rep.tests?.checks ?? []) if (!names.includes(c.check)) names.push(c.check);
  const byName = reports.map((rep) => new Map((rep.tests?.checks ?? []).map((c) => [c.check, c])));
  const hashes = reports.map((rep) => rep.test_client?.binary_sha256 ?? null);
  const sameClient = !!hashes[0] && hashes[0] === hashes[1];

  return (
    <ScrollArea className="fill" type="auto">
      <Stack gap="xs" p="sm">
        <Group gap={8}>
          <Badge size="md" variant="light" color={sameClient ? "teal" : "yellow"} style={{ textTransform: "none" }}>
            {sameClient ? "Same test client binary" : "Different test clients"}
          </Badge>
          <Text size="xs" c="dimmed" className="mono">sha256 {hashes[1]?.slice(0, 16) ?? "?"}…</Text>
        </Group>
        <Table verticalSpacing={4} horizontalSpacing="xs" fz="xs" withRowBorders={false} stickyHeader>
          <Table.Thead>
            <Table.Tr>
              <Table.Th>Check</Table.Th>
              {runs.map((r, i) => (
                <Table.Th key={i}>
                  <Text size="xs" fw={700}>{label(r)}</Text>
                  <Text size="xs" c={reports[i].result === "pass" ? "teal.4" : "red.4"} fw={600}>
                    {reports[i].result.toUpperCase()} · {reports[i].tests?.passed ?? 0}/{reports[i].tests?.checks.length ?? 0}
                  </Text>
                </Table.Th>
              ))}
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {names.map((n) => {
              const cells = byName.map((m) => m.get(n));
              const differ = cells[0]?.status !== cells[1]?.status;
              return (
                <Table.Tr key={n} bg={differ ? "rgba(250,82,82,0.07)" : undefined}>
                  <Table.Td className="mono" style={{ overflowWrap: "anywhere" }}>{n.replace(/_/g, "_​")}</Table.Td>
                  {cells.map((c, i) => (
                    <Table.Td key={i}>
                      <Group gap={6} wrap="nowrap" align="flex-start">
                        {STATUS_ICON(c?.status)}
                        {differ && c && c.status !== "pass" && (
                          <Text size="xs" className="mono" c="red.3" style={{ overflowWrap: "anywhere" }}>{c.actual}</Text>
                        )}
                      </Group>
                    </Table.Td>
                  ))}
                </Table.Tr>
              );
            })}
          </Table.Tbody>
        </Table>
      </Stack>
    </ScrollArea>
  );
}
