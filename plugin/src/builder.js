// Puts a cut list on a new sequence.
//
// Order of work, and why:
//  * createSequenceFromMedia starts with the whole source on the timeline, so that clip is removed first.
//  * Cuts go in from first to last. An overwrite puts down the whole source, which may be hours long, and wipes
//    out everything after its start. At that moment nothing is there yet: finished cuts all end before it.
//  * The source's own In/Out points are never set. Each placed clip is trimmed on the timeline instead.
//    Setting a clip's In point moves its start on some versions and not on others, so the distance to move
//    back is worked out from the position that is read back, not assumed.
//  * Premiere can answer "true" without having done anything. Every step is read back before the next one, and
//    a step that did not take effect stops the build. Nothing else is tried in its place.
"use strict";

const { StepError } = require("./errors.js");

// Audio can only be cut between samples, so it may lie up to one sample (at 32 kHz) beside the video frame.
const AUDIO_SLACK = 254016000000n / 32000n;

const plural = (list) => list.map((clip) => `${clip.kind === "video" ? "V" : "A"}${clip.track + 1}`).join(",");

function createBuilder(ppro, host, ledger, options = {}) {
  const sleep = options.sleep || ((ms) => new Promise((resolve) => setTimeout(resolve, ms)));
  const tries = options.tries || 20;
  const pause = options.pause || 100;

  const time = (ticks) => ppro.TickTime.createWithTicks(String(ticks));
  const near = (clip, a, b) => {
    const gap = a > b ? a - b : b - a;
    return clip.kind === "video" ? gap === 0n : gap <= AUDIO_SLACK;
  };
  const inOrder = (clips) => [...clips].sort((a, b) =>
    a.kind.localeCompare(b.kind) || a.track - b.track || (a.start < b.start ? -1 : Number(a.start > b.start)));
  /** The same clips in the same places. Audio may differ by the one sample that a cut beside it can take. */
  const sameClips = (before, after) => before.length === after.length && inOrder(before).every((clip, index) => {
    const other = inOrder(after)[index];
    return ["kind", "track", "media_id", "disabled"].every((key) => clip[key] === other[key])
      && ["start", "end", "in", "out"].every((key) => near(clip, clip[key], other[key]));
  });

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

  /** Read until `check` returns no problem. Only reads are repeated, never the change itself. */
  async function settle(run, label, check) {
    let problem;
    for (let attempt = 0; attempt < tries; attempt += 1) {
      if (attempt) await sleep(pause);
      try {
        const clips = await host.clips(run.sequence);
        problem = check(clips);
        if (!problem) return clips;
      } catch (error) {
        problem = `読み戻せません: ${(error && error.message) || error}`;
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

  async function placeCut(run, cut) {
    const label = `カット ${cut.index + 1}`;
    const [start, end, sourceIn, sourceOut] = [cut.start, cut.end, cut.in, cut.out].map(BigInt);
    const step = async (name) => {
      run.step = `${label}: ${name}`;
      run.progress(run.step);
    };
    const isNew = (clip) => (clip.kind === "video" ? clip.start >= start : clip.start + AUDIO_SLACK >= start);
    const finished = await host.clips(run.sequence);

    /** Finished cuts must be exactly as they were, and there must be one new clip on V1 and one per audio track. */
    const layoutProblem = (clips) => {
      if (!sameClips(finished, clips.filter((clip) => !isNew(clip)))) return "配置済みのカットが変わりました。";
      const fresh = clips.filter(isNew);
      const video = fresh.filter((clip) => clip.kind === "video");
      if (video.length !== 1 || video[0].track !== 0) return `V1 に映像が 1 つだけ入るはずでした（実際: ${plural(fresh) || "なし"}）。`;
      const tracks = fresh.filter((clip) => clip.kind === "audio").map((clip) => clip.track);
      if (new Set(tracks).size !== tracks.length) return "同じ音声トラックに 2 つ以上入りました。";
      if (fresh.some((clip) => clip.media_id !== cut.media_id)) return "違う素材が入りました。";
      return null;
    };
    const settleNew = async (name, wrong) =>
      (await settle(run, `${label}: ${name}`, (clips) => {
        const layout = layoutProblem(clips);
        if (layout) return layout;
        const bad = clips.filter(isNew).filter(wrong);
        return bad.length ? `${plural(bad)}: ${JSON.stringify(bad.map(host.plainClip))}` : null;
      })).filter(isNew);

    const adjust = async (name, clips, needs, makeAction, wrong) => {
      const targets = clips.filter(needs);
      if (!targets.length) return clips;
      await step(name);
      await change(run, `${label}: ${name}`, (add) => targets.forEach((clip) => add(makeAction(clip))));
      return settleNew(name, wrong);
    };

    await step("素材を置く");
    const media = run.media.get(cut.media_id);
    const editor = ppro.SequenceEditor.getEditor(run.sequence);
    await change(run, `${label}: 素材を置く`, (add) =>
      add(editor.createOverwriteItemAction(media.item, time(start), 0, 0)));
    let clips = await settleNew("素材を置く", () => false);

    checkAudio(run, label, cut.media_id, clips);

    // Only when the source's own In point lies behind the wanted one: make room, or extending the head to the left
    // would run into the cut before.
    const room = new Map(clips.map((clip) => [clip.kind + clip.track, clip.in > sourceIn ? clip.in - sourceIn : 0n]));
    const before = new Map(clips.map((clip) => [clip.kind + clip.track, clip.start]));
    clips = await adjust("位置を空ける", clips,
      (clip) => clip.in > sourceIn && !near(clip, clip.in, sourceIn),
      (clip) => clip.item.createMoveAction(time(clip.in - sourceIn)),
      (clip) => clip.in > sourceIn && !near(clip, clip.in, sourceIn)
        && !near(clip, clip.start, before.get(clip.kind + clip.track) + room.get(clip.kind + clip.track)));

    // In must stay before Out at every moment, so Out goes first when In would pass the present Out.
    const setOut = (list, needs) => adjust("アウト点", list, needs,
      (clip) => clip.item.createSetOutPointAction(time(sourceOut)),
      (clip) => needs(clip));
    clips = await setOut(clips, (clip) => clip.out <= sourceIn);
    clips = await adjust("イン点", clips,
      (clip) => !near(clip, clip.in, sourceIn),
      (clip) => clip.item.createSetInPointAction(time(sourceIn)),
      (clip) => !near(clip, clip.in, sourceIn));
    clips = await setOut(clips, (clip) => !near(clip, clip.out, sourceOut));

    const misplaced = (clip) => !near(clip, clip.start, start);
    clips = await adjust("位置を合わせる", clips, misplaced,
      (clip) => clip.item.createMoveAction(time(start - clip.start)), misplaced);

    if (cut.disabled) {
      clips = await adjust("無効にする", clips,
        (clip) => !clip.disabled,
        (clip) => clip.item.createSetDisabledAction(true),
        (clip) => !clip.disabled);
    }

    await step("確認");
    await settleNew("確認", (clip) => !near(clip, clip.start, start) || !near(clip, clip.end, end)
      || !near(clip, clip.in, sourceIn) || !near(clip, clip.out, sourceOut) || clip.disabled !== cut.disabled);
    run.completed.push(cut.index);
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

  /** What is in the project now, for the person who has to clean up. */
  async function remains(run) {
    const left = { sequence: null, completed_cuts: run.completed, step: run.step, contents: null };
    if (!run.sequence) return left;
    try {
      left.sequence = { id: host.idOf(run.sequence.guid), name: run.sequence.name };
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
        const marksBefore = JSON.stringify(await marksOf(run));
        await createSequence(run, plan);
        run.step = "最初のクリップを外す";
        const first = await clearFirstClips(run);
        if (first.length) checkAudio(run, "最初のクリップ", plan.cuts[0].media_id, first);
        for (const cut of plan.cuts) await placeCut(run, cut);
        await addMarkers(run, plan.cuts);
        run.step = "素材の In/Out 点の確認";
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
