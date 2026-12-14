import { ActionIcon, Badge, Group, Select, Text, Tooltip } from "@mantine/core";
import { IconRefresh } from "@tabler/icons-react";
import type { Template, TargetStatus } from "../api";

interface Props {
  templates: Template[];
  template: string | null;
  onTemplate: (name: string) => void;
  target: TargetStatus | null;
  serverDown: boolean;
  checking: boolean;
  onRefresh: () => void;
}

export function Header({ templates, template, onTemplate, target, serverDown, checking, onRefresh }: Props) {
  return (
    <header className="header">
      <Group gap={10} wrap="nowrap">
        <div className="brand-mark">rm</div>
        <div>
          <Text fw={700} size="md" lh={1.1}>ResMgr Studio</Text>
          <Text size="xs" c="dimmed" lh={1.2} className="header-tagline">Contract testing for QNX resource managers · generated or hand-written</Text>
        </div>
      </Group>

      <Select
        className="template-select"
        size="sm"
        placeholder="Start from a template"
        aria-label="Template"
        leftSection={<Text size="xs" c="dimmed" pl={6}>Template</Text>}
        leftSectionWidth={72}
        data={templates.map((t) => ({ value: t.name, label: t.name }))}
        renderOption={({ option }) => (
          <div>
            <Text size="sm" fw={600} className="mono">{option.value}</Text>
            <Text size="xs" c="dimmed">{templates.find((t) => t.name === option.value)?.description}</Text>
          </div>
        )}
        value={template}
        onChange={(v) => v && onTemplate(v)}
        allowDeselect={false}
        comboboxProps={{ width: 460 }}
      />

      <Group gap={8} ml="auto" wrap="nowrap">
        <TargetBadge target={target} serverDown={serverDown} />
        <Tooltip label="Check the target now">
          <ActionIcon variant="subtle" color="gray" onClick={onRefresh} loading={checking} aria-label="Check the target now">
            <IconRefresh size={16} />
          </ActionIcon>
        </Tooltip>
      </Group>
    </header>
  );
}

function TargetBadge({ target, serverDown }: { target: TargetStatus | null; serverDown: boolean }) {
  if (serverDown) {
    return (
      <Tooltip label="Start it with: resmgr serve" withArrow>
        <Badge size="lg" color="red" variant="light" leftSection={<Dot color="#fa5252" />}>Server unreachable</Badge>
      </Tooltip>
    );
  }
  if (!target) {
    return <Badge size="lg" color="gray" variant="light">Checking target…</Badge>;
  }
  if (!target.connected) {
    return (
      <Tooltip multiline w={360} withArrow label={<>{target.error}{target.hint ? <><br /><b>Fix:</b> {target.hint}</> : null}</>}>
        <Badge size="lg" color="red" variant="light" leftSection={<Dot color="#fa5252" />} style={{ textTransform: "none" }}>
          QNX disconnected{target.address ? ` · ${target.address}` : ""}
        </Badge>
      </Tooltip>
    );
  }
  return (
    <Tooltip withArrow label={`${target.hostname} · ${target.arch} · ${target.address}`}>
      <Badge size="lg" color="teal" variant="light" leftSection={<Dot color="#20c997" pulse />} style={{ textTransform: "none" }}>
        QNX {target.release} · {Math.round(target.rtt_ms ?? 0)} ms
      </Badge>
    </Tooltip>
  );
}

function Dot({ color, pulse }: { color: string; pulse?: boolean }) {
  return (
    <span
      style={{
        display: "inline-block", width: 8, height: 8, borderRadius: 4, background: color,
        boxShadow: pulse ? `0 0 0 3px ${color}33` : undefined,
      }}
    />
  );
}
