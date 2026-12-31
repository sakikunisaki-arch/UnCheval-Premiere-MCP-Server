"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { createHandlers } = require("../../plugin/src/handlers.js");
const { FRAME, createFakePremiere, fakeStorage } = require("./fake_premiere.js");

const ticks = (frames) => String(BigInt(frames) * FRAME);
const cut = (index, start, sourceIn, sourceOut, more = {}) => ({
  index, media_id: "source-1", start: ticks(start), end: ticks(start + sourceOut - sourceIn),
  in: ticks(sourceIn), out: ticks(sourceOut), disabled: false, marker: null, ...more,
});
/** The fixed test of the request: [100,160), [300,390) disabled with a marker, [120,150). */
const fixedPlan = (more = {}) => ({
  request_id: "fixed-1", fingerprint: "f", project_id: null, name: "固定テスト", ticks_per_frame: String(FRAME),
  cuts: [
    cut(0, 0, 100, 160),
    cut(1, 60, 300, 390, { disabled: true, marker: { name: "無効カット", comment: "言い直しのため除外" } }),
    cut(2, 150, 120, 150),
  ], ...more,
});
const handlersFor = (fake, storage = fakeStorage()) =>
  createHandlers(fake.ppro, storage, { sleep: async () => {}, tries: 2 });
const placed = (sequence, kind) => sequence.clips.filter((clip) => clip.kind === kind)
  .sort((a, b) => (a.start < b.start ? -1 : 1))
  .map((clip) => [clip.start / FRAME, clip.end / FRAME, clip.in / FRAME, clip.disabled].map((v) => (typeof v === "bigint" ? Number(v) : v)));
const EXPECTED = [[0, 60, 100, false], [60, 150, 300, true], [150, 180, 120, false]];
const failure = async (promise) => {
  try { await promise; } catch (error) { return error; }
  throw new Error("expected a failure");
};

for (const inPoint of ["trim", "slip"]) {
  test(`the fixed test is placed exactly when an In point behaves as "${inPoint}"`, async () => {
    const fake = createFakePremiere({ inPoint, audioTracks: 2 });
    const steps = [];
    const result = await handlersFor(fake)("build", fixedPlan(), (step) => steps.push(step));
    const [sequence] = fake.sequences;
    assert.equal(fake.sequences.length, 1);
    assert.deepEqual(placed(sequence, "video"), EXPECTED);
    assert.deepEqual(placed(sequence, "audio").filter((_, i) => i % 2 === 0), EXPECTED);
    assert.equal(sequence.clips.length, 9);
    assert.deepEqual(sequence.markers.map((m) => [m.name, m.comment, m.start.ticks]), [["無効カット", "言い直しのため除外", ticks(60)]]);
    assert.deepEqual(result.completed_cuts, [0, 1, 2]);
    assert.equal(result.first_clips_removed, 3);
    assert.ok(steps.length > 3);
  });
}

test("cuts are right when the source already has its own In/Out points, and those stay", async () => {
  for (const [markIn, markOut] of [[200, 250], [0, 50], [130, 140], [1000, 200000]]) {
    const fake = createFakePremiere();
    fake.media[0].marks = { in: BigInt(markIn) * FRAME, out: BigInt(markOut) * FRAME };
    await handlersFor(fake)("build", fixedPlan(), () => {});
    assert.deepEqual(placed(fake.sequences[0], "video"), EXPECTED, `marks ${markIn}-${markOut}`);
    assert.deepEqual(placed(fake.sequences[0], "audio"), EXPECTED);
    assert.deepEqual(fake.media[0].marks, { in: BigInt(markIn) * FRAME, out: BigInt(markOut) * FRAME });
  }
});

test("an existing sequence of the same name stops the build before anything is made", async () => {
  const fake = createFakePremiere();
  fake.sequences.push(new fake.Sequence("固定テスト".normalize("NFD")));
  const handle = handlersFor(fake);
  const error = await failure(handle("build", fixedPlan(), () => {}));
  assert.equal(error.code, "sequence_exists");
  assert.equal(error.details.changed, false);
  assert.equal(fake.sequences.length, 1);
  assert.deepEqual(fake.log, []);
  assert.equal((await handle("find_build", { request_id: "fixed-1" })).record, null);
});

test("existing sequences are not changed", async () => {
  const fake = createFakePremiere();
  const other = new fake.Sequence("本編");
  other.overwrite(fake.media[0], 0n);
  fake.sequences.push(other);
  const before = structuredClone(other.clips.map(({ media, ...clip }) => clip));
  await handlersFor(fake)("build", fixedPlan(), () => {});
  assert.deepEqual(other.clips.map(({ media, ...clip }) => clip), before);
  assert.deepEqual(other.markers, []);
});

test("a success that changed nothing is noticed, and nothing else is tried instead", async () => {
  for (const [name, code] of [["setIn", "not_applied"], ["setOut", "not_applied"], ["disable", "not_applied"], ["remove", "not_applied"]]) {
    const fake = createFakePremiere({ ignore: (action) => action === name });
    const error = await failure(handlersFor(fake)("build", fixedPlan(), () => {}));
    assert.equal(error.code, code, name);
    assert.equal(error.details.changed, true);
    assert.equal(error.details.remains.sequence.name, "固定テスト");
    assert.ok(error.details.remains.contents.clips.length > 0);
    assert.equal(fake.log.filter((line) => line.startsWith(name)).length <= 3, true);
  }
});

