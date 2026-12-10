"""Run in an offline Linux test container with Herdr, Xvfb and a staged signed Director bundle."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from PIL import Image, ImageColor


class DirectorDesktopTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)
        profile = self.home / ".config/herdr-app"
        bundle = Path(os.environ["PROCESS_VETTING_NATIVE_BUNDLE"])
        self.digest = os.environ["PROCESS_VETTING_NATIVE_RELEASE"]
        for part in ("director", "layouts", "mods", "themes"):
            shutil.copytree(bundle / part, profile / part)
        self.files = [self.home / f for f in (".claude/CLAUDE.md", ".codex/AGENTS.md",
                                               ".copilot/copilot-instructions.md")]
        for file in self.files:
            file.parent.mkdir()
            file.write_text("Personal fixture instructions\n")
        # Allocate our own display. Never connect to the operator's display or core.
        self.env = dict(HOME=str(self.home), PATH=os.environ["PATH"], HERDR_APP_HOME=str(profile),
                        HC_SOCKET=str(self.home/"core.sock"), XDG_RUNTIME_DIR=str(self.home/"runtime"))
        Path(self.env["XDG_RUNTIME_DIR"]).mkdir(mode=0o700)
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd) as number:
            try:
                self.child(["Xvfb", "-displayfd", str(write_fd), "-screen", "0", "1600x1100x24",
                            "-nolisten", "tcp"], pass_fds=(write_fd,))
            finally:
                os.close(write_fd)
            display = number.readline().strip()
        self.assertTrue(display.isdecimal())
        self.env["DISPLAY"] = ":" + display
        self.run_tool("hc", "server", "start")
        self.addCleanup(self.run_tool, "hc", "server", "stop")
        self.child(["herdr-app"])
        self.wait_for(lambda: self.run_tool("herdr-app", "status", check=False).returncode == 0)
        self.run_tool("herdr-app", "do", "layout.switch", "--name", "director")
        self.window = self.run_tool("xdotool", "search", "--sync", "--onlyvisible", "--class", "herdr-app").stdout.splitlines()[0]
        self.wait_for(lambda: "frame-welcome" in self.status()["overlays"])
        self.click(945, 136)
        self.wait_for(lambda: not self.status()["overlays"])

    def child(self, command, **kwargs):
        proc = subprocess.Popen(command, env=self.env, cwd=self.home, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)
        def stop():
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
        self.addCleanup(stop)

    def run_tool(self, *command, check=True):
        return subprocess.run(command, env=self.env, cwd=self.home, text=True, capture_output=True,
                              timeout=20, check=check)

    def wait_for(self, condition):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(.1)
        if os.environ.get("PROCESS_VETTING_NATIVE_EVIDENCE"):
            folder = Path(os.environ["PROCESS_VETTING_NATIVE_EVIDENCE"])
            self.run_tool("herdr-app", "shot", str(folder/"timeout.png"), check=False)
            (folder/"status.json").write_text(self.run_tool("herdr-app", "status", check=False).stdout)
        self.fail("native Director control did not reach the expected state")

    def status(self):
        state = json.loads(self.run_tool("herdr-app", "status").stdout)
        self.assertEqual(state["errors"], [])
        return state

    def click(self, x, y):
        self.run_tool("xdotool", "mousemove", "--window", self.window, str(x), str(y), "click", "1")

    def click_instruction_button(self, label):
        # The scroll offset and time to discover installed harnesses vary by machine.
        # Observe a stable, rendered control before sending a single real pointer event.
        snapshot = self.home / "control.png"
        crop = self.home / "buttons.png"
        previous = None
        def locate():
            nonlocal previous
            self.run_tool("herdr-app", "shot", str(snapshot))
            with Image.open(snapshot) as frame:
                if label == "Install":
                    pixels = frame.convert("RGB")
                    ys = [y for y in range(300, 720) if pixels.getpixel((978, y))[2] > 205
                          and pixels.getpixel((978, y))[0] > 105]
                    if len(ys) < 20:
                        return False
                    self.button_y = ys[len(ys)//2]
                x = 1001 if label == "Install" else 915
                box = (x-25, self.button_y-11, x+26, self.button_y+12)
                portion = frame.crop(box).convert("L").resize((306, 138))
                portion.point(lambda v: 255 if (v > 95) == (label == "Install") else 0).save(crop)
            word = self.run_tool("tesseract", str(crop), "stdout", "--psm", "7").stdout.strip()
            point = (x, self.button_y) if word == label else None
            stable = point is not None and point == previous
            previous = point
            return stable
        self.wait_for(locate)
        self.click(*previous)

    def test_real_update_control_and_every_rail_view(self):
        self.click(28, 762)
        self.wait_for(lambda: "director" in self.status()["overlays"])
        self.run_tool("xdotool", "mousemove", "--window", self.window, "741", "690",
                      "click", "--repeat", "6", "--delay", "80", "5")
        self.click_instruction_button("Install")
        self.wait_for(lambda: all("director:sessions" in f.read_text() for f in self.files))
        originals = [f.read_text() for f in self.files]
        for f, text in zip(self.files, originals):
            self.assertTrue(text.startswith("Personal fixture instructions\n"))
            f.write_text(text.replace("<!-- director:sessions -->", "<!-- director:sessions -->\nStale guidance"))
        self.click_instruction_button("Update")
        self.wait_for(lambda: all(f.read_text() == text for f, text in zip(self.files, originals)))
        release = json.loads(self.run_tool(str(self.home/".process/bin/process"), "verify").stdout)
        self.assertEqual(release["release"], self.digest)
        self.click(1042, 45)
        self.wait_for(lambda: not self.status()["overlays"])
        views = "dashboard control sessions history pm board roi compliance questions alerts automations machines".split()
        profile = Path(self.env["HERDR_APP_HOME"])
        frames = {}
        for index, view in enumerate(views):
            with self.subTest(view=view):
                self.click(28, 78 + index * 50)
                self.wait_for(lambda: json.loads((profile/"shared.json").read_text()).get("director.view") == view)
                self.assertEqual(self.status()["layout"], "director")
                image = self.home / (view + ".png")
                self.run_tool("herdr-app", "shot", str(image))
                frames[view] = hashlib.sha256(image.read_bytes()).hexdigest()
        self.assertEqual(len(set(frames.values())), len(views))
        layout = json.loads((profile/"layouts/director.json").read_text())
        self.assertEqual(layout["theme"],"director")
        palette = json.loads((profile/"themes/director.json").read_text())["colors"]
        with Image.open(self.home/"dashboard.png") as dashboard:
            # These are large painted surfaces in the layout. A fallback theme can still open
            # every view and produce different screenshots for all of them.
            colors = dashboard.convert("RGB").getcolors(dashboard.width*dashboard.height)
            painted = {color:amount for amount,color in colors}
            for name in ("canvas","chrome","surface"):
                with self.subTest(theme_color=name):
                    self.assertGreater(painted.get(ImageColor.getrgb(palette[name]),0),1000)
        if os.environ.get("PROCESS_VETTING_NATIVE_EVIDENCE"):
            out = Path(os.environ["PROCESS_VETTING_NATIVE_EVIDENCE"])
            fields = {name:painted[ImageColor.getrgb(palette[name])] for name in ("canvas","chrome","surface")}
            (out/"director-desktop.json").write_text(json.dumps(dict(release=self.digest,theme=layout["theme"],
                themePixels=fields,views=frames,controls=["Install","Update"]),indent=2))
            shutil.copyfile(self.home/"dashboard.png",out/"director-dashboard.png")
