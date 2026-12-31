"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { createHandlers } = require("../../plugin/src/handlers.js");
const { createLedger } = require("../../plugin/src/ledger.js");
const { FRAME, SECOND, createFakePremiere, fakeStorage } = require("./fake_premiere.js");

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
const handlersFor = (fake, storage = fakeStorage(), more = {}) =>
  createHandlers(fake.ppro, storage, { sleep: async () => {}, tries: 2, ...more });
/** So little room that every cut is a batch of its own. */
const ONE_BY_ONE = { room: 1n };
/** In the order in which Premiere itself keeps the clips, which has to be the order of time. */
const placed = (sequence, kind) => sequence.clips.filter((clip) => clip.kind === kind)
  .map((clip) => [clip.start / FRAME, clip.end / FRAME, clip.in / FRAME, clip.disabled].map((v) => (typeof v === "bigint" ? Number(v) : v)));
const EXPECTED = [[0, 60, 100, false], [60, 150, 300, true], [150, 180, 120, false]];
const failure = async (promise) => {
  try { await promise; } catch (error) { return error; }
  throw new Error("expected a failure");
};

for (const [inPoint, reverse, more] of [["trim", false, {}], ["slip", false, {}], ["trim", true, {}], ["slip", true, {}],
  ["trim", false, ONE_BY_ONE], ["slip", false, ONE_BY_ONE]]) {
  test(`the fixed test is placed exactly: In point "${inPoint}"${reverse ? ", actions in reverse" : ""}${more.room ? ", one by one" : ""}`, async () => {
    const fake = createFakePremiere({ inPoint, reverse, audioTracks: 2 });
    const steps = [];
    const result = await handlersFor(fake, fakeStorage(), more)("build", fixedPlan(), (step) => steps.push(step));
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
  for (const [markIn, markOut] of [[200, 250], [0, 50], [130, 140], [1000, 200000], [0, 199999]]) {
    for (const inPoint of ["trim", "slip"]) {
      const fake = createFakePremiere({ inPoint });
      fake.media[0].marks = { in: BigInt(markIn) * FRAME, out: BigInt(markOut) * FRAME };
      await handlersFor(fake)("build", fixedPlan(), () => {});
      assert.deepEqual(placed(fake.sequences[0], "video"), EXPECTED, `marks ${markIn}-${markOut} ${inPoint}`);
      assert.deepEqual(placed(fake.sequences[0], "audio"), EXPECTED);
      assert.deepEqual(fake.media[0].marks, { in: BigInt(markIn) * FRAME, out: BigInt(markOut) * FRAME });
    }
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
    assert.equal(fake.log.filter((line) => line.startsWith(name)).length <= 6, true); // Each clip at most once.
  }
});

test("disabling must take effect on audio too", async () => {
  for (const [more, done] of [[{}, []], [ONE_BY_ONE, [0]]]) { // Only the cuts of finished batches are completed.
    const fake = createFakePremiere({ ignore: (action, clip) => action === "disable" && clip.kind === "audio" });
    const error = await failure(handlersFor(fake, fakeStorage(), more)("build", fixedPlan(), () => {}));
    assert.equal(error.code, "not_applied");
    assert.match(error.message, /無効にする.*カット 2 の A1/);
    assert.deepEqual(error.details.remains.completed_cuts, done);
    assert.match(error.details.remains.note, /仮の位置/);
  }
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

// ---------------------------------------------------------------- failures after Premiere was asked to create

/** Premiere has been asked to create the sequence, and from then on its list of sequences cannot be read. */
const blindAfterCreate = (more = {}) => {
  let asked = false;
  return createFakePremiere({
    onCreate: () => { asked = true; },
    onList: (list) => { if (asked) throw new Error("list failed"); return list; },
    ...more,
  });
};
const assertUncertain = async (fake, handle, storage, error) => {
  assert.equal(error.details.uncertain, true);
  assert.equal("changed" in error.details, false, "it must not claim to know whether something changed");
  assert.equal((await handle("find_build", { request_id: "fixed-1" })).record.state, "uncertain");
  const count = fake.sequences.length;
  for (const panel of [handle, handlersFor(fake, storage)]) { // The second one is the panel after a reload.
    assert.equal((await failure(panel("build", fixedPlan(), () => {}))).code, "request_id_used");
  }
  assert.equal(fake.sequences.length, count);
};

test("a failed creation is uncertain when the project cannot be read afterwards, and is never repeated", async () => {
  const fake = blindAfterCreate({ afterCreate: () => { throw new Error("creation failed"); } });
  const storage = fakeStorage();
  const handle = handlersFor(fake, storage);
  const error = await failure(handle("build", fixedPlan(), () => {}));
  assert.equal(error.code, "creation_unknown");
  assert.match(error.message, /creation failed.*list failed/);
  assert.equal(fake.sequences.length, 1); // It is there, although nobody could see it.
  await assertUncertain(fake, handle, storage, error);
});

test("a list without the sequences known before proves nothing", async () => {
  let asked = false;
  const fake = createFakePremiere({
    onCreate: () => { asked = true; throw new Error("creation failed"); },
    onList: (list) => (asked ? [] : list),
  });
  fake.sequences.push(new fake.Sequence("本編"));
  const storage = fakeStorage();
  const handle = handlersFor(fake, storage);
  await assertUncertain(fake, handle, storage, await failure(handle("build", fixedPlan(), () => {})));
});

test("a project switched during a failed creation leaves the outcome uncertain", async () => {
  const fake = createFakePremiere({
    onCreate: () => { fake.active = new fake.Project("別のプロジェクト", []); throw new Error("creation failed"); },
  });
  const storage = fakeStorage();
  const handle = handlersFor(fake, storage);
  await assertUncertain(fake, handle, storage, await failure(handle("build", fixedPlan(), () => {})));
});

test("an existing sequence returned as the new one is not reported as unchanged", async () => {
  const fake = createFakePremiere({ onCreate: () => {}, afterCreate: () => { fake.sequences.pop(); return fake.sequences[0]; } });
  fake.sequences.push(new fake.Sequence("本編"));
  const storage = fakeStorage();
  const handle = handlersFor(fake, storage);
  await assertUncertain(fake, handle, storage, await failure(handle("build", fixedPlan(), () => {})));
  assert.equal(fake.sequences[0].clips.length, 0);
});

test("a sequence that turns up after a failed creation is reported as left over", async () => {
  let made = null;
  let reads = 0;
  const fake = createFakePremiere({
    afterCreate: (sequence) => { made = sequence; throw new Error("creation failed"); },
    onList: (list) => (made && (reads += 1) < 2 ? list.filter((sequence) => sequence !== made) : list),
  });
  const handle = handlersFor(fake);
  const error = await failure(handle("build", fixedPlan(), () => {}));
  assert.equal(error.details.changed, true);
  assert.equal(error.details.remains.sequence.id, made.id);
  assert.equal((await handle("find_build", { request_id: "fixed-1" })).record.sequence_id, made.id);
});

/** Creating fails, and at the same moment a sequence of another name turns up, for example made by somebody else. */
const strangerDuringCreate = (more = {}) => {
  const fake = createFakePremiere({
    onCreate: () => {
      fake.stranger = new fake.Sequence("別の人のシーケンス");
      fake.sequences.push(fake.stranger);
      if (!more.afterCreate) throw new Error("creation failed");
    },
    ...more,
  });
  return fake;
};

test("a new sequence of another name is never taken for the result", async () => {
  const fake = strangerDuringCreate();
  const storage = fakeStorage();
  const handle = handlersFor(fake, storage);
  const error = await failure(handle("build", fixedPlan(), () => {}));
  assert.equal(error.code, "creation_unknown");
  await assertUncertain(fake, handle, storage, error);
  const { record } = await handle("find_build", { request_id: "fixed-1" });
  assert.equal("sequence_id" in record, false);
  assert.equal(record.sequence_name, "固定テスト");
  const said = JSON.stringify([error.message, error.details, record]);
  assert.equal(said.includes(fake.stranger.id), false, said);
});

test("the search goes on past a new sequence of another name", async () => {
  let made = null;
  let reads = 0;
  const fake = strangerDuringCreate({
    afterCreate: (sequence) => { made = sequence; throw new Error("creation failed"); },
    onList: (list) => (made && (reads += 1) < 2 ? list.filter((sequence) => sequence !== made) : list),
  });
  const handle = handlersFor(fake);
  const error = await failure(handle("build", fixedPlan(), () => {}));
  assert.equal(error.details.changed, true);
  assert.equal(error.details.remains.sequence.id, made.id);
  assert.equal((await handle("find_build", { request_id: "fixed-1" })).record.sequence_id, made.id);
});

test("a creation that failed for certain changes nothing, and the request_id is free again", async () => {
  let broken = true;
  const fake = createFakePremiere({ onCreate: () => { if (broken) throw new Error("creation failed"); } });
  fake.sequences.push(new fake.Sequence("本編"));
  const handle = handlersFor(fake);
  const error = await failure(handle("build", fixedPlan(), () => {}));
  assert.equal(error.code, "action_failed");
  assert.equal(error.details.changed, false);
  assert.equal((await handle("find_build", { request_id: "fixed-1" })).record, null);
  broken = false;
  assert.deepEqual((await handle("build", fixedPlan(), () => {})).completed_cuts, [0, 1, 2]);
});

test("a failure before Premiere is asked to create still changes nothing", async () => {
  const fake = createFakePremiere({ onList: () => { throw new Error("list failed"); } });
  const handle = handlersFor(fake);
  const error = await failure(handle("build", fixedPlan(), () => {}));
  assert.equal(error.details.changed, false);
  assert.equal((await handle("find_build", { request_id: "fixed-1" })).record, null);
});

test("a record that cannot be written after the creation blocks neither the answer nor later work", async () => {
  let full = false;
  const values = fakeStorage();
  const storage = { getItem: values.getItem, setItem: (key, value) => { if (full) throw new Error("quota"); values.setItem(key, value); } };
  const fake = createFakePremiere({ onCreate: () => { full = true; } });
  const handle = handlersFor(fake, storage);
  const error = await failure(handle("build", fixedPlan(), () => {}));
  assert.equal(error.details.changed, true);
  assert.equal(error.details.remains.sequence.name, "固定テスト");
  assert.equal((await handle("find_build", { request_id: "fixed-1" })).record.state, "interrupted");
  full = false;
  fake.settings.onCreate = null;
  assert.ok(await handle("build", fixedPlan({ request_id: "second", name: "二本目" }), () => {}));
  assert.equal(fake.sequences.length, 2);
});

// ---------------------------------------------------------------- audio

test("a source that has audio must bring at least one audio clip", async () => {
  const fake = createFakePremiere({ audioTracks: 0 });
  const error = await failure(handlersFor(fake)("build", fixedPlan({ with_audio: ["source-1"] }), () => {}));
  assert.equal(error.code, "audio_missing");
  assert.equal(error.details.changed, true);
  // Without that knowledge the panel cannot tell; the server says so in its answer.
  const other = createFakePremiere({ audioTracks: 0 });
  assert.deepEqual((await handlersFor(other)("build", fixedPlan({ with_audio: [] }), () => {})).completed_cuts, [0, 1, 2]);
});

const TWO = (first, second) => [
  { name: "a.mov", frames: 5000, id: "source-1", audioTracks: first },
  { name: "b.mov", frames: 3000, id: "source-2", audioTracks: second },
];
const twoPlan = (more = {}) => fixedPlan({
  cuts: [
    cut(0, 0, 100, 160),
    cut(1, 60, 300, 390, { media_id: "source-2", disabled: true }),
    cut(2, 150, 120, 150),
    cut(3, 180, 10, 30, { media_id: "source-2" }),
  ], ...more,
});

for (const [first, second] of [[2, 1], [1, 2], [3, 0], [0, 2]]) {
  test(`two sources with ${first} and ${second} audio tracks are placed exactly`, async () => {
    const fake = createFakePremiere({ sources: TWO(first, second) });
    const withAudio = [first && "source-1", second && "source-2"].filter(Boolean);
    const result = await handlersFor(fake)("build", twoPlan({ with_audio: withAudio }), () => {});
    assert.deepEqual(result.completed_cuts, [0, 1, 2, 3]);
    const [sequence] = fake.sequences;
    const rows = [[0, 60, 100, false, "source-1"], [60, 150, 300, true, "source-2"], [150, 180, 120, false, "source-1"], [180, 200, 10, false, "source-2"]];
    const found = (kind, track) => sequence.clips.filter((clip) => clip.kind === kind && clip.track === track)
      .map((clip) => [Number(clip.start / FRAME), Number(clip.end / FRAME), Number(clip.in / FRAME), clip.disabled, clip.media.id]);
    assert.deepEqual(found("video", 0), rows);
    for (let track = 0; track < 3; track += 1) {
      const wanted = rows.filter((row) => (row[4] === "source-1" ? first : second) > track);
      assert.deepEqual(found("audio", track), wanted, `A${track + 1}`);
    }
  });
}

test("nothing of a long source is left over behind a shorter one, whatever their order", async () => {
  const sources = [["long", 9000, 2], ["short", 400, 1], ["middle", 3000, 3], ["marked", 5000, 2]]
    .map(([id, frames, audioTracks]) => ({ name: `${id}.mov`, id, frames, audioTracks, audioTail: SECOND / 2n / BigInt(audioTracks),
      ...(id === "marked" ? { markIn: 200, markOut: 900 } : {}) }));
  const cuts = Array.from({ length: 24 }, (_, index) => {
    const { id } = sources[(index * 7 + (index >> 2)) % 4];
    const from = (index * 53) % 380;
    return cut(index, index * 12, from, from + 12, { media_id: id, disabled: index % 5 === 0 });
  });
  for (const [more, inPoint] of [[{}, "trim"], [{}, "slip"], [{ room: 90n * SECOND }, "trim"], [{ room: 900n * SECOND }, "slip"]]) {
    const fake = createFakePremiere({ sources, inPoint });
    await handlersFor(fake, fakeStorage(), more)("build", fixedPlan({ cuts }), () => {});
    assert.equal((await fake.sequences[0].getEndTime()).ticks, cuts.at(-1).end);
    const [sequence] = fake.sequences;
    for (const lane of ["video0", "audio0", "audio1", "audio2"]) {
      const wanted = cuts.filter((one) => lane === "video0" || sources.find((source) => source.id === one.media_id).audioTracks > Number(lane[5]));
      assert.deepEqual(sequence.clips.filter((clip) => clip.kind + clip.track === lane)
        .map((clip) => [String(clip.start), String(clip.end), String(clip.in), clip.disabled, clip.media.id]),
      wanted.map((one) => [one.start, one.end, one.in, one.disabled, one.media_id]), lane);
    }
  }
});

test("sound that is a little longer than its picture is not left over behind another source", async () => {
  for (const [first, second] of [[3000, 2000], [3000, 3000], [2000, 3000]]) {
    const fake = createFakePremiere({ sources: [
      { name: "a.mov", frames: first, id: "source-1", audioTail: SECOND / 2n },
      { name: "b.mov", frames: second, id: "source-2" },
    ] });
    const cuts = spreadCuts(12, 0, 200).map((one, index) => (index % 3 === 2 ? { ...one, media_id: "source-2" } : one));
    await handlersFor(fake)("build", fixedPlan({ cuts }), () => {});
    for (const kind of ["video", "audio"]) assert.deepEqual(placed(fake.sequences[0], kind), rowsOf(cuts));
  }
});

test("audio missing from only the second source is noticed", async () => {
  const fake = createFakePremiere({ sources: TWO(2, 0) });
  const error = await failure(handlersFor(fake)("build", twoPlan({ with_audio: ["source-1", "source-2"] }), () => {}));
  assert.equal(error.code, "audio_missing");
  assert.match(error.message, /カット 2/);
  assert.deepEqual(error.details.remains.completed_cuts, []);
});

test("only the last 50 builds are remembered", () => {
  const ledger = createLedger(fakeStorage());
  for (let index = 0; index < 51; index += 1) {
    ledger.begin({ request_id: `r-${index}` });
    ledger.finish(`r-${index}`, "done", {});
  }
  assert.equal(ledger.find("r-0"), null);
  assert.equal(ledger.find("r-1").state, "done");
  assert.equal(ledger.find("r-50").state, "done");
});

// ---------------------------------------------------------------- how much is read while the cuts are placed

const shortCuts = (count) => Array.from({ length: count }, (_, index) => {
  const from = (index * 37) % 360;
  return cut(index, index * 15, from, from + 15, { disabled: index % 10 === 9 });
});

test("the work for one cut does not grow with the number of cuts", async () => {
  const perCut = {};
  const handedOver = {};
  for (const count of [10, 100]) {
    let reads = 0;
    let items = 0;
    const fake = createFakePremiere({ onRead: () => { reads += 1; }, onItems: (some) => { items += some; } });
    const result = await handlersFor(fake)("build", fixedPlan({ cuts: shortCuts(count) }), () => {});
    assert.equal(result.completed_cuts.length, count);
    assert.deepEqual(placed(fake.sequences[0], "video"), shortCuts(count).map((one, index) =>
      [index * 15, index * 15 + 15, Number(BigInt(one.in) / FRAME), one.disabled]));
    perCut[count] = reads / count;
    handedOver[count] = items / count;
  }
  assert.ok(handedOver[100] < handedOver[10] * 1.2 && handedOver[100] <= 20, JSON.stringify(handedOver));
  assert.ok(perCut[100] < perCut[10] * 1.2 && perCut[100] <= 90, JSON.stringify(perCut));
});

test("a finished cut that disappears is noticed at once", async () => {
  for (const [lost, words] of [[1, /カット 3: .*カット 3 の映像が V1 に入っていません/], [2, /カット 3: .*2 個から 1 個に減りました/]]) {
    const fake = createFakePremiere({
      onTransaction: (_count, label, self) => {
        if (!label.startsWith("UnCheval: カット 3: 素材を置く")) return;
        const [sequence] = self.sequences;
        const gone = sequence.clips.filter((clip) => clip.kind === "video").slice(0, lost);
        sequence.clips = sequence.clips.filter((clip) => !gone.includes(clip));
      },
    });
    const error = await failure(handlersFor(fake, fakeStorage(), ONE_BY_ONE)("build", fixedPlan(), () => {}));
    assert.equal(error.code, "not_applied");
    assert.match(error.message, words);
    assert.deepEqual(error.details.remains.completed_cuts, [0, 1]);
  }
});

test("Premiere is left alone for a moment between the last change and the reading of everything", async () => {
  for (const ignore of [null, (action) => action === "disable"]) { // Finished, and stopped halfway.
    const events = [];
    const fake = createFakePremiere({ ignore, onTransaction: () => events.push("change") });
    const handle = createHandlers(fake.ppro, fakeStorage(), { sleep: async (ms) => { events.push(ms); }, tries: 2 });
    await handle("build", fixedPlan(), () => {}).catch(() => {});
    assert.equal(events.at(-1), 500, JSON.stringify(events.slice(-4)));
  }
});

// ---------------------------------------------------------------- cuts are put down behind the program, then moved

test("a cut of the same batch that is damaged in a later step is noticed", async () => {
  const fake = createFakePremiere({
    onTransaction: (_count, label, self) => {
      if (label.includes("無効にする")) self.sequences[0].clips.find((clip) => clip.kind === "video" && clip.start === 0n).end -= FRAME;
    },
  });
  const error = await failure(handlersFor(fake)("build", fixedPlan(), () => {}));
  assert.equal(error.code, "not_applied");
  assert.match(error.message, /カット 1 の V1/);
});

test("cuts from late in a long source go in without coming near the longest sequence Premiere allows", async () => {
  for (const marks of [null, { in: 1000n * FRAME, out: 190000n * FRAME }]) {
    let longest = 0n;
    const measure = (self) => { for (const clip of self.sequences[0].clips) if (clip.end > longest) longest = clip.end; };
    const fake = createFakePremiere({ inPoint: "trim", onTransaction: (_count, _label, self) => measure(self) }); // 111 minutes.
    if (marks) fake.media[0].marks = marks;
    const cuts = Array.from({ length: 14 }, (_, index) => cut(index, index * 20, 199000 - index * 50, 199020 - index * 50));
    const result = await handlersFor(fake)("build", fixedPlan({ cuts }), () => {});
    assert.equal(result.completed_cuts.length, 14);
    for (const kind of ["video", "audio"]) {
      assert.deepEqual(placed(fake.sequences[0], kind), cuts.map((_, index) => [index * 20, index * 20 + 20, 199000 - index * 50, false]));
    }
    assert.ok(longest < 14n * 3600n * SECOND, `${longest / SECOND} seconds`);
  }
});

test("a source with In/Out points and of unknown length is refused before anything is made", async () => {
  const fake = createFakePremiere();
  fake.media[0].marks = { in: 10n * FRAME, out: 400n * FRAME };
  fake.media[0].getMedia = async () => { throw new Error("offline"); };
  const error = await failure(handlersFor(fake)("build", fixedPlan(), () => {}));
  assert.equal(error.code, "no_duration");
  assert.equal(error.details.changed, false);
  assert.equal(fake.sequences.length, 0);
});

test("a source that starts elsewhere than its In/Out points say stops the build before clips can collide", async () => {
  const fake = createFakePremiere();
  fake.media[0].marks = { in: 500n * FRAME, out: 700n * FRAME };
  fake.media[0].getInPoint = fake.media[0].getOutPoint = async () => ({ ticks: "-101606400000000000" });
  const error = await failure(handlersFor(fake)("build", fixedPlan(), () => {}));
  assert.equal(error.code, "no_room");
  assert.equal(error.details.changed, true);
  assert.equal(fake.log.some((line) => /^(setIn|setOut|move)/.test(line)), false);
});

// ---------------------------------------------------------------- long sources, and the limit for what is handed over

const HOUR = 107892; // Frames, at 29.97 fps.
const LIMIT = 10000;
/** 15 frames each, from the whole length between two frames of the source, not in the order of time. */
const spreadCuts = (count, first, last) => Array.from({ length: count }, (_, index) => {
  const from = first + Math.floor((((index * 37) % count) * (last - first - 15)) / (count - 1));
  return cut(index, index * 15, from, from + 15, { disabled: index % 10 === 9 });
});
const rowsOf = (cuts) => cuts.map((one, index) => [index * 15, index * 15 + 15, Number(BigInt(one.in) / FRAME), one.disabled]);
const sourceOf = (frames, marks) => [{ name: "長い素材.mov", frames, id: "source-1", ...(marks ? { markIn: marks[0], markOut: marks[1] } : {}) }];

for (const [what, marks, first, last] of [
  ["inside the In/Out points", [150000, 160000], 150000, 160000],
  ["before the In point", [3000, 9000], 0, 2900],
  ["behind the Out point", [100, 400], 500, 3000],
  ["on both sides of short In/Out points", [1500, 1510], 0, 3000],
  ["partly before the In point and partly inside", [6000, 30000], 0, 20000],
  ["at the start of In/Out points around almost everything", [10, 199990], 10, 3000],
]) {
  test(`a marked source takes no more room than its points and the cuts need: ${what}`, async () => {
    for (const [inPoint, reverse] of [["trim", false], ["slip", false], ["trim", true], ["slip", true]]) {
      const fake = createFakePremiere({ inPoint, reverse, sources: sourceOf(200000, marks) });
      const cuts = spreadCuts(40, first, last);
      const steps = [];
      await handlersFor(fake)("build", fixedPlan({ cuts }), (step) => steps.push(step));
      for (const kind of ["video", "audio"]) assert.deepEqual(placed(fake.sequences[0], kind), rowsOf(cuts), `${kind} ${inPoint}`);
      assert.equal(steps.filter((step) => step.includes("置いた結果の確認")).length, 1, "all cuts fit into one batch");
      assert.deepEqual(fake.media[0].marks, { in: BigInt(marks[0]) * FRAME, out: BigInt(marks[1]) * FRAME });
    }
  });
}

for (const [hours, name, marks, count, fits] of [
  [1, "no In/Out points", null, 100, true],
  [1, "no In/Out points", null, 500, false],
  [2, "no In/Out points", null, 100, true],
  [2, "no In/Out points", null, 500, false],
  [2, "In/Out points around almost everything", (end) => [30, end - 30], 100, true],
  [2, "In/Out points around almost everything", (end) => [30, end - 30], 500, false],
  [2, "In/Out points around one minute", () => [100000, 101800], 100, true],
  [2, "In/Out points around one minute", () => [100000, 101800], 500, true],
  [2, "In/Out points in the middle, and cuts from everywhere", (end) => [end / 2, end / 2 + 1800, "everywhere"], 100, true],
  [2, "In/Out points in the middle, and cuts from everywhere", (end) => [end / 2, end / 2 + 1800, "everywhere"], 500, false],
  [2, "In/Out points at the end, and cuts from everywhere", (end) => [end - 1800, end, "everywhere"], 100, false],
  [2, "In/Out points at the end, and cuts from everywhere", (end) => [end - 1800, end, "everywhere"], 500, false],
  [10, "no In/Out points", null, 100, false],
  [10, "no In/Out points", null, 500, false],
]) {
  test(`${count} cuts from ${hours} h with ${name} ${fits ? "stay below the limit" : "are refused before anything is made"}`, async () => {
    let items = 0;
    const end = hours * HOUR;
    const points = marks && marks(end);
    const fake = createFakePremiere({ sources: sourceOf(end, points), onItems: (some) => { items += some; } });
    const cuts = points && !points[2] ? spreadCuts(count, points[0], points[1]) : spreadCuts(count, 0, end);
    const handle = handlersFor(fake);
    const plan = fixedPlan({ cuts });
    if (fits) {
      const result = await handle("build", plan, () => {});
      await handle("read_sequence", { id: result.sequence_id }); // The check of the server.
      assert.deepEqual(placed(fake.sequences[0], "video"), rowsOf(cuts));
      assert.ok(items <= LIMIT, `${items} clips were handed over`);
      assert.ok(items <= result.estimated_clips && items >= result.estimated_clips * 0.9, `${items}, estimated ${result.estimated_clips}`);
      return;
    }
    const error = await failure(handle("build", plan, () => {}));
    assert.equal(error.code, "too_many_clips");
    assert.equal(error.details.changed, false);
    assert.ok(error.details.estimated_clips > LIMIT && error.details.limit === LIMIT && error.details.batches > 1, JSON.stringify(error.details));
    assert.deepEqual([fake.sequences.length, items, fake.log.length], [0, 0, 0]);
    assert.deepEqual(await handle("find_build", { request_id: plan.request_id }), { record: null });
  });
}

test("the refusal says how many cuts would do, and that many can be built with the same request_id", async () => {
  const fake = createFakePremiere({ sources: sourceOf(2 * HOUR) });
  const handle = handlersFor(fake);
  const cuts = spreadCuts(500, 0, 2 * HOUR);
  const error = await failure(handle("build", fixedPlan({ cuts }), () => {}));
  const some = error.details.cuts_that_fit;
  assert.match(error.message, new RegExp(`分けて.*${some} カット`));
  const more = await failure(handle("build", fixedPlan({ cuts: cuts.slice(0, some + 1) }), () => {}));
  assert.equal(more.code, "too_many_clips");
  const result = await handle("build", fixedPlan({ cuts: cuts.slice(0, some) }), () => {});
  assert.equal(result.completed_cuts.length, some);
  assert.ok(result.estimated_clips <= LIMIT && result.batches > 1);
});

test("In/Out points that cannot be read are given room for the worst case", async () => {
  for (const [markIn, markOut] of [[4000, 4500], [0, 5000], [10, 20]]) {
    const fake = createFakePremiere({ sources: sourceOf(5000, [markIn, markOut]) });
    fake.media[0].getInPoint = async () => { throw new Error("not available"); };
    await handlersFor(fake)("build", fixedPlan(), () => {});
    assert.deepEqual(placed(fake.sequences[0], "video"), EXPECTED, `marks ${markIn}-${markOut}`);
  }
});

for (const [what, frames, count, fits] of [
  ["2 h and 1 h", [2 * HOUR, HOUR], 50, true],
  ["2 h and 10 seconds", [2 * HOUR, 300], 50, true],
  ["2 h and 10 seconds", [2 * HOUR, 300], 500, false],
]) {
  test(`${count} cuts from two sources of ${what} ${fits ? "keep their order and stay below the limit" : "are refused before anything is made"}`, async () => {
    let items = 0;
    const sources = frames.map((length, index) => ({ name: `${index}.mov`, frames: length, id: `source-${index + 1}` }));
    const fake = createFakePremiere({ sources, onItems: (some) => { items += some; } });
    const [long, short] = frames.map((length) => spreadCuts(count, 0, length));
    const cuts = long.map((one, index) => (index % 2 ? { ...short[index], media_id: "source-2" } : one));
    const handle = handlersFor(fake);
    if (!fits) {
      const error = await failure(handle("build", fixedPlan({ cuts }), () => {}));
      assert.deepEqual([error.code, error.details.changed, fake.sequences.length], ["too_many_clips", false, 0]);
      return;
    }
    const result = await handle("build", fixedPlan({ cuts }), () => {});
    await handle("read_sequence", { id: result.sequence_id });
    for (const kind of ["video", "audio"]) assert.deepEqual(placed(fake.sequences[0], kind), rowsOf(cuts));
    assert.ok(items <= result.estimated_clips && result.estimated_clips <= LIMIT, `${items}, estimated ${result.estimated_clips}`);
  });
}
