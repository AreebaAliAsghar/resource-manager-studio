import {
  ActionIcon, Button, Group, Input, NumberInput, Select, Stack, Switch, TagsInput, Text, TextInput, Tooltip,
} from "@mantine/core";
import { IconPlus, IconTrash } from "@tabler/icons-react";
import type { ReactNode } from "react";
import {
  COMMAND_KINDS, STATE_TYPES, addItem, defaultInitial, removeItem, setIn,
  type CommandData, type RobustnessData, type SpecData, type SpecPath, type StateFieldData,
} from "../specDoc";

interface Props {
  yaml: string;
  data: SpecData;
  onChange: (yaml: string) => void;
}

// The read format is shown with "\n" escaped, so it fits on one line.
const showEscapes = (s: string) => s.replace(/\\/g, "\\\\").replace(/\n/g, "\\n").replace(/\t/g, "\\t");
const readEscapes = (s: string) => s.replace(/\\(\\|n|t)/g, (_, c) => (c === "n" ? "\n" : c === "t" ? "\t" : "\\"));

export function FormEditor({ yaml, data, onChange }: Props) {
  const set = (path: SpecPath, value: unknown) => onChange(setIn(yaml, path, value));
  const state = data.state ?? [];
  const commands = data.commands ?? [];
  const fieldNames = state.map((f) => f.name).filter((n): n is string => !!n);

  // Renaming a field also renames every reference to it, so the spec stays valid.
  const renameField = (index: number, oldName: string | undefined, newName: string) => {
    let text = setIn(yaml, ["state", index, "name"], newName);
    if (oldName) {
      if (data.write?.target === oldName) text = setIn(text, ["write", "target"], newName);
      commands.forEach((c, i) => {
        if (c.field === oldName) text = setIn(text, ["commands", i, "field"], newName);
      });
      const format = data.read?.format;
      if (format && format.includes(`{${oldName}}`)) {
        text = setIn(text, ["read", "format"], format.split(`{${oldName}}`).join(`{${newName}}`));
      }
    }
    onChange(text);
  };

  const changeType = (index: number, field: StateFieldData, type: string) => {
    let text = setIn(yaml, ["state", index, "type"], type);
    const values = type === "enum" ? (field.values?.length ? field.values : ["off", "on"]) : undefined;
    text = setIn(text, ["state", index, "values"], values);
    text = setIn(text, ["state", index, "max_length"], undefined);
    if (type !== "int32" && type !== "uint32") {
      text = setIn(text, ["state", index, "min"], undefined);
      text = setIn(text, ["state", index, "max"], undefined);
    }
    text = setIn(text, ["state", index, "initial"], defaultInitial(type, values));
    onChange(text);
  };

  return (
    <Stack gap="lg" p="md">
      <Section title="Device">
        <Group grow align="flex-start">
          <TextInput label="Name" description="lowercase C name" value={data.name ?? ""} classNames={{ input: "mono" }}
            onChange={(e) => set(["name"], e.currentTarget.value)} />
          <TextInput label="Path" description="where it appears" value={data.path ?? ""} classNames={{ input: "mono" }}
            onChange={(e) => set(["path"], e.currentTarget.value)} />
          <TextInput label="Permissions" description="octal" w={90} value={data.permissions ?? ""} classNames={{ input: "mono" }}
            onChange={(e) => set(["permissions"], e.currentTarget.value || undefined)} />
        </Group>
        <TextInput label="Description" value={data.description ?? ""} mt="xs"
          onChange={(e) => set(["description"], e.currentTarget.value)} />
      </Section>

      <Section
        title={`State · ${state.length}`}
        action={
          <Button size="compact-xs" variant="light" leftSection={<IconPlus size={14} />} disabled={state.length >= 8}
            onClick={() => onChange(addItem(yaml, ["state"], { name: `field${state.length + 1}`, type: "int32", initial: 0 }))}>
            Add field
          </Button>
        }
      >
        <Stack gap="xs">
          {state.map((field, i) => (
            <div className="item-card" key={i}>
              <Group gap="xs" align="flex-end" wrap="nowrap">
                <TextInput label="Field" size="xs" flex={1} miw={110} value={field.name ?? ""} classNames={{ input: "mono" }}
                  onChange={(e) => renameField(i, field.name, e.currentTarget.value)} />
                <Select label="Type" size="xs" w={92} data={[...STATE_TYPES]} value={field.type ?? null} allowDeselect={false}
                  onChange={(v) => v && changeType(i, field, v)} />
                <InitialInput field={field} onChange={(v) => set(["state", i, "initial"], v)} />
                <Remove label="Remove field" onClick={() => onChange(removeItem(yaml, ["state", i]))} disabled={state.length <= 1} />
              </Group>
              {field.type === "enum" && (
                <TagsInput mt={6} size="xs" label="Values" placeholder="add a value, press Enter" value={(field.values ?? []).map(String)}
                  onChange={(v) => set(["state", i, "values"], v.length ? v : undefined)} />
              )}
              {(field.type === "int32" || field.type === "uint32") && (
                <Group gap="xs" mt={6} align="flex-end">
                  <NumberInput size="xs" w={110} label="Min" placeholder="no limit" allowDecimal={false}
                    allowNegative={field.type === "int32"} value={field.min ?? ""}
                    onChange={(v) => set(["state", i, "min"], v === "" ? undefined : Number(v))} />
                  <NumberInput size="xs" w={110} label="Max" placeholder="no limit" allowDecimal={false}
                    allowNegative={field.type === "int32"} value={field.max ?? ""}
                    onChange={(v) => set(["state", i, "max"], v === "" ? undefined : Number(v))} />
                  <Text size="xs" c="dimmed" mb={6}>values outside are rejected with EINVAL</Text>
                </Group>
              )}
              {field.type === "string" && (
                <NumberInput mt={6} size="xs" w={160} label="Max length" placeholder="32" min={1} max={128} allowDecimal={false}
                  value={field.max_length ?? ""} onChange={(v) => set(["state", i, "max_length"], v === "" ? undefined : Number(v))} />
              )}
            </div>
          ))}
        </Stack>
      </Section>

      <Section title="Read and write">
        <TextInput
          label="Read format" classNames={{ input: "mono" }}
          description={<>What <code>cat</code> prints. Insert a field with {"{name}"}; \n is a new line.</>}
          value={showEscapes(data.read?.format ?? "")}
          onChange={(e) => set(["read", "format"], readEscapes(e.currentTarget.value))}
        />
        <Group gap={6} mt={6}>
          {fieldNames.map((n) => (
            <Button key={n} size="compact-xs" variant="default" className="mono"
              onClick={() => set(["read", "format"], (data.read?.format ?? "").replace(/\n?$/, (end) => `{${n}}${end}`))}>
              {`{${n}}`}
            </Button>
          ))}
        </Group>
        <Select
          mt="sm" label="write() updates" description="the field that echo writes to"
          data={[{ value: "", label: "nothing (read-only device)" }, ...fieldNames.map((n) => ({ value: n, label: n }))]}
          value={data.write?.target ?? ""} allowDeselect={false}
          onChange={(v) => onChange(v ? setIn(yaml, ["write", "target"], v) : setIn(yaml, ["write"], undefined))}
        />
      </Section>

      <Section
        title={`devctl commands · ${commands.length}`}
        action={
          <Button size="compact-xs" variant="light" leftSection={<IconPlus size={14} />} disabled={commands.length >= 16 || !fieldNames.length}
            onClick={() => onChange(addItem(yaml, ["commands"], { name: `GET_${(fieldNames[0] ?? "VALUE").toUpperCase()}`, kind: "get", field: fieldNames[0] ?? "" }))}>
            Add command
          </Button>
        }
      >
        <Stack gap={6}>
          {commands.length === 0 && <Text size="sm" c="dimmed">No commands: the device is used with read and write only.</Text>}
          {commands.map((cmd, i) => (
            <CommandRow key={i} cmd={cmd} fields={fieldNames} state={state}
              onSet={(key, v) => set(["commands", i, key], v)}
              onKind={(kind) => {
                let text = setIn(yaml, ["commands", i, "kind"], kind);
                const f = state.find((s) => s.name === cmd.field);
                text = setIn(text, ["commands", i, "value"], kind === "action" ? defaultInitial(f?.type ?? "int32", f?.values) : undefined);
                onChange(text);
              }}
              onRemove={() => onChange(removeItem(yaml, ["commands", i]))} />
          ))}
        </Stack>
      </Section>

      <RobustnessSection data={data.robustness ?? {}} set={(key, v) => set(["robustness", key], v)} />
    </Stack>
  );
}

