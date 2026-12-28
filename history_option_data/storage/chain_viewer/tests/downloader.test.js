import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { JSDOM } from "jsdom";

const moduleUrl = source => `data:text/javascript;base64,${Buffer.from(source).toString("base64")}`;
const mocks = {
  "/static/shared.js": `
    export const $ = id => document.getElementById(id);
    export const api = (...args) => globalThis.downloaderTest.api(...args);
    export const post = (...args) => globalThis.downloaderTest.post(...args);
    export const fillSymbols = () => {};
  `,
  "/static/chain.js": "export const loadSymbols = async () => {};",
  "/static/expiry-plan.js": "export const updateExpiryPlan = () => {};",
  "/static/download-tables.js": `
    export const createDownloadTables = () => ({ jobs() {}, availability() {}, brokerCalls() {} });
  `,
};

for (const outcome of ["complete", "error"]) {
  test(`availability ${outcome} does not replace a paused queue message`, async () => {
    const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
    const dom = new JSDOM(html, { url: "http://localhost" });
    globalThis.document = dom.window.document;
    let resolveAvailability, rejectAvailability;
    const availability = new Promise((resolve, reject) => {
      resolveAvailability = resolve;
      rejectAvailability = reject;
    });
    globalThis.downloaderTest = {
      api: path => path === "availability" ? availability : Promise.resolve([]),
      post: async () => ({ id: 1, state: "paused" }),
    };
    try {
      const select = document.getElementById("download-symbol");
      select.add(new dom.window.Option("NIFTY", "NIFTY"));
      let source = readFileSync(new URL("../downloader.js", import.meta.url), "utf8");
      for (const [path, mock] of Object.entries(mocks)) source = source.replace(`"${path}"`, `"${moduleUrl(mock)}"`);
      source = source.replace('"/static/job-view.js"', `"${new URL("../job-view.js", import.meta.url).href}"`);
      await import(`${moduleUrl(source)}#${outcome}`);

      const checking = document.getElementById("check-availability").onclick();
      await document.getElementById("download-form").onsubmit({ preventDefault() {} });
      if (outcome === "complete") resolveAvailability({ state: "complete", days: [] });
      else rejectAvailability(new Error("Availability failed"));
      await checking;

      assert.match(document.getElementById("download-message").textContent, /paused.*resume/i);
      assert.match(document.getElementById("availability-message").textContent,
        outcome === "complete" ? /Greek counts/ : /Availability failed/);
    } finally {
      delete globalThis.downloaderTest;
      delete globalThis.document;
      dom.window.close();
    }
  });
}