test("disabling must take effect on audio too", async () => {
  const fake = createFakePremiere({ ignore: (action, clip) => action === "disable" && clip.kind === "audio" });
  const error = await failure(handlersFor(fake)("build", fixedPlan(), () => {}));
  assert.equal(error.code, "not_applied");
  assert.match(error.message, /カット 2: 無効にする/);
  assert.deepEqual(error.details.remains.completed_cuts, [0]);
});

test("switching the project stops the work, and says what is left", async () => {
  const fake = createFakePremiere({
    onTransaction: (count, _label, self) => { if (count === 4) self.active = new self.Project("別のプロジェクト", []); },
  });
  const error = await failure(handlersFor(fake)("build", fixedPlan(), () => {}));
  assert.equal(error.code, "project_changed");
  assert.equal(error.details.active_project, "別のプロジェクト");
  assert.equal(error.details.remains.sequence.name, "固定テスト");
  assert.equal(fake.log.filter((line) => line.startsWith("—")).length, 4);
});

test("a different project than the listed one is refused", async () => {
  const fake = createFakePremiere();
  const error = await failure(handlersFor(fake)("build", fixedPlan({ project_id: "other" }), () => {}));
  assert.equal(error.code, "project_changed");
  assert.equal(fake.sequences.length, 0);
});

test("a sequence with another frame rate stops the build", async () => {
  const fake = createFakePremiere({ timebase: 10160640000n });
  const error = await failure(handlersFor(fake)("build", fixedPlan(), () => {}));
  assert.equal(error.code, "wrong_frame_rate");
  assert.equal(error.details.changed, true);
});

test("the same request_id never builds twice, also after the panel was reloaded", async () => {
  const fake = createFakePremiere();
  const storage = fakeStorage();
  const handle = handlersFor(fake, storage);
  await handle("build", fixedPlan(), () => {});
  assert.equal((await failure(handle("build", fixedPlan({ name: "別名" }), () => {}))).code, "request_id_used");
  const reloaded = handlersFor(fake, storage);
  assert.equal((await reloaded("find_build", { request_id: "fixed-1" })).record.state, "done");
  assert.equal((await failure(reloaded("build", fixedPlan({ name: "別名" }), () => {}))).code, "request_id_used");
  assert.equal(fake.sequences.length, 1);
});

test("work cut off by closing the panel is reported as interrupted", async () => {
  const fake = createFakePremiere();
  const storage = fakeStorage();
  let reached;
  const halfway = new Promise((resolve) => { reached = resolve; });
  const stuck = createHandlers(fake.ppro, storage, { tries: 2, sleep: () => new Promise(() => {}) });
  fake.settings.ignore = (action) => { if (action === "setOut") reached(); return action === "setOut"; };
  stuck("build", fixedPlan(), () => {});
  await halfway;
  assert.equal((await stuck("find_build", { request_id: "fixed-1" })).record.state, "running");
  assert.equal((await failure(stuck("build", fixedPlan({ request_id: "second", name: "二本目" }), () => {}))).code, "busy");
  const { record } = await handlersFor(fake, storage)("find_build", { request_id: "fixed-1" });
  assert.equal(record.state, "interrupted");
  assert.equal(record.sequence_id, fake.sequences[0].id);
});

test("no build starts when it cannot be recorded", async () => {
  const fake = createFakePremiere();
  const storage = { getItem: () => null, setItem: () => { throw new Error("quota"); } };
  const error = await failure(handlersFor(fake, storage)("build", fixedPlan(), () => {}));
  assert.equal(error.code, "cannot_record");
  assert.equal(fake.sequences.length, 0);
});

test("media in folders is listed with what Premiere provides", async () => {
  const fake = createFakePremiere();
  const { media, total } = await handlersFor(fake)("list_media", {});
  assert.equal(total, 1);
  assert.equal(media[0].bin, "/撮影");
  assert.equal(media[0].duration_ticks, ticks(200000));
  assert.equal(media[0].xmp, null);
  assert.equal(media[0].missing.xmp, "empty");
});

test("reading without a name takes the active sequence, and an ambiguous name is refused", async () => {
  const fake = createFakePremiere();
  const handle = handlersFor(fake);
  assert.equal((await failure(handle("read_sequence", {}))).code, "no_sequence");
  await handle("build", fixedPlan(), () => {});
  const answer = await handle("read_sequence", {});
  assert.equal(answer.sequence.clips.length, 6);
  assert.equal(answer.sequence.end, ticks(180));
  fake.sequences.push(new fake.Sequence("固定テスト"));
  assert.equal((await failure(handle("read_sequence", { name: "固定テスト" }))).code, "sequence_ambiguous");
  assert.equal((await failure(handle("read_sequence", { name: "ない" }))).code, "sequence_not_found");
});
