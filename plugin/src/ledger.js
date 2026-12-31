// What happened to each request_id. Kept in localStorage, so a reloaded panel still knows what it began.
"use strict";

const KEY = "uncheval.builds";
const KEEP = 50;

function createLedger(storage) {
  const running = new Set(); // Work that is alive in this copy of the panel.

  function all() {
    try {
      const records = JSON.parse(storage.getItem(KEY) || "[]");
      return Array.isArray(records) ? records : [];
    } catch (_error) {
      return [];
    }
  }

  function put(record) {
    const others = all().filter((other) => other.request_id !== record.request_id);
    storage.setItem(KEY, JSON.stringify([...others, record].slice(-KEEP)));
  }

  return {
    /** null, or the record with state "running", "interrupted", "done", "failed" or "uncertain". */
    find(requestId) {
      const record = all().find((other) => other.request_id === requestId);
      if (!record) return null;
      if (record.state === "running" && !running.has(requestId)) return { ...record, state: "interrupted" };
      return record;
    },
    /** Written before the first change, so that a crash cannot leave work nobody remembers. */
    begin(record) {
      put({ ...record, state: "running" });
      running.add(record.request_id);
    },
    update(requestId, fields) {
      const record = all().find((other) => other.request_id === requestId);
      if (record) put({ ...record, ...fields });
    },
    /** If it cannot be written, the record stays as "running" and is read as "interrupted" from then on. */
    finish(requestId, state, outcome) {
      try {
        this.update(requestId, { state, outcome });
      } finally {
        running.delete(requestId);
      }
    },
    /** Nothing was changed, so the same request_id may be used again. */
    forget(requestId) {
      try {
        storage.setItem(KEY, JSON.stringify(all().filter((other) => other.request_id !== requestId)));
      } finally {
        running.delete(requestId);
      }
    },
    get busyWith() {
      return running.size ? [...running][0] : null;
    },
  };
}

module.exports = { createLedger };
