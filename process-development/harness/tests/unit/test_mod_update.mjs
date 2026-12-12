import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync, mkdirSync, rmSync, existsSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { runInNewContext } from "node:vm";
import { registerHooks } from "node:module";
import { test } from "node:test";
import { AGENT_INSTRUCTIONS } from "../../integration/herdr-director/mods/director/lib/instructions.js";

const root = new URL("../../integration/herdr-director/", import.meta.url);
const store = readFileSync(new URL("mods/director/lib/store.js", root), "utf8");
const literal = store.match(/const AGENT_INSTR_SH = (`[\s\S]*?`);\n/)[1];
const command = runInNewContext(literal);

const stub = source => ({url:"data:text/javascript,"+encodeURIComponent(source),shortCircuit:true});
registerHooks({ resolve(spec,context,next) {
  if (spec === "herdr") return stub("export const exec=(...args)=>globalThis.runShell(...args)");
  return next(spec,context);
}});
const {processInstructions} = await import("../../integration/herdr-director/mods/director/lib/process-update.js");

test("Update uses the installed payload before editing each harness and preserves personal text", async () => {
  const dir = mkdtempSync(join(tmpdir(), "mod-update-"));
  try {
    const installed = join(dir, "installed mod");
    mkdirSync(join(installed, "director/bin"), { recursive: true });
    const helper = join(installed, "director/bin/director-process-update");
    writeFileSync(helper, "#!/bin/sh\nprintf 'abc123\\n'\n", { mode: 0o755 });
    const targets = [".claude/CLAUDE.md", ".codex/AGENTS.md", ".copilot/copilot-instructions.md"];
    for (const p of targets) {
      mkdirSync(join(dir, p.split("/")[0]));
      writeFileSync(join(dir, p), "My own settings\n");
    }
    const options = { env:{PATH:"/usr/bin:/bin",HOME:dir,HERDR_APP_HOME:installed}, encoding:"utf8", stdio:["ignore","pipe","pipe"] };
    globalThis.runShell = (program,args) => ({code:0,stdout:execFileSync(program,args,options)});
    let edits = 0;
    globalThis.manageInstructions = (machine,action) => {
      edits++;
      const output = execFileSync("/bin/sh", ["-c",command,"director",AGENT_INSTRUCTIONS,action],options);
      return Object.fromEntries(output.trim().split("\n").map(line=>line.split("|")));
    };
    const update = () => processInstructions(null,"install",globalThis.manageInstructions);
    for (let n = 0; n < 2; n++) {
      assert.deepEqual(await update(), {runtime:"abc123",claude:"yes",codex:"yes",copilot:"yes"});
      for (const p of targets) {
        assert.equal(readFileSync(join(dir, p),"utf8"), "My own settings\n\n" + AGENT_INSTRUCTIONS + "\n");
        assert.ok(existsSync(join(dir,p+".director-bak")));
      }
    }
    writeFileSync(helper, "#!/bin/sh\nexit 2\n");
    await assert.rejects(update);
    assert.equal(edits,2);
    assert.equal(AGENT_INSTRUCTIONS, readFileSync(new URL("director/agent-instructions.md",root),"utf8").trimEnd());
  } finally {
    rmSync(dir,{ recursive:true,force:true });
  }
});

test("selected machine reports a partial update and retries only the missing change", async () => {
  const dir = mkdtempSync(join(tmpdir(), "mod-retry-"));
  try {
    const selected = "remote-workstation";
    const env = {HOME:dir, PATH:"/usr/bin:/bin", CODEX_HOME:join(dir,"private codex")};
    const claude = join(dir, ".claude/CLAUDE.md"), codex = join(env.CODEX_HOME, "AGENTS.md");
    mkdirSync(join(dir,".claude"));
    mkdirSync(env.CODEX_HOME);
    const prefix = "Personal\r\n\r\n";
    const suffix = "\nFooter with trailing spaces   \r\n\n";
    const broken = prefix + "<!-- director:sessions -->\n" + suffix;
    writeFileSync(claude,broken);
    writeFileSync(codex,prefix + "<!-- director:sessions -->\nOLD\n<!-- /director:sessions -->\n" + suffix);
    globalThis.runShell = (program,args,options) => {
      assert.equal(options.on,selected);
      return {code:0,stdout:"installed-version\n"};
    };
    const manage = (machine,action) => {
      assert.equal(machine,selected);
      const output = execFileSync("sh",["-c",command,"director",AGENT_INSTRUCTIONS,action],{env,encoding:"utf8"});
      return Object.fromEntries(output.trim().split("\n").map(row => row.split("|")));
    };
    assert.deepEqual(await processInstructions(selected,"install",manage),
      {runtime:"installed-version",claude:"error",codex:"yes",copilot:"none"});
    assert.equal(readFileSync(claude,"utf8"),broken);
    assert.equal(readFileSync(codex,"utf8"),prefix + AGENT_INSTRUCTIONS + "\n" + suffix);
    writeFileSync(claude,prefix);
    assert.deepEqual(await processInstructions(selected,"install",manage),
      {runtime:"installed-version",claude:"yes",codex:"yes",copilot:"none"});
    assert.equal(readFileSync(codex,"utf8"),prefix + AGENT_INSTRUCTIONS + "\n" + suffix);
    assert.deepEqual(await processInstructions(selected,"remove",manage),{claude:"no",codex:"no",copilot:"none"});
    assert.equal(readFileSync(codex,"utf8"),prefix + suffix);
  } finally {
    rmSync(dir,{recursive:true,force:true});
  }
});
