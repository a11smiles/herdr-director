// The Inference panel on a machine's page: its llama-server models, their health and speed,
// and the buttons that install, start, stop and share them (lib/inference.js does the work).
import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { theme } from "herdr";
import { button, panel, muted, chip, pill, ago, glyph } from "../lib/ui.js";
import { toastError, machineName } from "../lib/store.js";
import { I, PRESETS, serversOn, statusOf, machineInference, doctor, setUpHelpers, addServer, applyServer, startStop, removeServer, shareEndpoints } from "../lib/inference.js";

// cx is the click handler's own (each callback gets its own; one kept from drawing the panel does nothing).
const act = (cx, title, f) => cx.spawn(async (cx) => { try { await f(); } catch (e) { toastError(title, e); } cx.notify(); });
const fmt = (n, d = 0) => (n == null ? "—" : Number(n).toFixed(d));

function hoursText(h) {
  if (!h) return "Always on";
  return `Local hours ${h.start}–${h.end}${h.timeZone ? ` (${h.timeZone.split("/").pop().replace("_", " ")})` : ""}`;
}

const size = (b) => (b >= 1024 ** 3 ? `${(b / 1024 ** 3).toFixed(1)} GB` : `${Math.round(b / 1024 ** 2)} MB`);
/** "Downloading the model: 289 MB of 2.5 GB (12%) · 3.1 MB/s · about 12 min left", from inference-server's download. */
export function downloadText(d) {
  const parts = [`Downloading the model: ${d.total ? `${size(d.bytes)} of ${size(d.total)} (${Math.min(99, Math.floor((d.bytes / d.total) * 100))}%)` : size(d.bytes)}`];
  if (d.bytesPerSecond > 0) parts.push(`${(d.bytesPerSecond / 1024 ** 2).toFixed(1)} MB/s`);
  if (d.secondsLeft > 0) parts.push(d.secondsLeft < 90 ? "under a minute left" : `about ${Math.round(d.secondsLeft / 60)} min left`);
  return parts.join(" · ");
}

function stateOf(s, st) {
  if (I.busy[s.id]) return ["working", `${I.busy[s.id][0].toUpperCase()}${I.busy[s.id].slice(1)}…`];
  if (!st) return ["idle", "Not applied on this machine yet"];
  if (!st.loaded) return ["idle", st.inHours ? "Stopped" : "Stopped (outside its hours)"];
  if (st.download) return ["working", downloadText(st.download)];
  if (st.health === "loading") return ["working", "Loading the model (the first start downloads it)"];
  if (st.health === "ok") return [st.busy ? "working" : "done", st.busy ? `Serving ${st.busy} of ${st.slots}` : "Ready"];
  return ["blocked", st.error ? `Not answering: ${st.error}` : "Not answering"];
}

function serverRow(s) {
  const t = theme(), st = statusOf(s), [g, label] = stateOf(s, st);
  const running = Boolean(st?.loaded);
  return v_flex().id(`inf-${s.id}`).gap(6).py(8).border_t(1).border_color(t.border)
    .child(h_flex().gap(10).items_center()
      .child(glyph(g))
      .child(div().text_size(13.5).font_semibold().child(s.alias ?? s.id))
      .child(chip(`${s.id} · :${s.port ?? 8080}`, { mono: true }))
      .children((s.tiers ?? ["local"]).map((x) => pill(x, "BLUE", true)))
      .child(div().flex_1())
      .child(button(`inf-${s.id}-toggle`, running ? "Stop" : "Start", (_e, hcx) => act(hcx, running ? "Couldn't stop it" : "Couldn't start it", () => startStop(s, !running)), null, { h: 26, disabled: Boolean(I.busy[s.id]) || !st }))
      .child(button(`inf-${s.id}-apply`, "Apply", (_e, hcx) => act(hcx, "Couldn't apply it", () => applyServer(s)), null, { h: 26, disabled: Boolean(I.busy[s.id]) }))
      .child(button(`inf-${s.id}-rm`, "Remove", (_e, hcx) => act(hcx, "Couldn't remove it", () => removeServer(s)), "danger", { h: 26, disabled: Boolean(I.busy[s.id]) })))
    .child(div().text_size(12.5).text_color(t.muted).child(label))
    .child(h_flex().gap(14).flex_wrap().text_size(12).text_color(t.dim)
      .child(div().child(hoursText(s.hours)))
      .child(div().child(`Model: ${s.model?.hf ?? s.model?.path ?? "—"}`))
      .child(div().child(`Context ${fmt(s.ctx)} · ${fmt(s.parallel ?? 1)} slot${(s.parallel ?? 1) === 1 ? "" : "s"}`))
      .when(Boolean(st?.speed), (el) => el
        .child(div().child(`Reads ${fmt(st.speed.promptTokensPerSecond)} tok/s · writes ${fmt(st.speed.tokensPerSecond)} tok/s`))
        .child(div().child(`${fmt(st.speed.tokensTotal)} tokens written since start`))));
}

