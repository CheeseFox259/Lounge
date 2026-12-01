// Node's embedded bootstrap loads CommonJS before importing the task daemon.
const { join } = require("node:path");
const { pathToFileURL } = require("node:url");

import(pathToFileURL(join(__dirname, "daemon-main.ts")).href).catch((error) => {
  console.error(error);
  process.exit(1);
});