/** Promises about bad requests (spec §2.4). A value equal to the default is removed, to keep the YAML short. */
function RobustnessSection({ data, set }: { data: RobustnessData; set: (key: string, v: unknown) => void }) {
  const flag = (key: keyof RobustnessData, label: string, hint: string) => {
    const on = data[key] !== false;
    return (
      <Switch size="sm" checked={on} label={<Text size="sm">{label}</Text>}
        description={hint} onChange={(e) => set(key, e.currentTarget.checked ? undefined : false)} />
    );
  };
  return (
    <Section title="Robustness promises">
      <Stack gap={10}>
        {flag("oversized_write", "Oversized writes", "a write() over 256 bytes fails with EINVAL")}
        {flag("short_payloads", "Short payloads", "a get or set one byte too short fails with EINVAL")}
        {flag("write_access", "Write access", "set and action commands need a descriptor opened for writing (EBADF)")}
        <Group grow>
          <NumberInput size="xs" label="Unknown commands" description="codes that must fail with ENOTTY (0–3)"
            min={0} max={3} allowDecimal={false} value={data.unknown_commands ?? 3}
            onChange={(v) => set("unknown_commands", v === "" || Number(v) === 3 ? undefined : Number(v))} />
          <NumberInput size="xs" label="Concurrent clients" description="processes at once, all answered (0–16)"
            min={0} max={16} allowDecimal={false} value={data.concurrent_clients ?? 4}
            onChange={(v) => set("concurrent_clients", v === "" || Number(v) === 4 ? undefined : Number(v))} />
        </Group>
      </Stack>
    </Section>
  );
}

