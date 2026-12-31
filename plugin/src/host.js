// Reading from Premiere. Only calls that Adobe's reference lists for 25.6 are used (docs/API確認.md).
// Times are ticks: BigInt in here, decimal strings on the wire. Seconds as floating point are never used.
"use strict";

const { StepError } = require("./errors.js");

const XMP_ONE_ITEM = 256 * 1024;
const XMP_ONE_ANSWER = 6 * 1024 * 1024;

const sameText = (a, b) => String(a).normalize("NFC") === String(b).normalize("NFC");
const idOf = (guid) => String(guid.toString());

function createHost(ppro) {
  const ticks = (time) => BigInt(time.ticks);

  async function activeProject() {
    const project = await ppro.Project.getActiveProject();
    if (!project) throw new StepError("no_project", "Premiere でプロジェクトが開かれていません。");
    return project;
  }

  /** Throws when another project has become the active one. */
  async function assertStillActive(project) {
    const now = await ppro.Project.getActiveProject();
    if (!now || idOf(now.guid) !== idOf(project.guid)) {
      throw new StepError("project_changed", "処理中に対象のプロジェクトが切り替わったため、止めました。", {
        expected_project: project.name,
        active_project: now ? now.name : null,
      });
    }
  }

  function cast(type, item) {
    try {
      return ppro[type].cast(item) || null;
    } catch (_error) {
      return null; // Not an item of this type.
    }
  }

  function itemId(item) {
    const projectItem = cast("ProjectItem", item) || item;
    return String(projectItem.getId());
  }

  /** Every piece of media in the project, in the order of the bins: [{clip, id, name, bin}] */
  async function allMedia(project) {
    const found = [];
    const folders = [{ folder: await project.getRootItem(), path: "" }];
    while (folders.length) {
      const { folder, path } = folders.shift();
      for (const item of await folder.getItems()) {
        const clip = cast("ClipProjectItem", item);
        if (clip) {
          if ((await clip.getContentType()) === ppro.Constants.ContentType.MEDIA) {
            found.push({ clip, item, id: itemId(item), name: item.name, bin: path || "/" });
          }
          continue;
        }
        const inner = cast("FolderItem", item);
        if (inner) folders.push({ folder: inner, path: `${path}/${item.name}` });
      }
    }
    return found;
  }

  /** The In/Out points of the source itself. Read only: they are compared before and after a build. */
  async function sourceMarks(clip) {
    const marks = {};
    for (const [name, type] of [["video", "VIDEO"], ["audio", "AUDIO"]]) {
      const mediaType = ppro.Constants.MediaType[type];
      try {
        marks[name] = {
          in: String((await clip.getInPoint(mediaType)).ticks),
          out: String((await clip.getOutPoint(mediaType)).ticks),
        };
      } catch (_error) {
        marks[name] = null; // The source has no video, or no audio.
      }
    }
    return marks;
  }

  /** How long the whole source is, whatever its In/Out points. */
  async function duration(clip) {
    return ticks(await (await clip.getMedia()).duration);
  }

  async function describeMedia(entry, budget) {
    const missing = {};
    const attempt = async (field, read) => {
      try {
        const value = await read();
        if (value !== undefined && value !== null && value !== "") return value;
        missing[field] = "empty";
      } catch (error) {
        missing[field] = String((error && error.message) || error);
      }
      return null;
    };
    const { clip } = entry;
    const media = await attempt("media", () => clip.getMedia());
    let xmp = await attempt("xmp", () => ppro.Metadata.getXMPMetadata(entry.item));
    if (xmp && (xmp.length > XMP_ONE_ITEM || xmp.length > budget.left)) {
      missing.xmp = "too large";
      xmp = null;
    }
    if (xmp) budget.left -= xmp.length;
    return {
      id: entry.id,
      name: entry.name,
      bin: entry.bin,
      path: await attempt("path", () => clip.getMediaFilePath()),
      offline: await attempt("offline", () => clip.isOffline()),
      reported_fps: await attempt("fps", async () => (await clip.getFootageInterpretation()).getFrameRate()),
      start_ticks: media && (await attempt("start", async () => String((await media.start).ticks))),
      duration_ticks: media && (await attempt("duration", async () => String((await media.duration).ticks))),
      source_marks: await sourceMarks(clip),
      xmp,
      missing,
    };
  }

  async function listMedia({ ids = null, offset = 0, limit = 100 } = {}) {
    const project = await activeProject();
    let entries = await allMedia(project);
    const total = entries.length;
    if (ids) entries = entries.filter((entry) => ids.includes(entry.id));
    else entries = entries.slice(offset, offset + limit);
    const budget = { left: XMP_ONE_ANSWER };
    const media = [];
    for (const entry of entries) media.push(await describeMedia(entry, budget));
    await assertStillActive(project);
    return { project: { id: idOf(project.guid), name: project.name }, total, media };
  }

  /**
   * The clips, track by track, in the order in which Premiere keeps them. That is the order of time only as long as no
   * clip was moved past another one (seen with 26.5.4). `item` is only valid until the next change.
   * `skip` says how many clips at the start of a track ("video0", "audio1") are counted but not read.
   * With `brief`, the name and the source are left out.
   */
  async function clips(sequence, { skip = new Map(), brief = false } = {}) {
    const found = [];
    const type = ppro.Constants.TrackItemType.CLIP;
    for (const kind of ["video", "audio"]) {
      const video = kind === "video";
      const count = await (video ? sequence.getVideoTrackCount() : sequence.getAudioTrackCount());
      for (let track = 0; track < count; track += 1) {
        const owner = await (video ? sequence.getVideoTrack(track) : sequence.getAudioTrack(track));
        const items = [...(await owner.getTrackItems(type, false))];
        const known = skip.get(kind + track) || 0;
        if (items.length < known) {
          throw new StepError("clips_lost",
            `配置済みのカットが ${known} 個から ${items.length} 個に減りました（${video ? "V" : "A"}${track + 1}）。`);
        }
        for (const item of items.slice(known)) {
          const source = brief ? null : await item.getProjectItem();
          found.push({
            item,
            kind,
            track,
            ...(brief ? {} : { name: await item.getName(), media_id: source ? itemId(source) : null }),
            start: ticks(await item.getStartTime()),
            end: ticks(await item.getEndTime()),
            in: ticks(await item.getInPoint()),
            out: ticks(await item.getOutPoint()),
            disabled: Boolean(await item.isDisabled()),
          });
        }
      }
    }
    return found;
  }

  const plainClip = ({ item, entry, ...clip }) => ({
    ...clip,
    start: String(clip.start),
    end: String(clip.end),
    in: String(clip.in),
    out: String(clip.out),
  });

  async function markers(sequence) {
    const owner = await ppro.Markers.getMarkers(sequence);
    return (await owner.getMarkers()).map((marker) => ({
      name: marker.getName(),
      comment: marker.getComments(),
      type: marker.getType(),
      start: String(marker.getStart().ticks),
      duration: String(marker.getDuration().ticks),
    }));
  }

  async function timecodeMode(sequence) {
    const { type } = await sequence.getSequenceVideoTimeDisplayFormat();
    const known = ppro.Constants.VideoDisplayFormatType;
    if (type === known.FPS_29_97) return "DF";
    if (type === known.FPS_29_97_NON_DROP || type === known.FPS_23_976 || type === known.FPS_25) return "NDF";
    return null; // Feet, frames, or a rate that 25.6 has no constant for.
  }

  async function describeSequence(sequence) {
    return {
      id: idOf(sequence.guid),
      name: sequence.name,
      ticks_per_frame: String(await sequence.getTimebase()),
      timecode_mode: await timecodeMode(sequence),
      zero_point: String((await sequence.getZeroPoint()).ticks),
      end: String((await sequence.getEndTime()).ticks),
      video_tracks: await sequence.getVideoTrackCount(),
      audio_tracks: await sequence.getAudioTrackCount(),
      clips: (await clips(sequence)).map(plainClip),
      markers: await markers(sequence),
    };
  }

  async function findSequence(project, { id = null, name = null }) {
    if (!id && !name) {
      const active = await project.getActiveSequence();
      if (!active) throw new StepError("no_sequence", "アクティブなシーケンスがありません。名前か ID を指定してください。");
      return active;
    }
    const matches = (await project.getSequences()).filter((sequence) =>
      id ? idOf(sequence.guid) === id : sameText(sequence.name, name));
    if (matches.length === 1) return matches[0];
    if (!matches.length) throw new StepError("sequence_not_found", `シーケンス「${id || name}」が見つかりません。`);
    throw new StepError("sequence_ambiguous", `同じ名前のシーケンスが ${matches.length} 本あります。ID で指定してください。`, {
      sequence_ids: matches.map((sequence) => idOf(sequence.guid)),
    });
  }

  async function readSequence(which = {}) {
    const project = await activeProject();
    const sequence = await findSequence(project, which);
    const described = await describeSequence(sequence);
    const used = new Set(described.clips.map((clip) => clip.media_id));
    const media = [];
    for (const entry of await allMedia(project)) {
      if (!used.has(entry.id)) continue;
      let fps = null;
      try {
        fps = (await entry.clip.getFootageInterpretation()).getFrameRate();
      } catch (_error) { /* The server shows it as not available. */ }
      media.push({ id: entry.id, name: entry.name, reported_fps: fps, source_marks: await sourceMarks(entry.clip) });
    }
    await assertStillActive(project);
    return { project: { id: idOf(project.guid), name: project.name }, sequence: described, media };
  }

  async function status() {
    const project = await ppro.Project.getActiveProject();
    if (!project) return { project: null, sequence: null };
    const sequence = await project.getActiveSequence();
    return {
      project: { id: idOf(project.guid), name: project.name },
      sequence: sequence ? { id: idOf(sequence.guid), name: sequence.name } : null,
    };
  }

  return {
    activeProject, allMedia, assertStillActive, clips, describeSequence, duration, idOf, listMedia, markers,
    plainClip, readSequence, sameText, sourceMarks, status,
  };
}

module.exports = { createHost };
