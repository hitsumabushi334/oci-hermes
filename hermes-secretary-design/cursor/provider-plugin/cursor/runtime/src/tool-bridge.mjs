import {
  create,
  fromBinary,
  fromJson,
  toBinary,
  toJson,
} from "@bufbuild/protobuf";
import { ValueSchema } from "@bufbuild/protobuf/wkt";

import {
  ExecClientMessageSchema,
  McpToolDefinitionSchema,
} from "../gen/agent_pb.js";

const DEFAULT_MAX_RESULT_BYTES = 1024 * 1024;


class CursorToolBridgeError extends Error {
  constructor(code) {
    super(code);
    this.name = "CursorToolBridgeError";
    this.code = code;
  }
}


function advertisedTools(openAITools) {
  const tools = new Map();
  for (const tool of openAITools ?? []) {
    const definition = tool?.function;
    if (
      tool?.type === "function"
      && typeof definition?.name === "string"
      && definition.name
    ) {
      tools.set(definition.name, definition);
    }
  }
  return tools;
}


export function buildMcpToolDefinitions(openAITools) {
  const names = new Set();
  return [...advertisedTools(openAITools).values()].map((definition) => {
    if (names.has(definition.name)) {
      throw new CursorToolBridgeError("CURSOR_TOOL_NAME_DUPLICATE");
    }
    names.add(definition.name);
    const schema = fromJson(
      ValueSchema,
      definition.parameters ?? { type: "object" },
    );
    return create(McpToolDefinitionSchema, {
      name: definition.name,
      providerIdentifier: "hermes",
      toolName: definition.name,
      description: definition.description ?? "",
      inputSchema: toBinary(ValueSchema, schema),
    });
  });
}


function decodeMcpValue(bytes) {
  try {
    return toJson(ValueSchema, fromBinary(ValueSchema, bytes));
  } catch {
    try {
      return JSON.parse(Buffer.from(bytes).toString("utf8"));
    } catch {
      throw new CursorToolBridgeError("CURSOR_MCP_ARGUMENT_INVALID");
    }
  }
}


function descriptor(execMessage, toolName, argumentsValue, resultCase) {
  const cursorArgs = execMessage.message.value;
  return {
    kind: "tool",
    toolName,
    arguments: argumentsValue,
    cursorResultCase: resultCase,
    cursorExecId: execMessage.id,
    cursorAttachableExecId: execMessage.execId,
    cursorToolCallId: cursorArgs.toolCallId ?? "",
    cursorArgs,
  };
}


function execClientMessage(execMessage, messageCase, value) {
  return create(ExecClientMessageSchema, {
    id: execMessage.id,
    execId: execMessage.execId,
    message: { case: messageCase, value },
  });
}


function unsupportedResult(execMessage, availableNames) {
  const args = execMessage.message.value;
  const reason = "Hermes capability is not advertised";
  let messageCase;
  let value;
  switch (execMessage.message.case) {
    case "readArgs":
      messageCase = "readResult";
      value = {
        result: {
          case: "rejected",
          value: { path: args.path, reason },
        },
      };
      break;
    case "grepArgs":
      messageCase = "grepResult";
      value = {
        result: { case: "error", value: { error: reason } },
      };
      break;
    case "lsArgs":
      messageCase = "lsResult";
      value = {
        result: {
          case: "rejected",
          value: { path: args.path, reason },
        },
      };
      break;
    case "writeArgs":
      messageCase = "writeResult";
      value = {
        result: {
          case: "rejected",
          value: { path: args.path, reason },
        },
      };
      break;
    case "shellArgs":
      messageCase = "shellResult";
      value = {
        result: {
          case: "rejected",
          value: {
            command: args.command,
            workingDirectory: args.workingDirectory,
            reason,
          },
        },
      };
      break;
    case "shellStreamArgs":
      messageCase = "shellStream";
      value = {
        event: {
          case: "rejected",
          value: {
            command: args.command,
            workingDirectory: args.workingDirectory,
            reason,
          },
        },
      };
      break;
    case "deleteArgs":
      messageCase = "deleteResult";
      value = {
        result: {
          case: "rejected",
          value: { path: args.path, reason },
        },
      };
      break;
    case "diagnosticsArgs":
      messageCase = "diagnosticsResult";
      value = {
        result: {
          case: "rejected",
          value: { path: args.path, reason },
        },
      };
      break;
    case "mcpArgs":
      messageCase = "mcpResult";
      value = {
        result: {
          case: "toolNotFound",
          value: {
            name: args.toolName || args.name,
            availableTools: availableNames,
          },
        },
      };
      break;
    default:
      throw new CursorToolBridgeError("CURSOR_EXEC_UNSUPPORTED");
  }
  return {
    kind: "unsupported",
    result: execClientMessage(execMessage, messageCase, value),
  };
}


