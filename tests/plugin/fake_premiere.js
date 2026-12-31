// A stand-in for require("premierepro"). It copies the behaviour the panel has to cope with, as far as Adobe's
// documentation and reports from users describe it. It is NOT Premiere: passing here proves nothing about a real host.
//
//  * An overwrite puts down the source's In..Out section and wipes out what lies under it.
//  * Setting an In point trims: the clip's start moves too (option inPoint: "trim"), or stays (option "slip").
//  * Track items become invalid at every change. Actions can only be made inside lockedAccess.
//  * Creating a sequence can fail before or after the sequence is there (options onCreate and afterCreate), and
//    the list of sequences can fail or be incomplete (option onList).
//  * Each source brings its own number of audio tracks (audioTracks of the source, or else of the options).
//  * onItems is told how many track items were handed over, onRead about every question to one of them. The real
//    Premiere can crash when there are too many.
//  * Clips must never lie on top of each other. What a real one does then is not known, so it is an error here.
//  * Adobe does not say in which order the actions of one transaction are carried out (option reverse).
//  * slow makes every change take that many milliseconds, so that something can happen in the middle of a build.
//  * Premiere 26.5.4 keeps the clips of a track in a list. A new clip goes in at its place in time, but moving a clip
//    past another one does not change the list. The end of the sequence is the end of the last clip in the list.
//  * The sound of a source can be a little longer than its picture (audioTail of the source, in ticks).
//  * A source without In/Out points answers with a large negative time, as Premiere 26.5.4 does.
"use strict";

const SECOND = 254016000000n;
const FRAME = 8475667200n; // 30000/1001 fps
const NOT_SET = -101606400000000000n;

let counter = 0;
const newId = (prefix) => `${prefix}-${(counter += 1)}`;