function Section({ title, action, children }: { title: string; action?: ReactNode; children: ReactNode }) {
  return (
    <div>
      <Group justify="space-between" mb={8}>
        <Text className="column-title">{title}</Text>
        {action}
      </Group>
      {children}
    </div>
  );
}

function Remove({ label, onClick, disabled }: { label: string; onClick: () => void; disabled?: boolean }) {
  return (
    <Tooltip label={label}>
      <ActionIcon variant="subtle" color="red" onClick={onClick} disabled={disabled} aria-label={label} mb={2}>
        <IconTrash size={15} />
      </ActionIcon>
    </Tooltip>
  );
}

function ValueInput({ type, values, value, onChange, label, w = 130 }: {
  type?: string; values?: unknown[]; value: unknown; onChange: (v: unknown) => void; label: string; w?: number;
}) {
  if (type === "bool") {
    return (
      <Input.Wrapper label={label} size="xs" w={w}>
        <Switch size="md" mt={4} mb={5} checked={value === true} aria-label={label}
          label={<Text size="xs" className="mono">{value === true ? "true" : "false"}</Text>}
          onChange={(e) => onChange(e.currentTarget.checked)} />
      </Input.Wrapper>
    );
  }
  if (type === "enum") {
    return (
      <Select label={label} size="xs" w={w} data={(values ?? []).map(String)} value={value == null ? null : String(value)}
        allowDeselect={false} onChange={(v) => onChange(v ?? undefined)} />
    );
  }
  if (type === "int32" || type === "uint32") {
    return (
      <NumberInput label={label} size="xs" w={w} allowDecimal={false} allowNegative={type === "int32"}
        value={typeof value === "number" ? value : ""} onChange={(v) => onChange(v === "" ? undefined : Number(v))} />
    );
  }
  return (
    <TextInput label={label} size="xs" w={w} value={value == null ? "" : String(value)}
      onChange={(e) => onChange(e.currentTarget.value)} />
  );
}

function InitialInput({ field, onChange }: { field: StateFieldData; onChange: (v: unknown) => void }) {
  return <ValueInput label="Initial" w={104} type={field.type} values={field.values} value={field.initial} onChange={onChange} />;
}

function CommandRow({ cmd, fields, state, onSet, onKind, onRemove }: {
  cmd: CommandData; fields: string[]; state: StateFieldData[];
  onSet: (key: string, v: unknown) => void; onKind: (kind: string) => void; onRemove: () => void;
}) {
  const target = state.find((s) => s.name === cmd.field);
  return (
    <div className="item-card">
      <Group gap="xs" align="flex-end" wrap="nowrap">
        <TextInput label="Command" size="xs" flex={1} value={cmd.name ?? ""} classNames={{ input: "mono" }}
          onChange={(e) => onSet("name", e.currentTarget.value.toUpperCase())} />
        <Select label="Kind" size="xs" w={86} data={[...COMMAND_KINDS]} value={cmd.kind ?? null} allowDeselect={false}
          onChange={(v) => v && onKind(v)} />
        <Select label="Field" size="xs" w={118} data={fields} value={cmd.field ?? null} allowDeselect={false}
          onChange={(v) => v && onSet("field", v)} />
        {cmd.kind === "action" ? (
          <ValueInput label="Sets to" w={100} type={target?.type} values={target?.values} value={cmd.value} onChange={(v) => onSet("value", v)} />
        ) : (
          <div style={{ width: 100 }} />
        )}
        <Remove label="Remove command" onClick={onRemove} />
      </Group>
    </div>
  );
}
