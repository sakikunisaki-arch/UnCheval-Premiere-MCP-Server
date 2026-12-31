// Puts a cut list on a new sequence.
//
// Order of work, and why:
//  * createSequenceFromMedia starts with the whole source on the timeline, so that clip is removed first.
//  * Premiere can crash when it has to hand over every clip again after every change (docs/API確認.md). So the cuts
//    are worked on together: put down all, set all In points, move all, and so on, with one reading after each step.
//    As long as all cuts fit into one batch (see below), the number of clips handed over grows with the number of cuts,
//    and not with its square. Every further batch gets the finished cuts handed over again. So with many cuts from
//    late in long sources it grows much faster. It is estimated before anything is made, and too many are refused.
//  * Every cut is first put down in a slot of its own, behind the place where the finished program will end. The slot
//    is wide enough for all that happens to the clip there. Then the clips move forward into empty space. So no clip
//    ever comes to lie on another one, in whatever order Premiere carries out the actions of one transaction.
//  * The slots are in the order of the finished program, and no clip ever moves past another one. Premiere 26.5.4 keeps
//    its list of the clips as it was when they were put down. After a change of places the list is not in the order of
//    time any more, and Premiere tells a wrong end of the sequence, also after saving and reopening.
//  * An overwrite puts down the whole source, which may be hours long, and wipes out everything under it. The slots are
//    filled from first to last, so each clip takes away the surplus of the ones before it. Where a clip is too short
//    for that, its slot is moved back until nothing of a longer one can be left over behind it.
//  * A sequence cannot be longer than 24 hours. If the slots need too much room, there is more than one batch.
//  * The source's own In/Out points are never set. Each placed clip is trimmed on the timeline instead.
//    Setting a clip's In point moves its start on some versions and not on others, so the distance to move
//    is worked out from the position that is read back, not assumed.
//  * Premiere can answer "true" without having done anything. Every step is read back before the next one, and
//    a step that did not take effect stops the build. Nothing else is tried in its place.
//  * Finished batches are counted, but not read again. The server compares everything once at the end, after a moment
//    of rest.
"use strict";

const { StepError } = require("./errors.js");

// Audio can only be cut between samples, so it may lie up to one sample (at 32 kHz) beside the video frame.
const AUDIO_SLACK = 254016000000n / 32000n;

const SECOND = 254016000000n;
// How much of the timeline the slots of one batch may take. Users report that Premiere stops at 24 hours.
const ROOM = 8n * 3600n * SECOND;

// How many clips Premiere may have to hand over for one build. Provisional: 26.5.4 crashed at about 41,500 and 61,500,
// and did not at about 1,000 (docs/実機確認結果.md). Nothing in between has been tried.
const LIMIT = 10000;
// Clips that one cut brings: the picture and one of sound, as a stereo source does. How many a source really brings is
// only known once it is on a sequence; no call of the API tells it before.
const CLIPS_PER_CUT = 2;

const ENDLESS = 1n << 80n; // Longer than any source.

const MOVE = "位置を合わせる";

const lane = (clip) => clip.kind + clip.track;
const trackName = (clip) => `${clip.kind === "video" ? "V" : "A"}${clip.track + 1}`;
const plural = (list) => list.map(trackName).join(",");
const inTime = (a, b) => (a.start < b.start ? -1 : Number(a.start > b.start));
const numberOf = (entry) => `カット ${entry.cut.index + 1}`;

