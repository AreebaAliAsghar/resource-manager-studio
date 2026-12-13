// Unit tests for the form <-> YAML helpers. Run with: npm test (Node's built-in test runner).
import { test } from "node:test";
import assert from "node:assert/strict";
import { addItem, locate, parseIssuePath, parseSpec, removeItem, setIn } from "../src/specDoc.ts";

const LED = `# Simulated status LED.
#   cat /dev/led -> power=false

name: led
description: Simulated status LED.
path: /dev/led
permissions: "0666"

state:
  - name: power
    type: bool
    initial: false
  - name: mode
    type: enum
    values: [steady, blink, pulse]
    initial: steady

read:
  format: "power={power} mode={mode}\\n"

write:
  target: power

commands:
  - name: TURN_ON
    kind: action
    field: power
    value: true
`;

test("parses a spec into data", () => {
  const { data, syntaxErrors } = parseSpec(LED);
  assert.equal(syntaxErrors.length, 0);
  assert.equal(data?.name, "led");
  assert.equal(data?.state?.[1].values?.length, 3);
  assert.equal(data?.read?.format, "power={power} mode={mode}\n");
});

test("reports YAML syntax errors with a line number", () => {
  const { data, syntaxErrors } = parseSpec("name: led\nstate: [unclosed\n");
  assert.equal(data, null);
  assert.ok(syntaxErrors.length > 0);
  assert.ok(syntaxErrors[0].line >= 2);
});

test("setIn changes one value and keeps comments, quoting and flow lists", () => {
  const out = setIn(LED, ["state", 0, "initial"], true);
  assert.match(out, /^# Simulated status LED\./);
  assert.match(out, /#   cat \/dev\/led -> power=false/);
  assert.match(out, /permissions: "0666"/);
  assert.match(out, /values: \[steady, blink, pulse\]/);
  assert.equal(parseSpec(out).data?.state?.[0].initial, true);
  // nothing else changed
  assert.equal(out.split("\n").length, LED.split("\n").length);
});

test("setIn keeps the read format's newline escape", () => {
  const out = setIn(LED, ["read", "format"], "{power}\n");
  assert.equal(parseSpec(out).data?.read?.format, "{power}\n");
});

test("setIn with an empty string keeps the key; undefined removes it", () => {
  assert.equal(parseSpec(setIn(LED, ["name"], "")).data?.name, "");
  const removed = setIn(LED, ["write"], undefined);
  assert.equal(parseSpec(removed).data?.write, undefined);
});

test("setIn writes new lists in flow style", () => {
  const out = setIn(LED, ["state", 1, "values"], ["a", "b"]);
  assert.match(out, /values: \[a, b\]/);
});

test("addItem and removeItem edit lists", () => {
  const added = addItem(LED, ["state"], { name: "level", type: "int32", initial: 0 });
  assert.deepEqual(parseSpec(added).data?.state?.map((f) => f.name), ["power", "mode", "level"]);
  const removed = removeItem(added, ["state", 0]);
  assert.deepEqual(parseSpec(removed).data?.state?.map((f) => f.name), ["mode", "level"]);
  const withCommands = addItem("name: x\n", ["commands"], { name: "GET_X", kind: "get", field: "x" });
  assert.equal(parseSpec(withCommands).data?.commands?.[0].name, "GET_X");
});

test("parseIssuePath understands the validator's paths", () => {
  assert.deepEqual(parseIssuePath("state[1].initial"), ["state", 1, "initial"]);
  assert.deepEqual(parseIssuePath("commands[0]"), ["commands", 0]);
  assert.deepEqual(parseIssuePath("name"), ["name"]);
  assert.deepEqual(parseIssuePath(""), []);
});

test("locate points an issue at the right line", () => {
  const lines = LED.split("\n");
  const lineOf = (text: string) => lines.findIndex((l) => l.includes(text)) + 1;
  assert.equal(locate(LED, "name")?.startLine, lineOf("name: led"));
  assert.equal(locate(LED, "state[1].initial")?.startLine, lineOf("initial: steady"));
  assert.equal(locate(LED, "commands[0].value")?.startLine, lineOf("value: true"));
  // A missing key points at its nearest existing parent.
  assert.equal(locate(LED, "state[0].max_length")?.startLine, lineOf("- name: power"));
});
