// Port in localStorage; token in secureStorage, as Adobe asks for secrets.
"use strict";

const DEFAULT_PORT = 47653;
const PORT_KEY = "uncheval.port";
const TOKEN_KEY = "uncheval.token";

function parsePort(text) {
  const trimmed = String(text).trim();
  if (!/^[0-9]{4,5}$/.test(trimmed)) return null;
  const port = Number(trimmed);
  return port >= 1024 && port <= 65535 ? port : null;
}

function parseToken(text) {
  const token = String(text).trim();
  return /^[\x21-\x7e]{16,}$/.test(token) ? token : null;
}

function createSettings(localStorage, secureStorage) {
  return {
    loadPort() {
      return parsePort(localStorage.getItem(PORT_KEY)) || DEFAULT_PORT;
    },
    async loadToken() {
      const bytes = await secureStorage.getItem(TOKEN_KEY);
      // UXP has no TextDecoder. The token is ASCII, so one byte is one character.
      return bytes ? String.fromCharCode(...bytes) : "";
    },
    async save(port, token) {
      localStorage.setItem(PORT_KEY, String(port));
      await secureStorage.setItem(TOKEN_KEY, token);
    },
  };
}

module.exports = { DEFAULT_PORT, createSettings, parsePort, parseToken };