function powerShellLiteral(value) {
  return `'${String(value).replaceAll("'", "''")}'`;
}


function posixLiteral(value) {
  return `'${String(value).replaceAll("'", "'\"'\"'")}'`;
}


export function mapExecToHermesTool(
  execMessage,
  openAITools,
  { platform = process.platform } = {},
) {
  const tools = advertisedTools(openAITools);
  const args = execMessage.message.value;
  let mapped;
  switch (execMessage.message.case) {
    case "readArgs":
      mapped = tools.has("read_file")
        ? descriptor(execMessage, "read_file", { path: args.path }, "readResult")
        : undefined;
      break;
    case "grepArgs": {
      const argumentsValue = {
        target: "content",
        pattern: args.pattern,
        path: args.path || ".",
      };
      if (args.glob) {
        argumentsValue.file_glob = args.glob;
      }
      if (args.context) {
        argumentsValue.context = args.context;
      }
      mapped = tools.has("search_files")
        ? descriptor(
          execMessage,
          "search_files",
          argumentsValue,
          "grepResult",
        )
        : undefined;
      break;
    }
    case "lsArgs":
      mapped = tools.has("search_files")
        ? descriptor(
          execMessage,
          "search_files",
          { target: "files", pattern: "*", path: args.path || "." },
          "lsResult",
        )
        : undefined;
      break;
    case "writeArgs":
      mapped = (
        tools.has("write_file")
        && !(args.fileBytes?.length > 0)
      ) ? descriptor(
          execMessage,
          "write_file",
          { path: args.path, content: args.fileText },
          "writeResult",
        ) : undefined;
      break;
    case "shellArgs":
    case "shellStreamArgs": {
      const argumentsValue = { command: args.command };
      if (args.workingDirectory) {
        argumentsValue.workdir = args.workingDirectory;
      }
      mapped = tools.has("terminal")
        ? descriptor(
          execMessage,
          "terminal",
          argumentsValue,
          execMessage.message.case === "shellArgs"
            ? "shellResult"
            : "shellStream",
        )
        : undefined;
      break;
    }
    case "deleteArgs": {
      const command = platform === "win32"
        ? `Remove-Item -LiteralPath ${powerShellLiteral(args.path)}`
        : `rm -- ${posixLiteral(args.path)}`;
      mapped = tools.has("terminal")
        ? descriptor(
          execMessage,
          "terminal",
          { command },
          "deleteResult",
        )
        : undefined;
      break;
    }
    case "diagnosticsArgs": {
      const name = ["diagnostics", "read_lints"].find(
        (candidate) => tools.has(candidate),
      );
      mapped = name
        ? descriptor(
          execMessage,
          name,
          { path: args.path },
          "diagnosticsResult",
        )
        : undefined;
      break;
    }
    case "mcpArgs": {
      const name = args.toolName || args.name;
      const argumentsValue = {};
      for (const [key, value] of Object.entries(args.args ?? {})) {
        argumentsValue[key] = decodeMcpValue(value);
      }
      mapped = tools.has(name)
        ? descriptor(
          execMessage,
          name,
          argumentsValue,
          "mcpResult",
        )
        : undefined;
      break;
    }
    default:
      mapped = undefined;
  }
  return mapped ?? unsupportedResult(execMessage, [...tools.keys()]);
}


