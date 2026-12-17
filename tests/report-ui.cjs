// Optional Playwright smoke test for the generated report. No web server is required.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {chromium} = require("playwright");

async function main() {
  const base = path.resolve(process.argv[2] || "site");
  const out = path.resolve(process.argv[3] || ".work/ui");
  fs.mkdirSync(out, {recursive: true});
  const rows = JSON.parse(fs.readFileSync(path.join(base, "catalog.json"), "utf8"));
  assert(rows.length > 0, "empty archive");
  const browser = await chromium.launch({
    executablePath: process.env.RVPERF_BROWSER || undefined,
    headless: true,
    args: ["--disable-background-networking", "--no-first-run"]
  });
  try {
    for (const width of [1440, 1024, 390]) {
      const page = await browser.newPage({viewport: {width, height: width > 390 ? 1000 : 844}});
      const errors = [];
      page.on("pageerror", err => errors.push(String(err)));
      page.on("request", req => { if (!req.url().startsWith("file:")) errors.push(req.url()); });
      const open = async (url, label) => {
        await page.goto(pathToFileURL(url).href);
        assert(await page.locator("h1").isVisible());
        const dims = await page.evaluate(() => [document.documentElement.scrollWidth, window.innerWidth]);
        assert(dims[0] <= dims[1], label + " layout overflow " + dims);
        await page.screenshot({path: path.join(out, label + "-" + width + ".png")});
      };
      await open(path.join(base, "index.html"), "history");
      assert.equal(await page.locator(".entry").count(), rows.length);
      for (const row of rows) {
        const folder = path.join(base, "runs", row.id);
        const data = JSON.parse(fs.readFileSync(path.join(folder, "report.json"), "utf8"));
        await open(path.join(folder, "index.html"), row.id);
        assert.equal(await page.locator("article:visible").count(), 1);
        if (data.devices.length > 1) {
          assert.equal(await page.locator(".matrix > .scroll tbody tr").count(), data.devices.length);
          await page.locator(".matrix a").last().click();
          assert.equal(await page.locator("article:visible").getAttribute("id"), "device-" + (data.devices.length - 1));
        }
        for (const [i, board] of data.devices.entries()) {
          if (data.devices.length > 1) await page.locator("[data-device]").nth(i).click();
          const panel = page.locator("article:visible");
          assert.equal(await panel.getAttribute("id"), "device-" + i);
          assert((await panel.locator("h2").innerText()).includes(board.id));
          if (board.ats?.cases?.length) {
            const details = panel.locator(".ats-details");
            assert.equal(await panel.locator(".ats-suites tbody tr").count(), board.ats.suites.length);
            const select = details.locator("select");
            const visible = details.locator("tbody tr:visible");
            assert.equal(await visible.count(), board.ats.expected);
            for (const [state, count] of Object.entries(board.ats.counts)) {
              await select.selectOption(state);
              assert.equal(await visible.count(), count);
            }
            await select.selectOption("");
            await details.locator("input").fill(board.ats.cases[0].name);
            assert((await visible.count()) > 0);
            await details.locator("input").fill("no_such_ats_case");
            assert.equal(await visible.count(), 0);
            await details.locator("input").fill("");
          }
          if (board.tests.length) {
            if (await panel.locator(".measurement").count()) {
              const metric = panel.locator(".measurement details").first();
              await metric.locator("summary").click();
              assert(await metric.locator(".samples").isVisible());
              await metric.locator("summary").click();
            }
            const cases = panel.locator(".filterable").first();
            await cases.locator("select").selectOption(board.tests[0].status);
            assert.equal(await cases.locator("tbody tr:visible").count(), board.counts[board.tests[0].status]);
            await cases.locator("select").selectOption("");
            await cases.locator("input").fill("no_such_test_999");
            assert.equal(await cases.locator("tbody tr:visible").count(), 0);
            await cases.locator("input").fill("");
          }
          if (board.isa.instructions?.length) {
            const list = panel.locator(".expand");
            await list.locator(":scope > summary").click();
            await list.locator("input").fill(board.isa.instructions[0].name);
            assert(await list.locator("tr[data-status]:visible").count() > 0);
            await list.locator("input").fill("");
            if (board.isa.instruction_counts["N/A"]) {
              await list.locator("select").selectOption("N/A");
              assert.equal(await list.locator("tr[data-status]:visible").count(),
                           board.isa.instruction_counts["N/A"]);
            }
          }
        }
        if (data.devices.length > 1) {
          await page.goBack();
          assert.equal(await page.locator("article:visible").getAttribute("id"), "device-" + (data.devices.length - 2));
        }
      }
      assert.deepEqual(errors, []);
      console.log(width + "px OK, " + rows.length + " reports");
      await page.close();
    }
  } finally {
    await browser.close();
  }
}
main().catch(err => { console.error(err); process.exitCode = 1; });
