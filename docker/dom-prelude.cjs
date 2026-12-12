// Preloaded (node -r) by the browser-code variant of the JavaScript sandbox. One JSDOM instance, exposed as globals.
// A constant file baked into the image: nothing here depends on student input.
const { JSDOM } = require("jsdom");

const dom = new JSDOM("<!DOCTYPE html><html><head></head><body></body></html>", { url: "http://localhost/" });
const win = dom.window;
const names = ["window", "document", "navigator", "localStorage", "sessionStorage", "HTMLElement", "Node", "Event",
  "CustomEvent"];
for (const name of names) {
  const value = name === "window" ? win : win[name];
  Object.defineProperty(globalThis, name, { value, configurable: true, writable: true, enumerable: false });
}
