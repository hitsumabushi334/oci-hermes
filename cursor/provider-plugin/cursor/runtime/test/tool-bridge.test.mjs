import assert from "node:assert/strict";
import test from "node:test";

import {
  create,
  fromBinary,
  fromJson,
  toBinary,
  toJson,
} from "@bufbuild/protobuf";
import { ValueSchema } from "@bufbuild/protobuf/wkt";

import { ExecServerMessageSchema } from "../gen/agent_pb.js";
import {
  buildMcpToolDefinitions,
  encodeHermesResult,
  mapExecToHermesTool,
} from "../dist/cursor-direct-bridge.mjs";


const HERMES_TOOLS = [
  {
    type: "function",
    function: {
      name: "read_file",
      description: "Read a file",
      parameters: {
        type: "object",
        properties: { path: { type: "string" } },
        required: ["path"],
      },
    },
  },
  {
    type: "function",
    function: {
      name: "search_files",
      description: "Search files",
      parameters: {
        type: "object",
        properties: {
          target: { enum: ["content", "files"] },
          pattern: { type: "string" },
          path: { type: "string" },
        },
        required: ["target", "pattern"],
      },
    },
  },
  {
    type: "function",
    function: {
      name: "write_file",
      description: "Write a file",
      parameters: { type: "object" },
    },
  },
  {
    type: "function",
    function: {
      name: "patch",
      description: "Patch a file",
      parameters: { type: "object" },
    },
  },
  {
    type: "function",
    function: {
      name: "terminal",
      description: "Run a command through Hermes",
      parameters: { type: "object" },
    },
  },
  {
    type: "function",
    function: {
      name: "custom_tool",
      description: "A custom Hermes tool",
      parameters: {
        type: "object",
        properties: { nested: { type: "object" } },
      },
    },
  },
];


function execMessage(id, execId, messageCase, value) {
  return create(ExecServerMessageSchema, {
    id,
    execId,
    message: { case: messageCase, value },
  });
}


test("maps Cursor native read, grep, and shell requests to Hermes tools", () => {
  const read = mapExecToHermesTool(
    execMessage(7, "exec-read", "readArgs", {
      path: "a.txt",
      toolCallId: "cursor-read",
    }),
    HERMES_TOOLS,
  );
  const grep = mapExecToHermesTool(
    execMessage(8, "exec-grep", "grepArgs", {
      pattern: "needle",
      path: "src",
      toolCallId: "cursor-grep",
    }),
    HERMES_TOOLS,
  );
  const shell = mapExecToHermesTool(
    execMessage(9, "exec-shell", "shellArgs", {
      command: "Write-Output ok",
      workingDirectory: "C:\\work",
      toolCallId: "cursor-shell",
    }),
    HERMES_TOOLS,
  );

  assert.deepEqual(
    { toolName: read.toolName, arguments: read.arguments },
    { toolName: "read_file", arguments: { path: "a.txt" } },
  );
  assert.equal(read.cursorResultCase, "readResult");
  assert.deepEqual(grep.arguments, {
    target: "content",
    pattern: "needle",
    path: "src",
  });
  assert.equal(shell.toolName, "terminal");
  assert.deepEqual(shell.arguments, {
    command: "Write-Output ok",
    workdir: "C:\\work",
  });
});


test("decodes MCP protobuf Value arguments and JSON fallback exactly", () => {
  const encodedValue = toBinary(
    ValueSchema,
    fromJson(ValueSchema, { answer: 42, enabled: true }),
  );
  const mapped = mapExecToHermesTool(
    execMessage(10, "exec-mcp", "mcpArgs", {
      name: "custom_tool",
      providerIdentifier: "hermes",
      toolName: "custom_tool",
      toolCallId: "cursor-mcp",
      args: {
        nested: encodedValue,
        fallback: Buffer.from("{\"value\":\"json\"}", "utf8"),
      },
    }),
    HERMES_TOOLS,
  );

  assert.equal(mapped.toolName, "custom_tool");
  assert.deepEqual(mapped.arguments, {
    nested: { answer: 42, enabled: true },
    fallback: { value: "json" },
  });
  assert.equal(mapped.cursorResultCase, "mcpResult");
});