function parseToolContent(toolMessage, maxResultBytes) {
  if (toolMessage?.role !== "tool") {
    throw new CursorToolBridgeError("CURSOR_TOOL_RESULT_ROLE_INVALID");
  }
  const text = typeof toolMessage.content === "string"
    ? toolMessage.content
    : JSON.stringify(toolMessage.content);
  if (Buffer.byteLength(text, "utf8") > maxResultBytes) {
    throw new CursorToolBridgeError("CURSOR_TOOL_RESULT_TOO_LARGE");
  }
  try {
    return { text, value: JSON.parse(text) };
  } catch {
    return { text, value: { output: text } };
  }
}


function nativeError(descriptorValue, errorText) {
  const args = descriptorValue.cursorArgs;
  switch (descriptorValue.cursorResultCase) {
    case "readResult":
      return {
        result: {
          case: "error",
          value: { path: args.path, error: errorText },
        },
      };
    case "grepResult":
      return { result: { case: "error", value: { error: errorText } } };
    case "lsResult":
      return {
        result: {
          case: "error",
          value: { path: args.path, error: errorText },
        },
      };
    case "writeResult":
      return {
        result: {
          case: "error",
          value: { path: args.path, error: errorText },
        },
      };
    case "shellResult":
      return {
        result: {
          case: "failure",
          value: {
            command: args.command,
            workingDirectory: args.workingDirectory,
            exitCode: 1,
            stderr: errorText,
          },
        },
      };
    case "deleteResult":
      return {
        result: {
          case: "error",
          value: { path: args.path, error: errorText },
        },
      };
    case "diagnosticsResult":
      return {
        result: {
          case: "error",
          value: { path: args.path, error: errorText },
        },
      };
    default:
      throw new CursorToolBridgeError("CURSOR_TOOL_RESULT_CASE_UNSUPPORTED");
  }
}


function groupSearchMatches(matches) {
  const grouped = new Map();
  for (const match of matches ?? []) {
    const path = match.path ?? match.file ?? "";
    if (!path) {
      continue;
    }
    const values = grouped.get(path) ?? [];
    values.push({
      lineNumber: Number(match.line ?? match.line_number ?? 0),
      content: String(match.text ?? match.content ?? ""),
      contentTruncated: match.truncated === true,
      isContextLine: match.is_context_line === true,
    });
    grouped.set(path, values);
  }
  return [...grouped.entries()].map(([file, values]) => ({
    file,
    matches: values,
  }));
}


