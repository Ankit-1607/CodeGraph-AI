const { statSync } = require("node:fs");
const path = require("node:path");

function isCheckout(root) {
  return typeof root === "string" && path.isAbsolute(root) && [
    ["pyproject.toml"], ["apps", "api", "main.py"],
  ].every((parts) => isFile(path.join(root, ...parts)));
}

function isFile(file) {
  return statSync(file, { throwIfNoEntry: false })?.isFile() === true;
}

function localPython(root) {
  return path.join(root, ".venv", ...(process.platform === "win32"
    ? ["Scripts", "python.exe"] : ["bin", "python"]));
}

function resolvePython(root, configuredPath) {
  const python = configuredPath || localPython(root);
  return path.isAbsolute(python) && isFile(python) ? python : undefined;
}

module.exports = { isCheckout, localPython, resolvePython };
