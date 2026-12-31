// The requests the server can make.
"use strict";

const { createBuilder } = require("./builder.js");
const { StepError } = require("./errors.js");
const { createHost } = require("./host.js");
const { createLedger } = require("./ledger.js");

function createHandlers(ppro, storage, options = {}) {
  const host = createHost(ppro);
  const ledger = createLedger(storage);
  const builder = createBuilder(ppro, host, ledger, options);
  const methods = {
    echo: async ({ text }) => ({ text }),
    status: () => host.status(),
    list_media: (params) => host.listMedia(params),
    read_sequence: (params) => host.readSequence(params),
    find_build: async ({ request_id }) => ({ record: ledger.find(request_id) }),
    build: (params, progress) => builder.build(params, progress),
  };
  return async function handle(method, params, progress) {
    if (!Object.prototype.hasOwnProperty.call(methods, method)) {
      throw new StepError("unknown_method", `このパネルが知らない要求です: ${method}`);
    }
    return methods[method](params, progress);
  };
}

module.exports = { createHandlers };