function successValue(descriptorValue, parsed) {
  const args = descriptorValue.cursorArgs;
  const value = parsed.value;
  switch (descriptorValue.cursorResultCase) {
    case "readResult": {
      const content = String(value.content ?? value.output ?? parsed.text);
      return {
        result: {
          case: "success",
          value: {
            path: args.path,
            totalLines: Number(
              value.total_lines
              ?? value.totalLines
              ?? content.split(/\r?\n/).length,
            ),
            fileSize: BigInt(Buffer.byteLength(content, "utf8")),
            truncated: value.truncated === true,
            output: { case: "content", value: content },
          },
        },
      };
    }
    case "grepResult": {
      const matches = groupSearchMatches(value.matches);
      return {
        result: {
          case: "success",
          value: {
            pattern: args.pattern,
            path: args.path || ".",
            outputMode: "content",
            workspaceResults: {
              hermes: {
                result: {
                  case: "content",
                  value: {
                    matches,
                    totalLines: matches.length,
                    totalMatchedLines: Number(
                      value.total_count ?? value.totalCount ?? matches.length,
                    ),
                    clientTruncated: value.truncated === true,
                  },
                },
              },
            },
          },
        },
      };
    }
    case "lsResult": {
      const files = value.files ?? value.matches ?? [];
      return {
        result: {
          case: "success",
          value: {
            directoryTreeRoot: {
              absPath: args.path || ".",
              childrenFiles: files.map((file) => ({
                name: String(file.path ?? file).split(/[\\/]/).at(-1),
              })),
              childrenWereProcessed: true,
              numFiles: files.length,
            },
          },
        },
      };
    }
    case "writeResult": {
      const content = args.fileText ?? "";
      return {
        result: {
          case: "success",
          value: {
            path: args.path,
            linesCreated: Number(
              value.lines_created
              ?? value.linesCreated
              ?? content.split(/\r?\n/).length,
            ),
            fileSize: Number(
              value.bytes_written
              ?? value.file_size
              ?? Buffer.byteLength(content, "utf8"),
            ),
          },
        },
      };
    }
    case "shellResult": {
      const exitCode = Number(value.exit_code ?? value.exitCode ?? 0);
      const fields = {
        command: args.command,
        workingDirectory: args.workingDirectory,
        exitCode,
        stdout: String(value.stdout ?? value.output ?? ""),
        stderr: String(value.stderr ?? ""),
        executionTime: Number(value.execution_time ?? 0),
      };
      return {
        result: {
          case: exitCode === 0 ? "success" : "failure",
          value: fields,
        },
      };
    }
    case "deleteResult":
      return {
        result: {
          case: "success",
          value: {
            path: args.path,
            deletedFile: args.path,
            fileSize: BigInt(value.file_size ?? 0),
          },
        },
      };
    case "diagnosticsResult":
      return {
        result: {
          case: "success",
          value: {
            path: args.path,
            diagnostics: value.diagnostics ?? [],
            totalDiagnostics: Number(
              value.total_diagnostics
              ?? value.totalDiagnostics
              ?? value.diagnostics?.length
              ?? 0,
            ),
          },
        },
      };
    default:
      throw new CursorToolBridgeError("CURSOR_TOOL_RESULT_CASE_UNSUPPORTED");
  }
}


export function encodeHermesResult(
  descriptorValue,
  toolMessage,
  { maxResultBytes = DEFAULT_MAX_RESULT_BYTES } = {},
) {
  const parsed = parseToolContent(toolMessage, maxResultBytes);
  if (descriptorValue.cursorResultCase === "shellStream") {
    const result = parsed.value;
    const stdout = String(result.stdout ?? result.output ?? "");
    const stderr = String(result.stderr ?? result.error ?? "");
    const exitCode = Math.max(0, Number(
      result.exit_code
      ?? result.exitCode
      ?? (toolMessage.is_error === true || result.error !== undefined ? 1 : 0),
    ));
    const events = [];
    if (stdout) {
      events.push({ case: "stdout", value: { data: stdout } });
    }
    if (stderr) {
      events.push({ case: "stderr", value: { data: stderr } });
    }
    events.push({
      case: "exit",
      value: {
        code: exitCode,
        cwd: descriptorValue.cursorArgs.workingDirectory ?? "",
        aborted: false,
      },
    });
    return events.map((event) => create(ExecClientMessageSchema, {
      id: descriptorValue.cursorExecId,
      execId: descriptorValue.cursorAttachableExecId,
      message: {
        case: "shellStream",
        value: { event },
      },
    }));
  }
  let value;
  if (descriptorValue.cursorResultCase === "mcpResult") {
    value = {
      result: {
        case: "success",
        value: {
          content: [{
            content: {
              case: "text",
              value: { text: parsed.text },
            },
          }],
          isError: (
            toolMessage.is_error === true
            || parsed.value?.is_error === true
            || parsed.value?.error !== undefined
          ),
        },
      },
    };
  } else if (
    toolMessage.is_error === true
    || parsed.value?.is_error === true
    || parsed.value?.error !== undefined
  ) {
    value = nativeError(
      descriptorValue,
      String(parsed.value?.error ?? "Hermes tool failed"),
    );
  } else {
    value = successValue(descriptorValue, parsed);
  }
  return create(ExecClientMessageSchema, {
    id: descriptorValue.cursorExecId,
    execId: descriptorValue.cursorAttachableExecId,
    message: { case: descriptorValue.cursorResultCase, value },
  });
}