function createBuilder(ppro, host, ledger, options = {}) {
  const sleep = options.sleep || ((ms) => new Promise((resolve) => setTimeout(resolve, ms)));
  const tries = options.tries || 20;
  const pause = options.pause || 100;
  const quiet = options.quiet || 500;
  const roomOfBatch = options.room || ROOM;
  const limit = options.limit || LIMIT;

  const time = (ticks) => ppro.TickTime.createWithTicks(String(ticks));
  const near = (clip, a, b) => {
    const gap = a > b ? a - b : b - a;
    return clip.kind === "video" ? gap === 0n : gap <= AUDIO_SLACK;
  };

  /** One undo step. Actions are created inside the lock, which 26.3 and later insist on. */
  async function change(run, label, addActions) {
    await host.assertStillActive(run.project);
    let result;
    let failure = null;
    run.project.lockedAccess(() => {
      try {
        result = run.project.executeTransaction((compound) => {
          addActions((action) => {
            if (!action || compound.addAction(action) === false) {
              throw new StepError("action_refused", `Premiere が操作を受け付けませんでした（${label}）。`);
            }
          });
        }, `UnCheval: ${label}`);
      } catch (error) {
        failure = error;
      }
    });
    if (failure) {
      if (failure instanceof StepError) throw failure;
      throw new StepError("action_failed", `${label}: ${(failure && failure.message) || failure}`);
    }
    if (result === false) throw new StepError("action_failed", `Premiere が操作に失敗しました（${label}）。`);
  }

  /** Read what is new since the last finished batch, until `check` returns no problem. Only reads are repeated. */
  async function settle(run, label, check, brief = false) {
    let problem;
    for (let attempt = 0; attempt < tries; attempt += 1) {
      if (attempt) await sleep(pause);
      try {
        const clips = await host.clips(run.sequence, { skip: run.finished, brief });
        problem = check(clips);
        if (!problem) return clips;
      } catch (error) {
        problem = error instanceof StepError ? error.message : `読み戻せません: ${(error && error.message) || error}`;
      }
    }
    throw new StepError("not_applied", `Premiere は成功と答えましたが、結果が違います（${label}）。${problem}`);
  }

  async function clearFirstClips(run) {
    const first = await host.clips(run.sequence);
    if (first.length) {
      await host.assertStillActive(run.project);
      const editor = ppro.SequenceEditor.getEditor(run.sequence);
      let failure = null;
      let removed;
      run.project.lockedAccess(() => {
        try {
          // The selection may only be used inside this callback.
          ppro.TrackItemSelection.createEmptySelection((selection) => {
            for (const clip of first) selection.addItem(clip.item, false);
            removed = run.project.executeTransaction((compound) => {
              compound.addAction(
                editor.createRemoveItemsAction(selection, false, ppro.Constants.MediaType.VIDEO, false));
            }, "UnCheval: 最初のクリップを外す");
          });
        } catch (error) {
          failure = error;
        }
      });
      if (failure || removed === false) {
        throw new StepError("action_failed", `最初のクリップを外せませんでした。${(failure && failure.message) || ""}`);
      }
    }
    await settle(run, "最初のクリップを外す", (clips) => (clips.length ? `${plural(clips)} に残っています。` : null));
    return first;
  }

  /** The first few clips that are not as they should be, and what was read of the first one. */
  function describeWrong(clips) {
    const names = clips.slice(0, 3).map((clip) => `${numberOf(clip.entry)} の ${trackName(clip)}`).join("、");
    const others = clips.length > 3 ? ` ほか ${clips.length - 3} 個` : "";
    return `${names}${others}: ${JSON.stringify(host.plainClip(clips[0]))}`;
  }

  /** A source brings the same number of audio clips every time, and at least one if the file says it has audio. */
  function checkAudio(run, label, mediaId, clips) {
    const count = clips.filter((clip) => clip.kind === "audio").length;
    if (!count && run.withAudio.has(mediaId)) {
      throw new StepError("audio_missing", `${label}: 素材に音声の情報があるのに、音声クリップが 0 本でした。`);
    }
    const expected = run.audioCount.get(mediaId);
    if (expected !== undefined && expected !== count) {
      throw new StepError("audio_missing", `${label}: 音声が ${expected} 本入るはずが、${count} 本でした。`);
    }
    run.audioCount.set(mediaId, count);
  }

  /**
   * Give every cut its slot, in the order of the cuts. A source is put down from its In point to its Out point, or as a
   * whole if it has none.
   *  * A cut that begins behind the In point needs the room from there to the end of the cut. The surplus behind it is
   *    taken away by the next clip, if that one reaches at least as far.
   *  * A cut that begins before the In point makes the clip grow to the left, or to the right on versions that keep its
   *    start. It gets the room for both, and nothing of the clip ever leaves the slot. The surplus of an earlier clip
   *    must not lie where it grows, so its slot begins behind all of that.
   */
  function makeBatches(run, cuts) {
    const whole = (ticks) => ((ticks + run.frame - 1n) / run.frame) * run.frame;
    const larger = (a, b) => (a > b ? a : b);
    const batches = [];
    let free = 0n; // Where the last slot of the batch ends, counted from the start of its first one.
    let covered = 0n; // How far anything that was put down reaches. No clip reaches less far than the ones before it.
    for (const cut of cuts) {
      const [start, end, from, to] = [cut.start, cut.end, cut.in, cut.out].map(BigInt);
      const { firstIn, lastIn, firstOut, lastOut } = run.media.get(cut.media_id).section;
      const grows = from < lastIn;
      const before = grows ? whole(lastIn - from + SECOND) : 0n;
      const left = from < firstIn ? from : firstIn;
      const right = grows ? larger(lastOut, to) : to;
      const size = before + whole(right - left + SECOND);
      // What this clip takes away for certain, if picture and sound have points of their own. A second to spare, because
      // the sound of a source can be longer than its picture.
      const wipes = grows ? 0n : larger(firstOut - lastIn, 0n);
      let slot = larger(free, whole(covered + SECOND - wipes));
      if (!batches.length || slot + size > roomOfBatch) {
        batches.push([]);
        slot = 0n;
      }
      batches[batches.length - 1].push({ cut, start, end, in: from, out: to, slot, at: slot + before, slotEnd: slot + size });
      free = slot + size;
      covered = slot + before + lastOut - firstIn;
    }
    for (const batch of batches) {
      const base = batch[batch.length - 1].end; // The finished program ends here.
      for (const entry of batch) for (const place of ["slot", "at", "slotEnd"]) entry[place] += base;
    }
    return batches;
  }

  /**
   * How many clips Premiere has to hand over for these batches, if every step takes effect at once. Each reading brings
   * all clips on the sequence, also those of finished batches (see placeBatch for the steps).
   */
  function estimate(run, batches) {
    let present = 0;
    let total = CLIPS_PER_CUT; // The first clip, which is removed.
    for (const batch of batches) {
      present += batch.length * CLIPS_PER_CUT;
      let readings = 4; // Put down, In points, Out points, moved.
      if (batch.some((entry) => entry.cut.disabled)) readings += 1;
      if (batch.some((entry) => run.media.get(entry.cut.media_id).section.firstOut <= entry.in)) readings += 1; // Out first.
      total += readings * present;
    }
    return total + present; // The server reads everything once more.
  }

  /** The batches for this plan and what they will cost. Too much is refused here, before anything has been made. */
  function planWork(run, cuts) {
    const batches = makeBatches(run, cuts);
    const work = { estimated_clips: estimate(run, batches), limit, batches: batches.length };
    if (work.estimated_clips <= limit) return { batches, work };
    let fit = cuts.length - 1;
    while (fit > 1 && estimate(run, makeBatches(run, cuts.slice(0, fit))) > limit) fit -= 1;
    throw new StepError("too_many_clips",
      `Premiere から受け取るクリップが約 ${work.estimated_clips} 個になる見込みで、上限の ${limit} 個を超えるため、`
      + "始めませんでした（多すぎると Premiere が異常終了することがあります）。カットを分けて、別々のシーケンスとして"
      + `頼んでください。前から ${fit} カットまでなら作れます。`, { ...work, cuts_that_fit: fit });
  }

  /** Which clip belongs to which cut, right after they were put down. Returns what is wrong, or null. */
  function matchPlaced(batch, clips) {
    const taken = new Set();
    for (const clip of clips) {
      const entry = batch.find((one) => near(clip, clip.start, one.at));
      if (!entry) return `どのカットでもないクリップが ${trackName(clip)} にあります: ${JSON.stringify(host.plainClip(clip))}`;
      if (clip.kind === "video" && clip.track !== 0) return `${numberOf(entry)} の映像が ${trackName(clip)} に入りました。`;
      if (clip.media_id !== entry.cut.media_id) return `${numberOf(entry)} の ${trackName(clip)} に、違う素材が入りました。`;
      const place = `${lane(clip)}/${entry.cut.index}`;
      if (taken.has(place)) return `${numberOf(entry)} が ${trackName(clip)} に 2 つ以上入りました。`;
      taken.add(place);
      clip.entry = entry;
    }
    const lost = batch.find((entry) => !taken.has(`video0/${entry.cut.index}`));
    return lost ? `${numberOf(lost)} の映像が V1 に入っていません。` : null;
  }

  const byLane = (clips) => {
    const lanes = new Map();
    for (const clip of [...clips].sort(inTime)) lanes.set(lane(clip), [...(lanes.get(lane(clip)) || []), clip]);
    return lanes;
  };

  async function placeBatch(run, batch) {
    const numbers = batch.map((entry) => entry.cut.index + 1).sort((a, b) => a - b);
    const [first, last] = [numbers[0], numbers[numbers.length - 1]];
    const label = first === last ? `カット ${first}` : `カット ${first}〜${last}`;
    const step = (name) => {
      run.step = name;
      run.progress(name);
    };
    run.staged = true;
    for (const entry of batch) {
      step(`${numberOf(entry)}: 素材を置く`);
      const editor = ppro.SequenceEditor.getEditor(run.sequence);
      const { item } = run.media.get(entry.cut.media_id);
      await change(run, run.step, (add) => add(editor.createOverwriteItemAction(item, time(entry.at), 0, 0)));
    }
    step(`${label}: 置いた結果の確認`);
    let clips = await settle(run, run.step, (found) => matchPlaced(batch, found));
    for (const entry of batch) {
      checkAudio(run, numberOf(entry), entry.cut.media_id, clips.filter((clip) => clip.entry === entry));
    }

    // Wherever the In point moves the clip, it has to stay in its slot.
    const cramped = clips.filter((clip) => {
      const { slot, slotEnd, in: from, out: to } = clip.entry;
      const grows = from < clip.in; // To the left, or to the right if the start stays where it is.
      const left = grows ? clip.start - (clip.in - from) : clip.start;
      const right = clip.start + (grows ? (clip.out > to ? clip.out : to) - from : to - clip.in);
      return left < slot - AUDIO_SLACK || right > slotEnd + AUDIO_SLACK;
    });
    if (cramped.length) {
      throw new StepError("no_room", `素材が予想と違う所から置かれたため、止めました（${label}）。${describeWrong(cramped)}`);
    }

    // Which clip belongs to which cut: in their slots the clips of a track keep their order. Once they have moved, the
    // place itself tells.
    const order = new Map([...byLane(clips)].map(([key, list]) => [key, list.map((clip) => clip.entry)]));
    let moved = false;
    const matchAgain = (found) => {
      const lanes = byLane(found);
      for (const key of new Set([...order.keys(), ...lanes.keys()])) {
        const [entries, here] = [order.get(key) || [], lanes.get(key) || []];
        const name = `${key.startsWith("video") ? "V" : "A"}${Number(key.slice(5)) + 1}`;
        if (entries.length !== here.length) {
          return `${name} のクリップが ${entries.length} 個から ${here.length} 個に変わりました。`;
        }
        for (const [index, entry] of entries.entries()) {
          const clip = moved ? here.find((one) => near(one, one.start, entry.start)) : here[index];
          if (!clip) return `${numberOf(entry)} の ${name} が、決めた位置にありません。`;
          clip.entry = entry;
        }
      }
      return null;
    };
    const read = (wrong) => settle(run, run.step, (found) => {
      const problem = matchAgain(found);
      const bad = problem ? [] : found.filter(wrong);
      return problem || (bad.length ? describeWrong(bad) : null);
    }, true);
    const adjust = async (name, wrong, makeAction) => {
      const targets = clips.filter(wrong).sort((a, b) => a.entry.cut.index - b.entry.cut.index); // Picture and sound together.
      if (!targets.length) return;
      step(`${label}: ${name}`);
      await change(run, run.step, (add) => targets.forEach((clip) => add(makeAction(clip))));
      moved = moved || name === MOVE;
      clips = await read(wrong);
    };

    // In must stay before Out at every moment, so Out goes first when In would pass the present Out.
    const setOut = (clip) => clip.item.createSetOutPointAction(time(clip.entry.out));
    await adjust("アウト点を先に延ばす", (clip) => clip.out <= clip.entry.in, setOut);
    await adjust("イン点", (clip) => !near(clip, clip.in, clip.entry.in),
      (clip) => clip.item.createSetInPointAction(time(clip.entry.in)));
    await adjust("アウト点", (clip) => !near(clip, clip.out, clip.entry.out), setOut);
    await adjust(MOVE, (clip) => !near(clip, clip.start, clip.entry.start),
      (clip) => clip.item.createMoveAction(time(clip.entry.start - clip.start)));
    await adjust("無効にする", (clip) => clip.entry.cut.disabled && !clip.disabled,
      (clip) => clip.item.createSetDisabledAction(true));

    // Nothing has changed since the last reading, so it is only repeated if something in it was not right yet.
    const unfinished = (clip) => !near(clip, clip.start, clip.entry.start) || !near(clip, clip.end, clip.entry.end)
      || !near(clip, clip.in, clip.entry.in) || !near(clip, clip.out, clip.entry.out)
      || clip.disabled !== clip.entry.cut.disabled;
    if (clips.some(unfinished)) {
      step(`${label}: 確認`);
      clips = await read(unfinished);
    }
    for (const [key, entries] of order) run.finished.set(key, (run.finished.get(key) || 0) + entries.length);
    run.completed.push(...numbers.map((number) => number - 1));
    run.staged = false;
  }

  async function addMarkers(run, cuts) {
    const wanted = cuts.filter((cut) => cut.marker);
    if (!wanted.length) return;
    run.step = "マーカー";
    run.progress(run.step);
    const owner = await ppro.Markers.getMarkers(run.sequence);
    await change(run, "マーカー", (add) => wanted.forEach((cut) => add(owner.createAddMarkerAction(
      cut.marker.name, ppro.Marker.MARKER_TYPE_COMMENT, time(cut.start), ppro.TickTime.TIME_ZERO, cut.marker.comment))));
    let missing = wanted;
    for (let attempt = 0; attempt < tries && missing.length; attempt += 1) {
      if (attempt) await sleep(pause);
      const present = await host.markers(run.sequence);
      missing = wanted.filter((cut) => !present.some((marker) => marker.start === cut.start
        && host.sameText(marker.name, cut.marker.name) && host.sameText(marker.comment, cut.marker.comment)));
    }
    if (missing.length) {
      throw new StepError("not_applied", `カット ${missing.map((cut) => cut.index + 1).join(", ")} のマーカーが入っていません。`);
    }
  }

  async function marksOf(run) {
    const marks = {};
    for (const [id, entry] of run.media) marks[id] = await host.sourceMarks(entry.clip);
    return marks;
  }

  /**
   * The section of each source that will be put down: from its In point to its Out point, or all of it. Picture and sound
   * can have points of their own, so there is a first and a last one. The length is not needed for a single source
   * without points.
   */
  async function measure(run, marks) {
    for (const [id, entry] of run.media) {
      const known = Object.values(marks[id]).filter(Boolean);
      // Premiere 26.5.4 answers with a large negative time when there is no In or Out point.
      const without = known.length > 0 && known.every((mark) => BigInt(mark.in) < 0n && BigInt(mark.out) < 0n);
      let length = null;
      if (!without || run.media.size > 1) {
        try {
          length = await host.duration(entry.clip);
        } catch (error) {
          throw new StepError("no_duration",
            `素材「${entry.name}」の長さを読めないため、始めませんでした。${(error && error.message) || error}`);
        }
      }
      if (without) {
        // The length of a single source does not matter: every clip reaches equally far. No cut is behind its end.
        const end = length === null ? ENDLESS : length;
        entry.section = { firstIn: 0n, lastIn: 0n, firstOut: end, lastOut: end };
        continue;
      }
      // A point that is not set stands for that end of the source. If none can be read, they may be anywhere.
      const ins = known.length ? known.map((mark) => (BigInt(mark.in) < 0n ? 0n : BigInt(mark.in))) : [0n, length];
      const outs = known.length ? known.map((mark) => (BigInt(mark.out) < 0n ? length : BigInt(mark.out))) : [0n, length];
      const [first, last] = [(list) => list.reduce((a, b) => (b < a ? b : a)), (list) => list.reduce((a, b) => (b > a ? b : a))];
      entry.section = { firstIn: first(ins), lastIn: last(ins), firstOut: first(outs), lastOut: last(outs) };
    }
  }

  /** What is in the project now, for the person who has to clean up. */
  async function remains(run) {
    const left = { sequence: null, completed_cuts: run.completed, step: run.step, contents: null };
    if (!run.sequence) return left;
    if (run.staged) left.note = "作業の途中で止まったため、カットが仮の位置（後ろの方）に残っていることがあります。";
    try {
      left.sequence = { id: host.idOf(run.sequence.guid), name: run.sequence.name };
      await sleep(quiet);
      left.contents = await host.describeSequence(run.sequence);
    } catch (error) {
      left.contents_error = String((error && error.message) || error);
    }
    return left;
  }

  async function prepare(plan, progress) {
    const project = await host.activeProject();
    if (plan.project_id && plan.project_id !== host.idOf(project.guid)) {
      throw new StepError("project_changed", "素材の一覧を取ったときと、開いているプロジェクトが違います。", {
        active_project: project.name,
      });
    }
    const sequences = await project.getSequences();
    const twin = sequences.find((sequence) => host.sameText(sequence.name, plan.name));
    if (twin) {
      throw new StepError("sequence_exists", `同じ名前のシーケンス「${plan.name}」がすでにあるため、作りませんでした。`, {
        sequence_id: host.idOf(twin.guid),
      });
    }
    const wanted = new Set(plan.cuts.map((cut) => cut.media_id));
    const media = new Map();
    for (const entry of await host.allMedia(project)) if (wanted.has(entry.id)) media.set(entry.id, entry);
    const unknown = [...wanted].filter((id) => !media.has(id));
    if (unknown.length) {
      throw new StepError("media_not_found", "指定された素材がプロジェクトにありません。", { media_ids: unknown });
    }
    return {
      project, media, progress,
      sequence: null, known: new Set(sequences.map((sequence) => host.idOf(sequence.guid))),
      unsure: false, // True while Premiere may have made a sequence that is not in `sequence`.
      withAudio: new Set(plan.with_audio || []), audioCount: new Map(), completed: [], step: "準備",
      frame: BigInt(plan.ticks_per_frame),
      finished: new Map(), // How many clips of finished batches there are on each track.
      staged: false, // True while clips are not at their final place.
    };
  }

  /**
   * The new sequence in the project: it can be there although the call failed, and it can turn up late.
   * Only the name tells that it is ours. A new sequence of another name may be somebody else's, so it is not returned.
   * null only if the project could be read and nothing new is in it. If that is not certain, this throws.
   */
  async function lookForNew(run, name) {
    let problem;
    for (let attempt = 0; attempt < tries; attempt += 1) {
      if (attempt) await sleep(pause);
      problem = null;
      try {
        const all = await run.project.getSequences();
        const fresh = all.filter((sequence) => !run.known.has(host.idOf(sequence.guid)));
        const ours = fresh.find((sequence) => host.sameText(sequence.name, name));
        if (ours) return ours;
        if (fresh.length) {
          problem = `名前の違う新しいシーケンス「${fresh[0].name}」がありますが、この依頼で作られたものかどうか分かりません。`;
          continue;
        }
        // The list of a project that is closed or being switched may simply be empty.
        await host.assertStillActive(run.project);
        const present = new Set(all.map((sequence) => host.idOf(sequence.guid)));
        if ([...run.known].some((id) => !present.has(id))) problem = "前からあるシーケンスが一覧にありません。";
      } catch (error) {
        problem = String((error && error.message) || error);
      }
    }
    if (problem) throw new Error(problem);
    return null;
  }

  async function createSequence(run, plan) {
    run.step = "シーケンスを作る";
    run.progress(run.step);
    await host.assertStillActive(run.project);
    let failure = null;
    let made = null;
    const source = run.media.get(plan.cuts[0].media_id).clip;
    run.unsure = true; // From here on something may have been made, whatever Premiere answers.
    try {
      made = await run.project.createSequenceFromMedia(plan.name, [source]);
    } catch (error) {
      failure = error;
    }
    const existing = Boolean(made) && run.known.has(host.idOf(made.guid));
    const reason = existing ? "Premiere が、新しいシーケンスではなく既存のシーケンスを返しました。"
      : String((failure && failure.message) || failure || "");
    if (made && !existing) {
      run.sequence = made;
    } else {
      try {
        run.sequence = await lookForNew(run, plan.name);
      } catch (error) {
        throw new StepError("creation_unknown",
          `シーケンスを作る操作の後、できたかどうかを確認できませんでした。${reason} / ${error.message}`);
      }
      // Nothing new is there. After an answer that names an existing sequence, it is still open what was done.
      run.unsure = existing;
    }
    if (run.sequence) {
      ledger.update(plan.request_id, { sequence_id: host.idOf(run.sequence.guid), sequence_name: run.sequence.name });
    }
    if (existing) throw new StepError("not_applied", reason);
    if (!made) throw new StepError("action_failed", `シーケンスを作れませんでした。${reason}`);
    if (!host.sameText(made.name, plan.name)) {
      throw new StepError("not_applied", `シーケンスの名前が「${made.name}」になりました。`);
    }
    const timebase = String(await made.getTimebase());
    if (timebase !== plan.ticks_per_frame) {
      throw new StepError("wrong_frame_rate", "できたシーケンスのフレームレートが素材と違います。", {
        expected_ticks_per_frame: plan.ticks_per_frame, actual_ticks_per_frame: timebase,
      });
    }
  }

  return {
    async build(plan, progress = () => {}) {
      const known = ledger.find(plan.request_id);
      if (known) {
        throw new StepError("request_id_used", "この request_id はすでに使われています。", { record: known });
      }
      if (ledger.busyWith) {
        throw new StepError("busy", "別の配置を処理しています。", { request_id: ledger.busyWith, changed: false });
      }
      try {
        ledger.begin({ request_id: plan.request_id, fingerprint: plan.fingerprint, sequence_name: plan.name });
      } catch (error) {
        // Without a record, a repeated request could build twice.
        throw new StepError("cannot_record", `処理の記録を保存できないため、始めませんでした。${error}`, { changed: false });
      }
      let run = null;
      try {
        run = await prepare(plan, progress);
        const marks = await marksOf(run);
        const marksBefore = JSON.stringify(marks);
        await measure(run, marks);
        const { batches, work } = planWork(run, plan.cuts);
        await createSequence(run, plan);
        run.step = "最初のクリップを外す";
        const first = await clearFirstClips(run);
        if (first.length) checkAudio(run, "最初のクリップ", plan.cuts[0].media_id, first);
        for (const batch of batches) await placeBatch(run, batch);
        await addMarkers(run, plan.cuts);
        run.step = "素材の In/Out 点の確認";
        await sleep(quiet); // From here on everything is read, here and by the server.
        await host.assertStillActive(run.project);
        if (JSON.stringify(await marksOf(run)) !== marksBefore) {
          throw new StepError("source_marks_changed", "元素材の In/Out 点が、処理の前と変わっています。");
        }
        const result = {
          project_id: host.idOf(run.project.guid),
          sequence_id: host.idOf(run.sequence.guid),
          sequence_name: run.sequence.name,
          completed_cuts: run.completed,
          first_clips_removed: first.length,
          source_marks_unchanged: true,
          ...work,
        };
        ledger.finish(plan.request_id, "done", result);
        return result;
      } catch (error) {
        const failure = error instanceof StepError
          ? error : new StepError("unexpected", String((error && error.message) || error));
        const record = (write) => {
          // The answer matters more. A record that could not be written is still never built again.
          try { write(); } catch (_error) { /* See ledger.finish. */ }
        };
        const reason = { code: failure.code, message: failure.message };
        if (run && run.sequence) {
          const left = await remains(run);
          // The contents can be read again at any time, so only the summary is stored.
          record(() => ledger.finish(plan.request_id, "failed", { ...reason, remains: { ...left, contents: null } }));
          failure.details = { ...failure.details, changed: true, remains: left };
        } else if (run && run.unsure) {
          record(() => ledger.finish(plan.request_id, "uncertain", reason));
          failure.details = { ...failure.details, uncertain: true };
        } else {
          record(() => ledger.forget(plan.request_id));
          failure.details = { ...failure.details, changed: false };
        }
        throw failure;
      }
    },
  };
}

module.exports = { AUDIO_SLACK, createBuilder };
