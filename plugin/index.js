// The panel: settings, connection state and a record of what happened.
"use strict";

const uxp = require("uxp");
const os = require("os");
const ppro = require("premierepro");
const { Connection } = require("./src/connection.js");
const { createHandlers } = require("./src/handlers.js");
const { createSettings, parsePort, parseToken } = require("./src/settings.js");

const LOG_LINES = 200;
const element = (id) => document.getElementById(id);
const settings = createSettings(window.localStorage, uxp.storage.secureStorage);
const lines = [];

function log(text) {
  lines.push(`${new Date().toLocaleTimeString()}  ${text}`);
  if (lines.length > LOG_LINES) lines.shift();
  element("log").value = lines.join("\n");
  console.log(`[UnCheval MCP] ${text}`);
}

function showState(state, hint) {
  const view = element("state");
  view.className = `state ${state}`;
  view.textContent = { off: "未接続", wait: "接続中…", on: "接続済み" }[state];
  element("hint").textContent = hint;
}

const client = {
  plugin_version: uxp.versions.plugin,
  premiere_version: uxp.host.version,
  uxp_version: uxp.versions.uxp,
  os: `${os.platform()} ${os.release()} ${os.arch()}`,
};

const connection = new Connection({
  WebSocket,
  client,
  log,
  onState: showState,
  load: async () => ({ port: settings.loadPort(), token: await settings.loadToken() }),
  handle: createHandlers(ppro, window.localStorage),
});

element("save").addEventListener("click", async () => {
  const port = parsePort(element("port").value);
  const typed = element("token").value;
  if (!port) return showState("off", "ポートは 1024〜65535 の数字で入れてください。");
  try {
    // An empty box means "keep the stored token": the token itself is never shown again.
    const token = typed.trim() ? parseToken(typed) : await settings.loadToken();
    if (!token) return showState("off", "トークンは、サーバー側に表示された文字列をそのまま貼り付けてください。");
    await settings.save(port, token);
  } catch (error) {
    log(`設定を保存できません: ${error}`);
    return showState("off", "設定を保存できませんでした。");
  }
  element("token").value = "";
  element("token").placeholder = "保存済み（変えるときだけ入力）";
  connection.attempt = 0;
  return connection.connect();
});

element("reconnect").addEventListener("click", () => {
  connection.attempt = 0;
  connection.connect();
});

(async () => {
  log(`Premiere ${client.premiere_version} / UXP ${client.uxp_version} / ${client.os}`);
  element("port").value = String(settings.loadPort());
  try {
    if (await settings.loadToken()) element("token").placeholder = "保存済み（変えるときだけ入力）";
  } catch (error) {
    log(`保存したトークンを読めません: ${error}`);
  }
  connection.connect();
})();
