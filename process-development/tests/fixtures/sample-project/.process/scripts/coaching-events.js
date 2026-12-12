// Stream the assigned harness's private session files. Only timestamps and counts leave the worker.
const fs = require("node:fs");
const path = require("node:path");
const readline = require("node:readline");
const {createHash} = require("node:crypto");

const roots = {claude: ".claude/projects", codex: ".codex/sessions", copilot: ".copilot/session-state"};

function countEvent(harness, event, questions) {
  const counts = {entries:1, toolCalls:0, messages:0, queued:0, answers:0, denials:0, failedTools:0};
  if (harness === "claude") {
    const content = event.message?.content;
    const blocks = Array.isArray(content) ? content.filter(block => block && typeof block === "object") : [];
    if (event.type === "assistant") {
      for (const block of blocks.filter(b => b.type === "tool_use")) {
        counts.toolCalls++;
        if (block.name === "AskUserQuestion" && typeof block.id === "string") questions.add(block.id);
      }
    } else if (event.type === "user") {
      const results = blocks.filter(b => b.type === "tool_result");
      if (!results.length && !event.isMeta) counts.messages++;
      for (const block of results) {
        if (block.is_error) counts.failedTools++;
        if (questions.delete(block.tool_use_id) && !block.is_error) counts.answers++;
        if (block.is_error && /the user said:/i.test(JSON.stringify(block.content))) counts.denials++;
      }
    } else if (event.type === "attachment" && event.attachment?.type === "queued_command"
               && event.attachment.origin?.kind === "human") counts.queued++;
  } else if (harness === "codex") {
    if (event.type === "event_msg" && event.payload?.type === "user_message") counts.messages++;
    if (event.type === "response_item" && ["function_call","custom_tool_call"].includes(event.payload?.type)) counts.toolCalls++;
    if (event.type === "item.started" && event.item?.type === "mcp_tool_call") counts.toolCalls++;
    if (event.type === "item.completed" && event.item?.type === "mcp_tool_call" &&
        (event.item.error || event.item.status === "failed" || event.item.result?.isError)) counts.failedTools++;
  } else {
    if (event.type === "tool.execution_start") counts.toolCalls++;
    if (event.type === "tool.execution_complete" && event.data?.success === false) counts.failedTools++;
    if (event.type === "user.message") counts.messages++;
  }
  return counts;
}

async function collect(home, harness) {
  if (!Object.hasOwn(roots, harness)) throw Error("unknown coaching source");
  const root = path.join(await fs.promises.realpath(home), roots[harness]);
  const result = {harness, unread:0, sessions:[]};
  async function visit(dir) {
    let children;
    try {
      if (await fs.promises.realpath(dir) !== dir) { result.unread++; return; }
      children = await fs.promises.readdir(dir, {withFileTypes:true});
    } catch { result.unread++; return; }
    for (const entry of children) {
      const file = path.join(dir, entry.name);
      if (entry.isDirectory()) { await visit(file); continue; }
      if (entry.isSymbolicLink()) { result.unread++; continue; }
      if (!entry.isFile() || !(harness === "copilot" ? entry.name === "events.jsonl" : entry.name.endsWith(".jsonl"))) continue;
      const name = path.relative(root, file);
      const source = createHash("sha256").update(name).digest("hex");
      const rows = new Map(), questions = new Set();
      let unread = 0;
      let nested = name.split(path.sep).includes("subagents");
      const input = fs.createReadStream(file, {flags:fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW | fs.constants.O_NONBLOCK});
      try {
        const lines = readline.createInterface({input, crlfDelay:Infinity});
        for await (const line of lines) {
          if (!line.trim()) continue;
          let event;
          try { event = JSON.parse(line); } catch { unread++; continue; }
          const second = Math.floor(Date.parse(event?.timestamp) / 1000);
          if (!Number.isSafeInteger(second) || second < 0) { unread++; continue; }
          if (harness === "codex" && event.type === "session_meta" &&
              (event.payload?.parent_thread_id || event.payload?.source?.subagent?.thread_spawn?.parent_thread_id)) {
            nested = true;
          }
          const counts = countEvent(harness, event, questions);
          const current = rows.get(second);
          if (current) {
            for (const key of Object.keys(counts)) current[key] += counts[key];
          } else rows.set(second, counts);
        }
      } catch { unread++; }
      finally { input.destroy(); }
      result.sessions.push({source,nested,unread,rows:[...rows].sort((a,b) => a[0]-b[0])});
    }
  }
  await visit(root);
  result.sessions.sort((a,b) => a.source.localeCompare(b.source));
  return result;
}

// Persist only counters from this one hosted action, in its broker-owned read-only grant.
async function captureHosted(grant, harness) {
  const name = "hosted-metrics.json";
  const source = createHash("sha256").update(path.resolve(grant)).digest("hex");
  const rows = new Map(), questions = new Set();
  let unread = 0;
  for await (const line of readline.createInterface({input:process.stdin,crlfDelay:Infinity})) {
    process.stdout.write(line + "\n");
    try {
      const event = JSON.parse(line);
      const stamp = Math.floor(Date.now()/1000);
      const counts = countEvent(harness,event,questions);
      const current = rows.get(stamp);
      if (current) {
        for (const key of Object.keys(counts)) current[key] += counts[key];
      } else rows.set(stamp,counts);
    } catch { unread++; }
    const record = {harness,unread,sessions:[{source,nested:false,unread:0,rows:[...rows]}]};
    const tmp = path.join(grant,name+".new");
    fs.writeFileSync(tmp,JSON.stringify(record),{mode:0o644});
    fs.renameSync(tmp,path.join(grant,name));
  }
}

module.exports = {collect};
if (require.main === module) {
  captureHosted(process.argv[2],process.argv[3]).catch(error => {console.error(error.message); process.exitCode=1;});
}
