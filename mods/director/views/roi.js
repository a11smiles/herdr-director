// ROI: the economics of agent work, after "Economics of Agent Value" (unit cost per accepted outcome,
// first-pass acceptance, net contribution). Placeholder until the ROI view is built.
import { div } from "gpui-kit";
import { theme } from "herdr";

export const roiView = {
  render() {
    const t = theme();
    return div().size_full().p(24).text_color(t.muted).child("ROI is being built.");
  },
};
