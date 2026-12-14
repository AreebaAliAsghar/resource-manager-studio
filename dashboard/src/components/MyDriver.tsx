import { Alert, Badge, Button, Center, FileButton, Group, Stack, Switch, Tabs, Text, Tooltip } from "@mantine/core";
import { IconAlertTriangle, IconBug, IconFileUpload, IconFlask, IconWand } from "@tabler/icons-react";
import Editor from "@monaco-editor/react";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import type { ReferenceDriver } from "../api";
import type { SpecState } from "../hooks";

interface Props {
  toggle: ReactNode;
  check: SpecState;
  files: Record<string, string>;
  onFiles: (files: Record<string, string>) => void;
  bugs: string[];
  onBugs: (bugs: string[]) => void;
  reference: ReferenceDriver | null;
}

const EDITOR_OPTIONS = {
  fontSize: 13, minimap: { enabled: false }, scrollBeyondLastLine: false, automaticLayout: true,
  fontFamily: "'JetBrains Mono', 'Cascadia Code', Consolas, monospace", padding: { top: 12 },
} as const;

/** "My driver": the developer's own source, checked against the contract, plus the fault lab (spec §10.1). */
export function MyDriver({ toggle, check, files, onFiles, bugs, onBugs, reference }: Props) {
  const contract = check.summary?.name ?? null;
  const header = Object.keys(check.files).find((p) => p.endsWith("_devctl.h"));
  const sources = Object.keys(files).sort();
  const tabs = useMemo(() => [...sources, ...(header ? [header] : [])], [sources.join("|"), header]);
  const [active, setActive] = useState<string | null>(null);
  useEffect(() => {
    if (!active || !tabs.includes(active)) setActive(tabs[0] ?? null);
  }, [tabs, active]);

  const isReference = !!reference && sources.length === 1 && files[sources[0]] !== undefined
    && sources[0] === Object.keys(reference.files)[0];
  const mismatch = isReference && contract && reference && contract !== reference.contract;

  const loadReference = () => {
    if (!reference) return;
    onFiles({ ...reference.files });
    onBugs([]);
  };

  const openFile = async (file: File | null) => {
    if (!file) return;
    onFiles({ [file.name.replace(/[^A-Za-z0-9_.-]/g, "_")]: await file.text() });
    onBugs([]);
  };

  const current = active ?? tabs[0];
  const editable = !!current && current in files;

  return (
    <div className="column">
      <div className="column-head">
        <Group gap={10}>
          <Text className="column-title">Driver</Text>
          {toggle}
        </Group>
        <Group gap={6}>
          {reference && (
            <Tooltip label={`The hand-written ${reference.contract} driver from examples/handwritten, with planted bugs`}>
              <Button size="compact-sm" variant="light" leftSection={<IconWand size={14} />} onClick={loadReference}>
                Reference driver
              </Button>
            </Tooltip>
          )}
          <FileButton onChange={openFile} accept=".c">
            {(props) => (
              <Button {...props} size="compact-sm" variant="default" leftSection={<IconFileUpload size={14} />}>Open .c</Button>
            )}
          </FileButton>
        </Group>
      </div>

      {sources.length === 0 ? (
        <Center style={{ flex: 1 }} px="xl">
          <Stack align="center" gap="xs" maw={420}>
            <IconFlask size={38} color="#4a5263" />
            <Text fw={600}>Check a driver you wrote</Text>
            <Text size="sm" c="dimmed" ta="center">
              Open your <span className="mono">.c</span> file, or load the hand-written reference driver. It is compiled with
              qcc against the contract header, run on QNX, and given exactly the same checks as a generated driver.
            </Text>
            {reference && <Button mt="xs" leftSection={<IconWand size={16} />} onClick={loadReference}>Load the reference driver</Button>}
          </Stack>
        </Center>
      ) : (
        <>
          {mismatch && (
            <Alert m="sm" mb={0} color="yellow" variant="light" icon={<IconAlertTriangle size={18} />} p="xs">
              <Text size="sm">This driver implements the <b>{reference!.contract}</b> contract, but the contract open now is
                <b> {contract}</b>. Load the {reference!.contract} template to check it.</Text>
            </Alert>
          )}
          {reference && isReference && <FaultLab reference={reference} bugs={bugs} onBugs={onBugs} />}
          <Tabs value={current ?? null} onChange={setActive} style={{ background: "#12151d" }}>
            <Tabs.List px="xs">
              {tabs.map((t) => (
                <Tabs.Tab key={t} value={t} className="mono" style={{ fontSize: 12.5 }}>
                  {t.split("/").pop()}
                  {!(t in files) && <Badge size="xs" ml={6} variant="light" color="gray">contract</Badge>}
                </Tabs.Tab>
              ))}
            </Tabs.List>
          </Tabs>
          <div className="column-body">
            {current && (
              <div className="fill">
                <Editor
                  language="c"
                  theme="studio-dark"
                  path={`mine/${current}`}
                  value={editable ? files[current] : check.files[current] ?? ""}
                  onChange={(v) => editable && onFiles({ ...files, [current]: v ?? "" })}
                  options={{ ...EDITOR_OPTIONS, readOnly: !editable, domReadOnly: !editable }}
                />
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}

function FaultLab({ reference, bugs, onBugs }: { reference: ReferenceDriver; bugs: string[]; onBugs: (b: string[]) => void }) {
  const toggle = (flag: string, on: boolean) => onBugs(on ? [...bugs, flag] : bugs.filter((b) => b !== flag));
  return (
    <div className="fault-lab">
      <Group gap={8} mb={6}>
        <IconBug size={16} color="#ffa94d" />
        <Text size="sm" fw={700}>Fault lab</Text>
        <Text size="xs" c="dimmed">switch on a planted bug, then run: the contract should catch it</Text>
      </Group>
      <div className="fault-grid">
        {reference.bugs.map((b) => {
          const on = bugs.includes(b.flag);
          return (
            <div key={b.flag} className={`fault ${on ? "on" : ""}`} onClick={() => toggle(b.flag, !on)}>
              <Switch size="xs" color="orange" checked={on} onChange={(e) => toggle(b.flag, e.currentTarget.checked)}
                onClick={(e) => e.stopPropagation()} aria-label={b.title} />
              <div style={{ minWidth: 0 }}>
                <Text size="xs" fw={700}>{b.title} <span className="mono fault-flag">-D{b.flag}</span></Text>
                <Text size="xs" c="dimmed" lh={1.35}>{b.description}</Text>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
