import { ActionIcon, Badge, Center, Group, Stack, Tabs, Text, Tooltip } from "@mantine/core";
import { IconCheck, IconCopy, IconFileCode } from "@tabler/icons-react";
import Editor from "@monaco-editor/react";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import type { SpecState } from "../hooks";

interface FileTab {
  path: string;
  label: string;
  language: string;
}

function tabsFor(files: Record<string, string>): FileTab[] {
  const order = (p: string) =>
    p.endsWith("_resmgr.c") ? 0 : p.endsWith("_devctl.h") ? 1 : p.endsWith("_test.c") ? 2 : p === "Makefile" ? 3 : p === "README.md" ? 4 : 5;
  return Object.keys(files)
    .sort((a, b) => order(a) - order(b) || a.localeCompare(b))
    .map((path) => ({
      path,
      label: path.split("/").pop() ?? path,
      language: path.endsWith(".c") || path.endsWith(".h") ? "c" : path.endsWith(".md") ? "markdown"
        : path.endsWith(".yaml") ? "yaml" : path === "Makefile" ? "shell" : "plaintext",
    }));
}

export function CodePreview({ check, toggle }: { check: SpecState; toggle?: ReactNode }) {
  const tabs = useMemo(() => tabsFor(check.files), [check.files]);
  const [active, setActive] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  // Keep the same kind of file open when the device is renamed (thermo_resmgr.c -> led_resmgr.c).
  useEffect(() => {
    if (!tabs.length) return;
    if (active && tabs.some((t) => t.path === active)) return;
    const suffix = active?.replace(/^.*?_(?=resmgr\.c|devctl\.h|test\.c)/, "");
    setActive(tabs.find((t) => suffix && t.path.endsWith(suffix))?.path ?? tabs[0].path);
  }, [tabs, active]);

  const current = tabs.find((t) => t.path === active) ?? tabs[0];
  const content = current ? check.files[current.path] : "";
  const lines = content ? content.split("\n").length - 1 : 0;
  const stale = check.valid === false && tabs.length > 0;

  const copy = async () => {
    await navigator.clipboard.writeText(content);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1200);
  };

  return (
    <div className="column">
      <div className="column-head">
        <Group gap={10}>
          <Text className="column-title">Driver</Text>
          {toggle}
          {stale && <Badge size="sm" color="yellow" variant="light">last valid spec</Badge>}
        </Group>
        {current && (
          <Group gap={8}>
            <Text size="xs" c="dimmed" className="mono">{lines} lines</Text>
            <Tooltip label={copied ? "Copied" : "Copy file"}>
              <ActionIcon variant="subtle" color={copied ? "teal" : "gray"} onClick={copy} aria-label="Copy file">
                {copied ? <IconCheck size={16} /> : <IconCopy size={16} />}
              </ActionIcon>
            </Tooltip>
          </Group>
        )}
      </div>

      {tabs.length > 0 && (
        <Tabs value={current?.path ?? null} onChange={setActive} variant="default" style={{ background: "#12151d" }}>
          <Tabs.List px="xs">
            {tabs.map((t) => (
              <Tabs.Tab key={t.path} value={t.path} className="mono" style={{ fontSize: 12.5 }}>{t.label}</Tabs.Tab>
            ))}
          </Tabs.List>
        </Tabs>
      )}

      <div className="column-body" style={{ opacity: stale ? 0.55 : 1, transition: "opacity 150ms" }}>
        {current ? (
          <div className="fill">
            <Editor
              language={current.language}
              theme="studio-dark"
              value={content}
              path={`preview/${current.path}`}
              options={{
                readOnly: true, domReadOnly: true, fontSize: 13, minimap: { enabled: false },
                scrollBeyondLastLine: false, automaticLayout: true, renderLineHighlight: "none",
                fontFamily: "'JetBrains Mono', 'Cascadia Code', Consolas, monospace", padding: { top: 12 },
                wordWrap: current.language === "markdown" ? "on" : "off",
              }}
            />
          </div>
        ) : (
          <Center className="fill">
            <Stack align="center" gap={6}>
              <IconFileCode size={36} color="#4a5263" />
              <Text c="dimmed" size="sm">The driver, header, test client and Makefile appear here as soon as the spec is valid.</Text>
            </Stack>
          </Center>
        )}
      </div>
    </div>
  );
}
