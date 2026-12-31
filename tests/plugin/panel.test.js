// index.js with stand-ins for UXP's modules and for the elements of index.html.
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const Module = require("node:module");
const path = require("node:path");
const test = require("node:test");
const { createFakePremiere, fakeStorage } = require("./fake_premiere.js");

const PLUGIN = path.join(__dirname, "../../plugin");
const TOKEN = "test-token-0123456789";
const settled = () => new Promise((resolve) => { setTimeout(resolve, 20); });

test("the panel starts, says what is missing, and connects after saving", async (t) => {
  const html = fs.readFileSync(path.join(PLUGIN, "index.html"), "utf8");
  const elements = {};
  for (const [, id] of html.matchAll(/id="([^"]+)"/g)) {
    elements[id] = { value: "", textContent: "", className: "", placeholder: "", on: {}, addEventListener(name, run) { this.on[name] = run; } };
  }
  const secrets = new Map();
  const modules = {
    uxp: {
      host: { version: "26.5.4" }, versions: { uxp: "uxp-test", plugin: "0.1.0" },
      storage: { secureStorage: {
        getItem: async (key) => (secrets.has(key) ? new TextEncoder().encode(secrets.get(key)) : null),
        setItem: async (key, value) => { secrets.set(key, value); },
      } },
    },
    os: { platform: () => "darwin", release: () => "1", arch: () => "arm64" },
    premierepro: createFakePremiere().ppro,
  };
  const load = Module._load;
  Module._load = function patched(name, ...rest) { return modules[name] || load.call(this, name, ...rest); };
  const sockets = [];
  const before = { document: globalThis.document, window: globalThis.window, WebSocket: globalThis.WebSocket, log: console.log };
  t.after(() => {
    Module._load = load;
    console.log = before.log;
    Object.assign(globalThis, { document: before.document, window: before.window, WebSocket: before.WebSocket });
  });
  console.log = () => {};
  globalThis.document = { getElementById: (id) => elements[id] };
  globalThis.window = { localStorage: fakeStorage() };
  globalThis.WebSocket = class {
    constructor(url) { this.url = url; this.sent = []; sockets.push(this); }
    send(text) { this.sent.push(JSON.parse(text)); }
    close() {}
  };

  require(path.join(PLUGIN, "index.js"));
  await settled();
  assert.equal(elements.state.textContent, "未接続");
  assert.equal(elements.port.value, "47653");
  assert.match(elements.log.value, /Premiere 26\.5\.4/);
  assert.equal(sockets.length, 0);

  elements.port.value = "80";
  await elements.save.on.click();
  assert.match(elements.hint.textContent, /1024/);
  elements.port.value = "50001";
  await elements.save.on.click();
  assert.match(elements.hint.textContent, /トークン/);
  elements.token.value = TOKEN;
  await elements.save.on.click();
  assert.equal(elements.token.value, "");
  assert.equal(sockets[0].url, "ws://127.0.0.1:50001");
  assert.equal(elements.state.textContent, "接続中…");
  sockets[0].onopen();
  assert.equal(sockets[0].sent[0].client.premiere_version, "26.5.4");
  sockets[0].onmessage({ data: JSON.stringify({ type: "welcome", server_version: "0.1.0" }) });
  assert.equal(elements.state.textContent, "接続済み");

  elements.reconnect.on.click();
  await settled();
  assert.equal(sockets.length, 2);
  sockets[1].onopen();
  sockets[1].onmessage({ data: JSON.stringify({ type: "welcome", server_version: "0.1.0" }) });
  assert.ok(!elements.log.value.includes(TOKEN));
});

test("the manifest names files that exist and asks for nothing beyond the network", () => {
  const manifest = JSON.parse(fs.readFileSync(path.join(PLUGIN, "manifest.json"), "utf8"));
  assert.ok(fs.existsSync(path.join(PLUGIN, manifest.main)));
  assert.deepEqual(manifest.host, { app: "premierepro", minVersion: "26.5.0" });
  assert.deepEqual(manifest.requiredPermissions, { network: { domains: "all" } });
});
