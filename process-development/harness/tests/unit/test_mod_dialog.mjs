import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

const visible = [];
const buttons = new Map();
const calls = [];
let reply;
function element() {
  const builder = new Proxy({}, {
    get(_, method) {
      if (method === "when") return (active, build) => active ? build(builder) : builder;
      if (method === "child") return value => {
        if (typeof value === "string") visible.push(value);
        return builder;
      };
      return () => builder;
    }
  });
  return builder;
}
const widgets = {
  div:element, h_flex:element, v_flex:element, theme:() => ({}), Input:{new:element},
  cfg:() => ({projects:[],refreshSeconds:{github:60}}), configured:() => true,
  machines:() => [{name:"remote"}], machineName:name => name, identities:() => [],
  S:{last:{}}, appHome:() => "/fixture", toastError:() => {},
  chip:text => element().child(text), muted:text => element().child(text),
  button:(id,label,click,style,options) => {
    buttons.set(id,{label,click,disabled:Boolean(options?.disabled)});
    return element().child(label);
  },
  agentInstructions:async (machine,action) => {
    calls.push([machine,action]);
    if (reply instanceof Error) throw reply;
    return reply;
  }
};
globalThis.dialogWidgets = widgets;
const modules = {
  "gpui-kit":"div", "gpui-base":"h_flex v_flex InputState Input TextareaState Textarea",
  herdr:"theme props machines knownAgents closeOverlay run exec settings appHome pickFolder notify",
  "../lib/ui.js":"chip pill button muted glyph", "../lib/nav.js":"openRepos",
  "../lib/store.js":"S cfg projectKey sessionList setStatus statusColor toastError refreshNow loadConfig configured loadRepoIssues machineName repoEntries repoPaths projectsFolder setProjectsFolder tildify expandPath setEditor identities identityFor identityArgv addIdentity removeIdentity setupIdentity agentInstructions"
};
registerHooks({resolve(spec,context,next) {
  if (!Object.hasOwn(modules,spec)) return next(spec,context);
  const source = modules[spec].split(" ").map(name =>
    `export const ${name}=globalThis.dialogWidgets.${name};`).join("\n");
  return {url:"data:text/javascript,"+encodeURIComponent(source),shortCircuit:true};
}});
const {settingsView} = await import("../../integration/herdr-director/mods/director/views/dialogs.js");

test("the settings Update button renders the selected release, partial harness status and installer refusal", async () => {
  const view = Object.create(settingsView);
  view.folderIn = {};
  view.ai = {remote:{state:{runtime:"1111111111111111",claude:"yes",codex:"yes",copilot:"yes"}}};
  let pending;
  const cx = {notify() {}, spawn(operation) {pending=operation(cx);}};
  function render() {
    visible.length = 0;
    buttons.clear();
    view.render(cx);
    return buttons.get("ai-do-remote");
  }
  let button = render();
  assert.equal(button.label,"Update");
  assert.ok(visible.includes("Process 111111111111"));
  reply = {runtime:"2222222222222222",claude:"yes",codex:"error",copilot:"none"};
  button.click(null,cx);
  assert.equal(render().disabled,true);
  await pending;
  button = render();
  assert.ok(visible.includes("Process 222222222222"));
  assert.ok(visible.includes("✓ Claude Code"));
  assert.ok(visible.includes("○ Codex needs repair"));
  assert.ok(visible.includes("– Copilot CLI not installed"));
  assert.equal(button.disabled,false);
  reply = new Error("Release validation failed");
  button.click(null,cx);
  await pending;
  render();
  assert.ok(visible.includes("Release validation failed"));
  assert.deepEqual(calls,[["remote","install"],["remote","install"]]);
});
