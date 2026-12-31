// The real plugin code with a stand-in for Premiere, for the Python end-to-end tests.
// Prints one line for each sequence that is created. PANEL_CUT_AT=n drops the connection at the nth change.
"use strict";

const { Connection } = require("../../plugin/src/connection.js");
const { createHandlers } = require("../../plugin/src/handlers.js");
const { createFakePremiere, fakeStorage } = require("./fake_premiere.js");

const cutAt = Number(process.env.PANEL_CUT_AT || 0);
const fake = createFakePremiere({
  onCreate: () => console.log("created"),
  onTransaction: (count) => { if (count === cutAt) connection.socket.close(); },
});
const connection = new Connection({
  WebSocket,
  client: { premiere_version: "模擬", uxp_version: "模擬", plugin_version: "test", os: process.platform },
  load: async () => ({ port: Number(process.env.PANEL_PORT), token: process.env.PANEL_TOKEN }),
  handle: createHandlers(fake.ppro, fakeStorage(), { pause: 1, tries: 3 }),
  onState: () => {},
  log: (line) => console.error(line),
});
connection.connect();