function createFakePremiere(options = {}) {
  const settings = { inPoint: "trim", audioTracks: 1, onTransaction: null, ignore: null, onCreate: null,
    afterCreate: null, onList: null, onRead: null, onItems: null, reverse: false, slow: 0, ...options };
  const log = [];
  const sequences = [];
  let locked = false;
  let selectionOpen = false;
  let transactions = 0;

  const time = (ticks) => ({ ticks: String(ticks) });
  const TickTime = { createWithTicks(text) {
    if (typeof text !== "string" || !/^-?\d+$/.test(text)) throw new Error(`createWithTicks needs a whole-number string, got ${text}`);
    return time(text);
  }, TIME_ZERO: time(0n) };
  const Constants = {
    ContentType: { ANY: 0, SEQUENCE: 1, MEDIA: 2 },
    MediaType: { ANY: 0, DATA: 1, VIDEO: 2, AUDIO: 3 },
    TrackItemType: { EMPTY: 0, CLIP: 1 },
    VideoDisplayFormatType: { FPS_23_976: 1, FPS_25: 2, FPS_29_97: 3, FPS_29_97_NON_DROP: 4 },
  };

  class Media {
    constructor({ name, frames, id = newId("media"), fps = 29.97, start = 0n, xmp = "", markIn = 0, markOut = frames,
      audioTracks = settings.audioTracks, audioTail = 0n }) {
      Object.assign(this, { name, id, fps, xmp, audioTracks, audioTail, length: BigInt(frames) * FRAME });
      this.startTicks = BigInt(start) * FRAME;
      this.marks = { in: BigInt(markIn) * FRAME, out: BigInt(markOut) * FRAME };
    }
    getId() { return this.id; }
    async getContentType() { return Constants.ContentType.MEDIA; }
    async getMediaFilePath() { return `/素材/${this.name}`; }
    async isOffline() { return false; }
    async getFootageInterpretation() { return { getFrameRate: () => this.fps }; }
    async getMedia() {
      return { start: Promise.resolve(time(this.startTicks)), duration: Promise.resolve(time(this.length)) };
    }
    get marked() { return this.marks.in !== 0n || this.marks.out !== this.length; }
    async getInPoint() { return time(this.marked ? this.marks.in : NOT_SET); }
    async getOutPoint() { return time(this.marked ? this.marks.out : NOT_SET); }
    createSetInOutPointsAction() { throw new Error("The panel must never touch the source's In/Out points."); }
  }
  class Folder {
    constructor(name, items) { Object.assign(this, { name, items }); }
    async getItems() { return this.items; }
  }

  const action = (run) => {
    if (!locked) throw new Error("Actions must be created inside lockedAccess.");
    return { run };
  };

  class TrackItem {
    constructor(sequence, clip) { Object.assign(this, { sequence, clip, version: sequence.version }); }
    get data() {
      if (this.version !== this.sequence.version) throw new Error("The script object is no longer valid.");
      if (settings.onRead) settings.onRead(this.clip);
      return this.clip;
    }
    async getName() { return this.data.media.name; }
    async getProjectItem() { return this.data.media; }
    async getStartTime() { return time(this.data.start); }
    async getEndTime() { return time(this.data.end); }
    async getInPoint() { return time(this.data.in); }
    async getOutPoint() { return time(this.data.in + this.data.end - this.data.start); }
    async isDisabled() { return this.data.disabled; }
    edit(name, run) {
      const clip = this.data;
      return action(() => {
        log.push(`${name} ${clip.kind}`);
        if (settings.ignore && settings.ignore(name, clip)) return; // "Success" without any effect.
        run(clip);
        this.sequence.assertNoOverlap(clip, name);
      });
    }
    createSetInPointAction({ ticks }) {
      return this.edit("setIn", (clip) => {
        const delta = BigInt(ticks) - clip.in;
        if (BigInt(ticks) >= clip.in + clip.end - clip.start) throw new Error("In point behind Out point");
        clip.in += delta;
        if (settings.inPoint === "trim") clip.start += delta;
        else clip.end -= delta;
      });
    }
    createSetOutPointAction({ ticks }) {
      return this.edit("setOut", (clip) => {
        if (BigInt(ticks) <= clip.in) throw new Error("Out point before In point");
        clip.end = clip.start + BigInt(ticks) - clip.in;
      });
    }
    createMoveAction({ ticks }) {
      return this.edit("move", (clip) => { clip.start += BigInt(ticks); clip.end += BigInt(ticks); });
    }
    createSetDisabledAction(value) { return this.edit("disable", (clip) => { clip.disabled = value; }); }
  }

  class Sequence {
    constructor(name) { Object.assign(this, { name, id: newId("sequence"), clips: [], markers: [], version: 0 }); }
    get guid() { return { toString: () => this.id }; }
    async getTimebase() { return String(settings.timebase || FRAME); }
    async getSequenceVideoTimeDisplayFormat() { return { type: Constants.VideoDisplayFormatType.FPS_29_97 }; }
    async getZeroPoint() { return time(0n); }
    async getEndTime() {
      const last = new Map(this.clips.map((clip) => [clip.kind + clip.track, clip.end])); // The last one of each track.
      return time([...last.values()].reduce((end, one) => (one > end ? one : end), 0n));
    }
    async getVideoTrackCount() { return 3; }
    async getAudioTrackCount() { return 3; }
    assertNoOverlap(clip, name) {
      const other = this.clips.find((one) => one !== clip && one.kind === clip.kind && one.track === clip.track
        && one.start < clip.end && clip.start < one.end);
      if (other || clip.start < 0n) throw new Error(`${name}: ${other ? "two clips overlap" : "before the start"}`);
    }
    track(kind, index) {
      return { getTrackItems: () => {
        const found = this.clips.filter((clip) => clip.kind === kind && clip.track === index)
          .map((clip) => new TrackItem(this, clip));
        if (settings.onItems) settings.onItems(found.length);
        return found;
      } };
    }
    async getVideoTrack(index) { return this.track("video", index); }
    async getAudioTrack(index) { return this.track("audio", index); }
    overwrite(media, start) {
      const lanes = [["video", 0], ...Array.from({ length: media.audioTracks }, (_, track) => ["audio", track])];
      for (const [kind, track] of lanes) {
        const end = start + media.marks.out - media.marks.in + (kind === "audio" ? media.audioTail : 0n);
        this.clips = this.clips.flatMap((clip) => {
          if (clip.kind !== kind || clip.track !== track || clip.end <= start || clip.start >= end) return [clip];
          const parts = [];
          if (clip.start < start) parts.push({ ...clip, end: start });
          if (clip.end > end) parts.push({ ...clip, start: end, in: clip.in + end - clip.start });
          return parts;
        });
        const clip = { kind, track, media, start, end, in: media.marks.in, disabled: false };
        const next = this.clips.findIndex((one) => one.kind === kind && one.track === track && one.start >= end);
        this.clips.splice(next < 0 ? this.clips.length : next, 0, clip);
      }
    }
  }

  class Project {
    constructor(name, items, own = []) {
      Object.assign(this, { name, id: newId("project"), root: new Folder("root", items), sequences: own });
    }
    get guid() { return { toString: () => this.id }; }
    async getRootItem() { return this.root; }
    async getSequences() { return settings.onList ? settings.onList([...this.sequences]) : [...this.sequences]; }
    async getActiveSequence() { return this.sequences[this.sequences.length - 1] || null; }
    async createSequenceFromMedia(name, clips) {
      if (settings.onCreate) settings.onCreate();
      const sequence = new Sequence(name);
      sequence.overwrite(clips[0], 0n);
      this.sequences.push(sequence);
      return settings.afterCreate ? settings.afterCreate(sequence) : sequence;
    }
    lockedAccess(callback) {
      locked = true;
      try { callback(); } finally { locked = false; }
    }
    executeTransaction(callback, label) {
      if (!locked) throw new Error("executeTransaction outside lockedAccess");
      const actions = [];
      callback({ addAction: (item) => { actions.push(item); return true; } });
      transactions += 1;
      log.push(`— ${label}`);
      if (settings.onTransaction) settings.onTransaction(transactions, label, fake);
      for (const item of settings.reverse ? actions.reverse() : actions) item.run();
      for (const sequence of this.sequences) sequence.version += 1;
      return true;
    }
  }

  const media = (options.sources || [{ name: "長い素材.mov", frames: 200000, id: "source-1" }])
    .map((source) => new Media(source));
  const project = new Project("テスト", [new Folder("撮影", media.slice(0, 1)), ...media.slice(1)], sequences);
  const fake = { log, sequences, project, media, active: project, settings, Sequence, Media, Project };

  fake.ppro = {
    Constants, TickTime,
    Project: { getActiveProject: async () => { // Asked before every change.
      if (settings.slow) await new Promise((resolve) => setTimeout(resolve, settings.slow));
      return fake.active;
    } },
    ProjectItem: { cast: (item) => item },
    FolderItem: { cast: (item) => (item instanceof Folder ? item : null) },
    ClipProjectItem: { cast: (item) => (item instanceof Media ? item : null) },
    Metadata: { getXMPMetadata: async (item) => item.xmp },
    SequenceEditor: { getEditor: (sequence) => ({
      createOverwriteItemAction: (item, start, videoTrack, audioTrack) => action(() => {
        if (videoTrack !== 0 || audioTrack !== 0) throw new Error("unexpected track");
        log.push(`overwrite ${BigInt(start.ticks) / FRAME}`);
        sequence.overwrite(item, BigInt(start.ticks));
      }),
      createRemoveItemsAction: (selection, ripple) => {
        if (!selectionOpen) throw new Error("The selection is no longer valid.");
        const doomed = [...selection.items];
        return action(() => {
          log.push(`remove ${doomed.length} ripple=${ripple}`);
          if (settings.ignore && settings.ignore("remove")) return;
          sequence.clips = sequence.clips.filter((clip) => !doomed.includes(clip));
        });
      },
    }) },
    TrackItemSelection: { createEmptySelection(callback) {
      const selection = { items: [], addItem(item) { this.items.push(item.data); return true; } };
      selectionOpen = true;
      try { callback(selection); } finally { selectionOpen = false; }
      return true;
    } },
    Marker: { MARKER_TYPE_COMMENT: "Comment" },
    Markers: { getMarkers: async (sequence) => ({
      getMarkers: () => sequence.markers.map((marker) => ({
        getName: () => marker.name, getComments: () => marker.comment, getType: () => marker.type,
        getStart: () => marker.start, getDuration: () => marker.duration,
      })),
      createAddMarkerAction: (name, type, start, duration, comment) =>
        action(() => sequence.markers.push({ name, type, start, duration, comment })),
    }) },
  };
  return fake;
}

function fakeStorage(initial = {}) {
  const values = new Map(Object.entries(initial));
  return { getItem: (key) => (values.has(key) ? values.get(key) : null), setItem: (key, value) => values.set(key, String(value)) };
}

module.exports = { FRAME, SECOND, createFakePremiere, fakeStorage };