test("advertises the exact OpenAI JSON Schemas as Hermes MCP tools", () => {
  const definitions = buildMcpToolDefinitions(HERMES_TOOLS);
  const read = definitions.find((definition) => definition.toolName === "read_file");
  const decoded = fromBinary(ValueSchema, read.inputSchema);

  assert.equal(read.name, "read_file");
  assert.equal(read.providerIdentifier, "hermes");
  assert.equal(read.description, "Read a file");
  assert.deepEqual(
    toJson(ValueSchema, decoded),
    HERMES_TOOLS[0].function.parameters,
  );
});


test("returns an encoded rejected result when Hermes lacks a capability", () => {
  let executionCalls = 0;
  const mapped = mapExecToHermesTool(
    execMessage(11, "exec-read", "readArgs", {
      path: "secret.txt",
      toolCallId: "cursor-read",
    }),
    [],
    { execute: () => executionCalls++ },
  );

  assert.equal(mapped.kind, "unsupported");
  assert.equal(mapped.result.id, 11);
  assert.equal(mapped.result.execId, "exec-read");
  assert.equal(mapped.result.message.case, "readResult");
  assert.equal(mapped.result.message.value.result.case, "rejected");
  assert.equal(executionCalls, 0);
});


test("encodes a Hermes terminal result as Cursor shell stream events", () => {
  const descriptor = mapExecToHermesTool(
    execMessage(15, "exec-stream", "shellStreamArgs", {
      command: "Write-Output ok",
      workingDirectory: "C:\\work",
      toolCallId: "cursor-shell-stream",
    }),
    HERMES_TOOLS,
  );

  const messages = encodeHermesResult(descriptor, {
    role: "tool",
    content: JSON.stringify({
      stdout: "ok\n",
      stderr: "warning\n",
      exit_code: 0,
    }),
  });

  assert.equal(messages.length, 3);
  assert.equal(messages[0].message.value.event.case, "stdout");
  assert.equal(messages[0].message.value.event.value.data, "ok\n");
  assert.equal(messages[1].message.value.event.case, "stderr");
  assert.equal(messages[2].message.value.event.case, "exit");
  assert.equal(messages[2].message.value.event.value.code, 0);
});


test("encodes Hermes read, terminal, and MCP results for Cursor", () => {
  const readDescriptor = mapExecToHermesTool(
    execMessage(12, "exec-read", "readArgs", {
      path: "a.txt",
      toolCallId: "cursor-read",
    }),
    HERMES_TOOLS,
  );
  const readResult = encodeHermesResult(readDescriptor, {
    role: "tool",
    content: JSON.stringify({ content: "a\nb\n", total_lines: 2 }),
  });
  assert.equal(
    readResult.message.value.result.value.output.value,
    "a\nb\n",
  );
  assert.equal(readResult.message.value.result.value.totalLines, 2);

  const shellDescriptor = mapExecToHermesTool(
    execMessage(13, "exec-shell", "shellArgs", {
      command: "Write-Output ok",
      workingDirectory: "C:\\work",
      toolCallId: "cursor-shell",
    }),
    HERMES_TOOLS,
  );
  const shellResult = encodeHermesResult(shellDescriptor, {
    role: "tool",
    content: JSON.stringify({
      output: "ok\n",
      stderr: "",
      exit_code: 0,
    }),
  });
  assert.equal(shellResult.message.value.result.case, "success");
  assert.equal(shellResult.message.value.result.value.stdout, "ok\n");
  assert.equal(shellResult.message.value.result.value.exitCode, 0);

  const mcpDescriptor = mapExecToHermesTool(
    execMessage(14, "exec-mcp", "mcpArgs", {
      name: "custom_tool",
      toolName: "custom_tool",
      toolCallId: "cursor-mcp",
      args: {},
    }),
    HERMES_TOOLS,
  );
  const mcpResult = encodeHermesResult(mcpDescriptor, {
    role: "tool",
    content: JSON.stringify({ error: "denied" }),
    is_error: true,
  });
  assert.equal(mcpResult.message.value.result.case, "success");
  assert.equal(mcpResult.message.value.result.value.isError, true);
  assert.equal(
    mcpResult.message.value.result.value.content[0].content.value.text,
    "{\"error\":\"denied\"}",
  );
});
