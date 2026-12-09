import assert from "node:assert/strict";
import test from "node:test";
import { T } from "./stubs/stub-herdr.mjs";
import { runNow } from "../../mods/director/lib/automations.js";

test("an automation failure reports the runner error and executes the scheduled action once", async () => {
  const attempts = [];
  T.exec = async (python, args) => {
    attempts.push([python, ...args.slice(1)]);
    return { code: 1, stderr: "train-promotion: project configuration not found", stdout: "" };
  };
  await assert.rejects(runNow("train-promotion"), { message: "train-promotion: project configuration not found" });
  assert.deepEqual(attempts, [["python3", "run", "train-promotion"]]);
});

test("an unavailable interpreter falls back to one that can launch the automation", async () => {
  const attempts = [];
  T.exec = async (python) => {
    attempts.push(python);
    return python === "python3" ? { code: 127, stderr: "python3: command not found" } : { code: 0, stdout: "" };
  };
  await runNow("review-repair");
  assert.deepEqual(attempts, ["python3", "python"]);
});

test("a lost runner connection cannot repeat the action", async () => {
  let attempts = 0;
  T.exec = async () => { attempts++; throw new Error("connection closed"); };
  await assert.rejects(runNow("train-promotion"), { message: "connection closed" });
  assert.equal(attempts, 1);
});
