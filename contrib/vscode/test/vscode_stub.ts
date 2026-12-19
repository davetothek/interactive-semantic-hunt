// Point each `require("vscode")` at `fake_vscode`, for a test that
// imports a module of the view. Import this module first.

import * as path from "node:path";

const Module = require("node:module") as {
  _resolveFilename: (request: string, ...rest: unknown[]) => string;
};

const original = Module._resolveFilename;
Module._resolveFilename = function (this: unknown, request: string, ...rest: unknown[]): string {
  if (request === "vscode") {
    return path.join(__dirname, "fake_vscode.js");
  }
  return original.call(this, request, ...rest);
};