/** The panel for machine m (a machines() entry). */
export function inferencePanel(m) {
  const t = theme(), machine = m.name ?? null, key = m.name ?? "";
  const list = serversOn(machine), mi = machineInference(machine), dr = I.doctor[key];
  const up = m.layout === "ready";
  const presets = PRESETS.filter((p) => !list.some((s) => s.id === p.spec.id));
  const doc = dr && !dr.loading && !dr.error ? dr : null;
  return panel("m-inference", "Local inference",
    h_flex().gap(8).items_center().flex_wrap()
      .child(button("inf-setup", "Set up helpers", (_e, hcx) => act(hcx, "Couldn't copy the helpers", () => setUpHelpers(machine)), null, { h: 28, disabled: !up }))
      .child(button("inf-doctor", "Check machine", (_e, hcx) => act(hcx, "Couldn't check it", () => doctor(machine)), null, { h: 28, disabled: !up }))
      .child(div().flex_1())
      .child(button("inf-share", I.busy.share ? "Sharing…" : "Share endpoints with agents", (_e, hcx) => act(hcx, "Couldn't share the endpoints", () => shareEndpoints()), "primary", { h: 28, disabled: Boolean(I.busy.share) })),
    dr?.loading ? muted("Checking…") : dr?.error ? muted(dr.error) : doc ? div().text_size(12).text_color(t.dim).child(
      `llama-server: ${doc.version ?? "not installed (brew install llama.cpp)"} · Tailscale ${doc.tailscaleIp ?? "not found"} · `
      + `GPU memory limit ${doc.gpuWiredLimitMb ? `${doc.gpuWiredLimitMb} MB` : "macOS default (about two-thirds of RAM)"} · `
      + `${doc.memoryBytes ? `${Math.round(doc.memoryBytes / 1024 ** 3)} GB RAM` : ""}`) : null,
    I.shared ? div().text_size(12).text_color(t.dim).child(`Shared ${I.shared.endpoints} endpoint${I.shared.endpoints === 1 ? "" : "s"} ${ago(I.shared.at)} with ${I.shared.done.map((x) => machineName(x || null)).join(", ") || "no machine"}`
      + (I.shared.failed.length ? `; failed on ${I.shared.failed.map((x) => machineName(x || null)).join(", ")}` : "") + ". Agents read ~/.process/machine.json.") : null,
    mi?.error ? muted(`Couldn't read this machine's servers: ${mi.error}`) : null,
    list.length ? list.map((s) => serverRow(s)) : muted(`No models on ${machineName(machine)} yet. Add one below; the first start downloads it.`),
    presets.length ? v_flex().gap(6).pt(4)
      .child(div().text_size(11).font_semibold().text_color(t.muted).child("ADD A MODEL"))
      .children(presets.map((p) => h_flex().gap(10).items_center()
        .child(button(`inf-add-${p.key}`, p.label, (_e, hcx) => act(hcx, "Couldn't add it", () => addServer(machine, p.spec)), null, { h: 26, icon: "plus", disabled: !up }))
        .child(div().text_size(12).text_color(t.dim).child(p.note)))) : null,
    div().text_size(11.5).text_color(t.dim).child("Other models: add a server to \"inference.servers\" in config.json (Director settings → Edit config), then Apply. Each machine keeps its own local hours, even when Director is closed."));
}
