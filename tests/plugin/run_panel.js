// The real plugin code with a stand-in for Premiere, for the Python end-to-end tests.
// Prints one line for each sequence that is created. PANEL_CUT_AT=n drops the connection at the nth change.
// PANEL_SWITCH_AT=n makes another project the active one at the nth change.
// PANEL_VERSION replaces the version of the panel.
// PANEL_SCENE: two-sources (2 and 1 audio tracks), silent-source (1 and 0, and nothing is known about audio),
// existing (a sequence is open already), refused (every build stops before anything is made), damaged (adding the
// marker shortens the first cut), dies (the panel is gone at the first question about the status after a build), slow
// (a build takes long enough to be cut off), slow-silent (slow, without audio, and nothing is known about that),
// forgets (slow, and the panel knows nothing about earlier builds), marked (the source has In/Out points in the
// middle, like the one of the real check that failed), or
// creation-unknown (creating fails after the fact, and the list of sequences cannot be read any more).
"use strict";

const { Connection } = require("../../plugin/src/connection.js");
const { createHandlers } = require("../../plugin/src/handlers.js");
const manifest = require("../../plugin/manifest.json");
const { FRAME, createFakePremiere, fakeStorage } = require("./fake_premiere.js");

const cutAt = Number(process.env.PANEL_CUT_AT || 0);
const switchAt = Number(process.env.PANEL_SWITCH_AT || 0);
let blind = false;
const scenes = {
  "two-sources": { sources: [
    { name: "a.mov", frames: 5000, id: "source-1", audioTracks: 2 },
    { name: "b.mov", frames: 3000, id: "source-2", audioTracks: 1 },
  ] },
  "silent-source": { sources: [
    { name: "a.mov", frames: 5000, id: "source-1", audioTracks: 1 },
    { name: "b.mov", frames: 3000, id: "source-2", audioTracks: 0 },
  ] },
  slow: { slow: 3 },
  "slow-silent": { slow: 3, sources: [{ name: "a.mov", frames: 5000, id: "source-1", audioTracks: 0 }] },
  forgets: { slow: 3 },
  marked: { sources: [{ name: "a.mov", frames: 3598, id: "source-1", markIn: 1198, markOut: 1459 }] },
  refused: { onList: () => { throw new Error("list failed"); } },
  "creation-unknown": {
    afterCreate: () => { blind = true; throw new Error("creation failed"); },
    onList: (list) => { if (blind) throw new Error("list failed"); return list; },
  },
};
const fake = createFakePremiere({
  ...scenes[process.env.PANEL_SCENE],
  onCreate: () => console.log("created"),
  onTransaction: (count, label) => {
    if (process.env.PANEL_SCENE === "damaged" && label === "UnCheval: マーカー") {
      fake.sequences[0].clips[0].end -= FRAME;
    }
    if (count === cutAt) connection.socket.close();
    if (count === switchAt) fake.active = new fake.Project("別のプロジェクト", []);
  },
});
if (process.env.PANEL_SCENE === "existing") fake.sequences.push(new fake.Sequence("既存確認用"));
const handle = createHandlers(fake.ppro, fakeStorage(), { pause: 1, tries: 3, quiet: 1 });
const connection = new Connection({
  WebSocket,
  client: {
    premiere_version: "模擬", uxp_version: "模擬", os: process.platform,
    plugin_version: process.env.PANEL_VERSION || manifest.version,
  },
  load: async () => ({ port: Number(process.env.PANEL_PORT), token: process.env.PANEL_TOKEN }),
  handle: (method, ...more) => {
    if (process.env.PANEL_SCENE === "dies" && method === "status" && fake.sequences.length) process.exit(1);
    if (process.env.PANEL_SCENE === "forgets" && method === "find_build") return Promise.resolve({ record: null });
    return handle(method, ...more);
  },
  onState: () => {},
  log: (line) => console.error(line),
});
connection.connect();
