"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { Connection } = require("../../plugin/src/connection.js");
const { createSettings, parsePort, parseToken } = require("../../plugin/src/settings.js");
const { fakeStorage } = require("./fake_premiere.js");

const TOKEN = "test-token-0123456789";

function setUp(t, overrides = {}) {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const sockets = [];
  class FakeSocket {
    constructor(url) { Object.assign(this, { url, sent: [], readyState: 0 }); sockets.push(this); }
    send(text) { this.sent.push(JSON.parse(text)); }
    close() { this.closed = true; }
  }
  const states = [];
  const lines = [];
  const connection = new Connection({
    WebSocket: FakeSocket, client: { premiere_version: "test" }, load: async () => ({ port: 47653, token: TOKEN }),
    handle: async () => ({}), onState: (state, hint) => states.push([state, hint]), log: (line) => lines.push(line), ...overrides,
  });
  t.after(() => connection.stop());
  return { connection, sockets, states, lines };
}
const receive = (socket, message) => socket.onmessage({ data: JSON.stringify(message) });

test("the token goes only to 127.0.0.1, in a message and never in the address or the record", async (t) => {
  const { connection, sockets, lines } = setUp(t);
  await connection.connect();
  sockets[0].onopen();
  assert.equal(sockets[0].url, "ws://127.0.0.1:47653");
  assert.equal(sockets[0].sent[0].token, TOKEN);
  assert.ok(!lines.join("\n").includes(TOKEN));
});

test("a refused ws:// shows the error as it came, and is tried again", async (t) => {
  const { connection, sockets, states, lines } = setUp(t);
  await connection.connect();
  sockets[0].onerror({ type: "error", message: "Permission denied to the url ws://127.0.0.1:47653" });
  sockets[0].onclose({ type: "close", code: 1006, reason: "", wasClean: false });
  assert.match(lines.join("\n"), /Permission denied to the url/);
  assert.match(lines.join("\n"), /code=1006, wasClean=false/);
  assert.equal(states.at(-1)[0], "off");
  t.mock.timers.tick(1000);
  await new Promise(setImmediate);
  assert.equal(sockets.length, 2);
});

test("an exception from the WebSocket constructor is shown", async (t) => {
  const { connection, states, lines } = setUp(t, { WebSocket: class { constructor() { throw new TypeError("not allowed here"); } } });
  await connection.connect();
  assert.match(lines.join("\n"), /TypeError: not allowed here/);
  assert.equal(states.at(-1)[0], "off");
});

test("a connection that never opens is given up after 10 seconds", async (t) => {
  const { connection, sockets, lines } = setUp(t);
  await connection.connect();
  t.mock.timers.tick(10000);
  assert.ok(sockets[0].closed);
  assert.match(lines.join("\n"), /10 秒待っても/);
});

test("a wrong token is not tried again by itself; the reconnect button does", async (t) => {
  const { connection, sockets, states } = setUp(t);
  await connection.connect();
  sockets[0].onopen();
  receive(sockets[0], { type: "denied", code: "bad_token", message: "トークンが違います。" });
  sockets[0].onclose({ code: 4401 });
  assert.deepEqual(states.at(-1), ["off", "トークンが違います。"]);
  t.mock.timers.tick(60000);
  await new Promise(setImmediate);
  assert.equal(sockets.length, 1);
  await connection.connect();
  assert.equal(sockets.length, 2);
});

test("requests are not answered before the server has welcomed the panel", async (t) => {
  const { connection, sockets } = setUp(t);
  await connection.connect();
  sockets[0].onopen();
  receive(sockets[0], { type: "request", id: "1", method: "status" });
  await new Promise(setImmediate);
  assert.equal(sockets[0].sent.length, 1);
  receive(sockets[0], { type: "welcome", server_version: "0" });
  receive(sockets[0], { type: "request", id: "2", method: "status" });
  await new Promise(setImmediate);
  assert.deepEqual(sockets[0].sent[1], { type: "response", id: "2", ok: true, result: {} });
});

test("port and token are checked and stored", async () => {
  assert.equal(parsePort(" 47653 "), 47653);
  for (const bad of ["", "80", "65536", "4765a", "47653.5"]) assert.equal(parsePort(bad), null, bad);
  assert.equal(parseToken(` ${TOKEN}\n`), TOKEN);
  for (const bad of ["", "short", "日本語のトークンは使えません使えません", "has space 0123456789"]) assert.equal(parseToken(bad), null, bad);
  const secret = new Map();
  const settings = createSettings(fakeStorage(), {
    getItem: async (key) => (secret.has(key) ? new TextEncoder().encode(secret.get(key)) : null),
    setItem: async (key, value) => { secret.set(key, value); },
  });
  assert.equal(settings.loadPort(), 47653);
  assert.equal(await settings.loadToken(), "");
  await settings.save(50000, TOKEN);
  assert.equal(settings.loadPort(), 50000);
  assert.equal(await settings.loadToken(), TOKEN);
});
