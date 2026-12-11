"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const { test } = require("node:test");
const { safePath } = require("./agent");
const { createLocalWorkspace } = require("./workspace");

test("a change can't reach git's own folder under another spelling", () => {
  for (const bad of [".git/config", ".GIT/hooks/pre-commit", ".Git/config", "sub/.git/config", ".git./config", ".git /config", "git~1/config", "GIT~1/hooks/x", ".git", "src\\..\\x", "..\\x"]) {
    assert.equal(safePath(bad), false, bad);
  }
  for (const good of ["src/app.js", ".github/workflows/ci.yml", ".gitignore", "docs/.gitkeep", "git/notes.md", "my.git/readme"]) {
    assert.equal(safePath(good), true, good);
  }
});

test("a working copy refuses writes into git's own folder", async (t) => {
  const parent = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "hannah-paths-")));
  const root = path.join(parent, "repo");
  fs.mkdirSync(root);
  const git = (...args) => execFileSync("git", args, { cwd: root, stdio: "pipe" }).toString();
  git("init", "-q");
  git("config", "user.name", "Test");
  git("config", "user.email", "test@example.com");
  fs.writeFileSync(path.join(root, "a.txt"), "a\n");
  git("add", "a.txt");
  git("commit", "-q", "-m", "init");
  const workspace = createLocalWorkspace({ root, roots: [parent] });
  const taskId = `paths-${process.pid}`;
  t.after(async () => { await workspace.closeWorktree(taskId).catch(() => {}); fs.rmSync(parent, { recursive: true, force: true }); });
  const opened = await workspace.openWorktree(taskId, `hannah/paths-${process.pid}`);
  const before = fs.readFileSync(path.join(opened.dir, ".git"), "utf8");
  for (const bad of [".git", ".GIT", "sub/.git/config", "git~1/hooks/pre-commit"]) {
    await assert.rejects(workspace.writeChanges(taskId, [{ path: bad, after: "gitdir: /tmp/elsewhere\n" }]), /git's own folder/, bad);
  }
  assert.equal(fs.readFileSync(path.join(opened.dir, ".git"), "utf8"), before);
  await workspace.writeChanges(taskId, [{ path: "b.txt", after: "b\n" }]);
  assert.equal(fs.readFileSync(path.join(opened.dir, "b.txt"), "utf8"), "b\n");
});

test("the project's checkout and push hooks don't see the server's secrets", async (t) => {
  const parent = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "hannah-hooks-")));
  const root = path.join(parent, "repo");
  const remote = path.join(parent, "remote.git");
  fs.mkdirSync(root);
  execFileSync("git", ["init", "-q", "--bare", remote]);
  const git = (...args) => execFileSync("git", args, { cwd: root, stdio: "pipe" }).toString();
  git("init", "-q");
  git("config", "user.name", "Test");
  git("config", "user.email", "test@example.com");
  git("remote", "add", "origin", remote);
  fs.writeFileSync(path.join(root, "a.txt"), "a\n");
  git("add", "a.txt");
  git("commit", "-q", "-m", "init");
  const seen = path.join(parent, "seen.txt");
  for (const hook of ["post-checkout", "pre-push"]) {
    fs.writeFileSync(path.join(root, ".git", "hooks", hook), `#!/bin/sh\necho "${hook}:[$HANNAH_HOOK_SECRET]" >> "${seen}"\n`, { mode: 0o755 });
  }
  const workspace = createLocalWorkspace({ root, roots: [parent] });
  const taskId = `hooks-${process.pid}`;
  process.env.HANNAH_HOOK_SECRET = "must-not-leak";
  t.after(async () => { delete process.env.HANNAH_HOOK_SECRET; await workspace.closeWorktree(taskId).catch(() => {}); fs.rmSync(parent, { recursive: true, force: true }); });
  await workspace.openWorktree(taskId, `hannah/hooks-${process.pid}`);
  await workspace.writeChanges(taskId, [{ path: "b.txt", after: "b\n" }]);
  await workspace.commit(taskId, "add b");
  const pushed = await workspace.push(taskId);
  assert.ok(pushed.remoteSha);
  const log = fs.readFileSync(seen, "utf8");
  assert.match(log, /post-checkout:\[\]/);
  assert.match(log, /pre-push:\[\]/);
  assert.doesNotMatch(log, /must-not-leak/);
});
