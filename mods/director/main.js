// Director: one mod, many copies. Each copy's props().view picks what it draws, so every
// view shares the same data module (lib/store.js) and look (lib/ui.js).
import { View, div } from "gpui-kit";
import { props, theme } from "herdr";
import { startLoops } from "./lib/store.js";
import { rail, topbar, status } from "./views/chrome.js";
import { nav } from "./views/nav.js";
import { dashboard } from "./views/dashboard.js";
import { control, controlMachines, controlUsage } from "./views/control.js";
import { sessionHeader, sessionBar, agentTabs, plan, spec, worktree, servers, pr, agentRequest, termBar } from "./views/session.js";
import { board } from "./views/board.js";
import { questions } from "./views/questions.js";
import { pm } from "./views/pm.js";
import { history, alerts, machinesView } from "./views/more.js";
import { newSession, settingsView } from "./views/dialogs.js";
import { reposView } from "./views/repos.js";
import { automationsView } from "./views/automations.js";
import { roiView } from "./views/roi.js";
import { complianceView } from "./views/compliance.js";
import { roiSettings } from "./views/roi-settings.js";
import { menuView } from "./views/menu.js";

const VIEWS = {
  rail, topbar, status, nav, dashboard,
  control, "control-machines": controlMachines, "control-usage": controlUsage,
  "session-header": sessionHeader, "session-bar": sessionBar, "agent-tabs": agentTabs, "agent-request": agentRequest, "term-bar": termBar,
  plan, spec, worktree, servers, pr,
  board, questions, pm, history, alerts, automations: automationsView, machines: machinesView, roi: roiView, compliance: complianceView, "roi-settings": roiSettings,
  "new-session": newSession, settings: settingsView, repos: reposView, menu: menuView,
};

export default class Director extends View {
  init(_props, cx) {
    this.view = props()?.view ?? "dashboard";
    this.v = VIEWS[this.view];
    // A view's helper methods run with this copy as `this`, like init and render do.
    for (const [k, f] of Object.entries(this.v ?? {})) if (typeof f === "function" && k !== "init" && k !== "render") this[k] = f.bind(this);
    this.v?.init?.call(this, cx);
    // The status bar is in every Director layout, so it runs the refresh loops for everyone.
    if (this.view === "status") startLoops(cx);
  }

  render(cx) {
    if (!this.v) return div().p(12).text_color(theme().muted).child(`Director has no view called "${this.view}"`);
    return this.v.render.call(this, cx);
  }
}
