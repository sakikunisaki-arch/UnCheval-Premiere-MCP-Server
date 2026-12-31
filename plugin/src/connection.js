// The panel's side of the bridge. UXP cannot listen, so the panel always opens the connection.
"use strict";

const PROTOCOL = 1;
const HOST = "127.0.0.1"; // Fixed: the token must never leave this computer.
const RETRY_SECONDS = [1, 2, 5, 10];
const OPEN_TIMEOUT_MS = 10000;

/** Everything an error or close event carries. UXP does not document which fields it fills in. */
function describeEvent(event) {
  const parts = [];
  for (const key of ["type", "message", "code", "reason", "wasClean"]) {
    try {
      const value = event && event[key];
      if (value !== undefined && value !== "") parts.push(`${key}=${value}`);
    } catch (_error) { /* A field that cannot be read is simply not shown. */ }
  }
  const inner = event && event.error;
  if (inner) parts.push(`error=${inner.name || ""} ${inner.message || inner}`.trim());
  return parts.length ? parts.join(", ") : String(event);
}

class Connection {
  /**
   * @param options.WebSocket  constructor
   * @param options.load       async () => ({port, token})
   * @param options.client     versions sent to the server
   * @param options.handle     async (method, params, progress) => result; may throw {code, message, details}
   * @param options.onState    (state, hint) => void; state is "off", "wait" or "on"
   * @param options.log        (text) => void
   */
  constructor(options) {
    this.options = options;
    this.socket = null;
    this.attempt = 0;
    this.retryTimer = null;
    this.openTimer = null;
  }

  /** Drop what there is and connect now. Also the way out of a refusal. */
  async connect() {
    clearTimeout(this.retryTimer);
    clearTimeout(this.openTimer);
    const old = this.socket;
    this.socket = null; // Events of the old socket are ignored from here on.
    if (old) {
      try { old.close(); } catch (_error) { /* It may be closed already. */ }
    }
    const { log, onState } = this.options;
    const turn = (this.turn = (this.turn || 0) + 1);
    let settings;
    try {
      settings = await this.options.load();
    } catch (error) {
      onState("off", "保存したトークンを読めません。入れ直してください。");
      log(`設定を読めません: ${error}`);
      return;
    }
    if (turn !== this.turn) return; // Another connect() started meanwhile.
    if (!settings.token) {
      onState("off", "ポートとトークンを入れて「保存して接続」を押してください。");
      return;
    }
    const url = `ws://${HOST}:${settings.port}`;
    onState("wait", `${url} に接続しています…`);
    log(`接続開始: ${url}`);

    let socket;
    try {
      socket = new this.options.WebSocket(url);
    } catch (error) {
      log(`WebSocket を作れません: ${error && error.name}: ${error && error.message}`);
      this.retry("接続を始められませんでした。下の記録を確認してください。");
      return;
    }
    this.socket = socket;
    const link = { opened: false, welcomed: false, denied: null };
    const started = Date.now();
    const current = () => this.socket === socket;

    this.openTimer = setTimeout(() => {
      if (!current() || link.opened) return;
      log(`${OPEN_TIMEOUT_MS / 1000} 秒待っても応答がありません (readyState=${socket.readyState})`);
      this.socket = null;
      try { socket.close(); } catch (_error) { /* Never opened. */ }
      this.retry("サーバーから応答がありません。");
    }, OPEN_TIMEOUT_MS);

    socket.onopen = () => {
      if (!current()) return;
      link.opened = true;
      clearTimeout(this.openTimer);
      log("ws:// の接続に成功。トークンを確認中…");
      this.send(socket, { type: "hello", protocol: PROTOCOL, token: settings.token, client: this.options.client });
    };
    socket.onerror = (event) => {
      if (current()) log(`エラー: ${describeEvent(event)} (readyState=${socket.readyState})`);
    };
    socket.onclose = (event) => {
      if (!current()) return;
      clearTimeout(this.openTimer);
      this.socket = null;
      log(`切断: ${describeEvent(event)} (${Date.now() - started} ms)`);
      if (link.denied) {
        // Trying again with the same token cannot help. "busy" can clear up by itself.
        if (link.denied.code === "busy") this.retry(link.denied.message);
        else onState("off", link.denied.message);
      } else if (link.welcomed) {
        this.attempt = 0;
        this.retry("サーバーとの接続が切れました。");
      } else if (link.opened) {
        this.retry("つながりましたが、認証の途中で切れました。");
      } else {
        this.retry("サーバーにつながりません。サーバーが動いているか、ポートが同じか確認してください。");
      }
    };
    socket.onmessage = (event) => {
      if (!current()) return;
      let message;
      try {
        message = JSON.parse(event.data);
      } catch (_error) {
        log("サーバーから JSON ではないデータが届きました。");
        return;
      }
      if (message.type === "welcome") {
        link.welcomed = true;
        this.attempt = 0;
        onState("on", `サーバー ${message.server_version} に接続中 (${url})`);
        log("接続しました。");
      } else if (message.type === "denied") {
        link.denied = message;
        log(`サーバーが接続を断りました: ${message.code} ${message.message}`);
      } else if (message.type === "ping") {
        this.send(socket, { type: "pong" });
      } else if (message.type === "request" && link.welcomed) {
        this.answer(socket, message);
      }
    };
  }

  retry(hint) {
    const seconds = RETRY_SECONDS[Math.min(this.attempt, RETRY_SECONDS.length - 1)];
    this.attempt += 1;
    this.options.onState("off", `${hint} ${seconds} 秒後にもう一度試します。`);
    clearTimeout(this.retryTimer);
    this.retryTimer = setTimeout(() => this.connect(), seconds * 1000);
  }

  send(socket, message) {
    try {
      socket.send(JSON.stringify(message));
      return true;
    } catch (error) {
      this.options.log(`送信できません: ${error}`);
      return false;
    }
  }

  /** The work goes on even if the socket closes; its result stays available under its request_id. */
  async answer(socket, request) {
    const progress = (step) => this.send(socket, { type: "progress", id: request.id, step });
    let reply;
    try {
      reply = { ok: true, result: await this.options.handle(request.method, request.params || {}, progress) };
    } catch (error) {
      const code = (error && error.code) || "unexpected";
      const message = String((error && error.message) || error);
      this.options.log(`${request.method} 失敗: ${code}: ${message}`);
      reply = { ok: false, error: { code: String(code), message, details: (error && error.details) || {} } };
    }
    this.send(socket, { type: "response", id: request.id, ...reply });
  }

  stop() {
    clearTimeout(this.retryTimer);
    clearTimeout(this.openTimer);
    this.turn = (this.turn || 0) + 1;
    const socket = this.socket;
    this.socket = null;
    if (socket) socket.close();
  }
}

module.exports = { Connection, describeEvent };
