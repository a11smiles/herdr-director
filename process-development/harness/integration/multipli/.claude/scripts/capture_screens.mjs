// Save <url> as a full-page PNG at 390, 768, 924, 1024 and 1280px with the repo's Playwright (Chromium), printing each
// absolute path. Usage: node capture_screens.mjs <url> <out> <slug> <state> <webDir> [<timeoutSeconds>]
// Playwright is resolved from <webDir> (the scratch copy's web/ folder), not from this script's folder (#2476).
// Before each screenshot the network is idle and every route loading fallback under #main (a visible role=status
// reading "Loading…" or "Loading <what>…", or an aria-busy element other than a button) is gone, so a PNG is never
// of a loading frame; both waits end at <timeoutSeconds> (default 120) per width, and a page still loading then fails the run naming the width.
import { createRequire } from 'node:module';
import path from 'node:path';

const WIDTHS = [390, 768, 924, 1024, 1280];
const HEIGHT = 900;

const [url, out, slug, state, webDir, seconds = '120'] = process.argv.slice(2);
if (!url || !out || !slug || !state || !webDir) {
  console.error('usage: node capture_screens.mjs <url> <out> <slug> <state> <webDir> [<timeoutSeconds>]');
  process.exit(64);
}

// Ready: no visible status under #main reading "Loading…", "Loading studies…", "Loading page…" and the like (the root
// boundary and the (shell) route fallbacks, some nested below #main), and nothing under #main marked aria-busy.
const loadingGone = () => {
  const main = document.querySelector('#main');
  if (main === null) return true;
  const visible = (element) => element.getClientRects().length > 0 && getComputedStyle(element).visibility !== 'hidden';
  const loading = [...main.querySelectorAll('[role="status"]')]
    .some((element) => /^Loading\b.*…$/.test(element.textContent.trim()) && visible(element));
  // A busy button is finished content (/design-system renders one for good), not a route fallback.
  return !loading && main.querySelector('[aria-busy="true"]:not(button)') === null;
};

async function capture(browser, width) {
  const deadline = Date.now() + Number(seconds) * 1000;
  const left = () => Math.max(1, deadline - Date.now());
  const context = await browser.newContext({ viewport: { width, height: HEIGHT }, deviceScaleFactor: 1 });
  try {
    const page = await context.newPage();
    try {
      await page.goto(url, { waitUntil: 'networkidle', timeout: left() });
      await page.waitForFunction(loadingGone, undefined, { timeout: left() });
    } catch (error) {
      if (error.name !== 'TimeoutError') throw error;
      throw new Error(`${width}px: the page was still loading (Loading… or network not idle) after ${seconds} s`);
    }
    const file = path.resolve(out, `${slug}--${state}--${width}.png`);
    await page.screenshot({ path: file, fullPage: true });
    console.log(file);
  } finally {
    await context.close();
  }
}

try {
  const { chromium } = createRequire(path.join(path.resolve(webDir), 'package.json'))('@playwright/test');
  const browser = await chromium.launch();
  try {
    for (const width of WIDTHS) {
      await capture(browser, width);
    }
  } finally {
    await browser.close();
  }
} catch (error) {
  console.error(error instanceof Error ? error.message.split('\n')[0] : String(error));
  process.exit(1);
}
