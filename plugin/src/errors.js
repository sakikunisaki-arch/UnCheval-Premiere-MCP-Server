"use strict";

/** An error the server passes on as it is: a stable code, a sentence for people, and data. */
class StepError extends Error {
  constructor(code, message, details = {}) {
    super(message);
    this.name = "StepError";
    this.code = code;
    this.details = details;
  }
}

module.exports = { StepError };
