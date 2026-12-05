import { createRequire } from 'module';
const require = createRequire(import.meta.url);
// Playwright is a dev-only dependency: point PLAYWRIGHT_DIR at an install if
// it is not resolvable from node_modules.
const PW = process.env.PLAYWRIGHT_DIR || 'playwright';
const { chromium } = require(PW);
const browser = await chromium.launch({ channel: 'msedge' });
const page = await browser.newPage({ viewport: { width: 1500, height: 940 } });
await page.goto('http://127.0.0.1:8791/', { waitUntil: 'networkidle' });
await page.waitForFunction(() => document.querySelectorAll('#tracks .trk').length > 0, { timeout: 20000 });
await page.waitForTimeout(600);
// 选中一段，让界面看起来像在用
await page.evaluate(() => {
  const a = document.querySelectorAll('button[data-op]');
});
const box = await page.evaluate(() => {
  const s = document.getElementById('rollScroll');
  const r = s.getBoundingClientRect();
  return { x: r.left + 100, y: r.top + r.height * 0.45, w: 320, h: 160 };
});
await page.mouse.move(box.x, box.y);
await page.mouse.down();
await page.mouse.move(box.x + box.w, box.y + box.h, { steps: 8 });
await page.mouse.up();
await page.waitForTimeout(300);
await page.screenshot({ path: 'docs/screenshot.png' });
console.log('shot ok');
await browser.close();
