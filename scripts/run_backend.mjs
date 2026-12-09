import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const windows = process.platform === "win32";
const venvPython = path.join(root, ".venv", windows ? "Scripts/python.exe" : "bin/python");
const useVenv = existsSync(venvPython);
const python = useVenv ? venvPython : windows ? "py" : "python3.11";
const pythonArgs = !useVenv && windows ? ["-3.11"] : [];
const backend = spawn(
  python,
  [...pythonArgs, "-m", "uvicorn", "app.main:app", "--reload", "--host", "0.0.0.0", "--port", "8000"],
  { cwd: path.join(root, "backend"), stdio: "inherit" },
);

for (const signal of ["SIGINT", "SIGTERM"]) {
  process.on(signal, () => backend.kill(signal));
}
backend.on("exit", (code) => {
  process.exitCode = code ?? 1;
});
