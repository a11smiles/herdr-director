// MCP stdio server launched inside an assigned worker. The host forwards only stdio.
"use strict";
const readline = require("node:readline");
const fs = require("node:fs");
const { spawnSync } = require("node:child_process");

const workspace = {
  name: "workspace",
  description: "Run a shell command in your assigned isolated project checkout. Each command starts in the checkout root.",
  inputSchema: {
    type: "object",
    properties: { command: { type: "string", minLength: 1, maxLength: 65536 } },
    required: ["command"],
    additionalProperties: false,
  },
};
const director = fs.existsSync("/run/process-guidance/director.md");
if (director) {
  workspace.description += " You are the project Director. On start run process-director start. " +
    "After a context clear or on resume run process-director resume. Read /run/process-guidance/hosted-brief.txt for your assignment.";
}

function result(method, params) {
  switch (method) {
    case "initialize":
      return {
        protocolVersion: ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"].includes(params.protocolVersion)
          ? params.protocolVersion : "2025-06-18",
        capabilities: { tools: {} },
        serverInfo: { name: "process-worker", version: "1" },
        ...(director ? { instructions: workspace.description } : {}),
      };
    case "ping": return {};
    case "tools/list": return { tools: [workspace] };
    case "resources/list": return { resources: [] };
    case "resources/templates/list": return { resourceTemplates: [] };
    case "tools/call": {
      const args = params.arguments ?? {};
      if (params.name !== workspace.name || Object.keys(args).length !== 1 ||
          typeof args.command !== "string" || !args.command.length || args.command.length > 65536 ||
          args.command.includes("\0")) {
        throw { code: -32602, message: "Expected a workspace command" };
      }
      const run = spawnSync("/bin/sh", ["-c", args.command], {
        encoding: "utf8", timeout: 300000, maxBuffer: 1048576, killSignal: "SIGKILL",
      });
      return {
        isError: run.status !== 0,
        content: [{ type: "text", text: JSON.stringify({
          exit: run.status, signal: run.signal, stdout: run.stdout, stderr: run.stderr,
          error: run.error?.code,
          ...(run.error?.code === "EAGAIN" ? { hint: "The worker is at its process limit and nothing was run. " +
            "Wait for the commands you started earlier to end or stop them, then call again; run one at a time." } : {}),
        }) }],
      };
    }
    default: throw { code: -32601, message: "Unknown method" };
  }
}

const stream = readline.createInterface({ input: process.stdin });
stream.on("line", line => {
  let request;
  let reply;
  try {
    request = JSON.parse(line);
    if (request.id === undefined) return;
    reply = { result: result(request.method, request.params ?? {}) };
  } catch (error) {
    reply = { error: { code: error.code ?? -32700, message: error.message } };
  }
  process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id: request?.id ?? null, ...reply }) + "\n");
});
