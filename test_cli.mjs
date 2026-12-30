import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { existsSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)));
const bin = join(root, 'bin', 'dev-skills.js');

function run(args, home) {
  return spawnSync(process.execPath, [bin, ...args], {
    encoding: 'utf8',
    env: {
      ...process.env,
      DEVTO_HOME: home,
      DEVTO_SKILLS_DIR: join(root, 'skills'),
    },
  });
}

test('init creates state through the wrapper and doctor accepts it', () => {
  const home = mkdtempSync(join(tmpdir(), 'dev-skills-cli-'));
  try {
    const init = run(['init'], home);
    assert.equal(init.status, 0, init.stderr);
    assert.match(init.stdout, /Next steps:/);
    for (const name of ['devto.db', 'log.md', 'weights.json']) {
      assert.ok(existsSync(join(home, name)), `${name} should exist`);
    }
    const doctor = run(['doctor'], home);
    assert.equal(doctor.status, 0, doctor.stdout + doctor.stderr);
    assert.match(doctor.stdout, /doctor: no blocking problems/);
  } finally {
    rmSync(home, { recursive: true, force: true });
  }
});

test('no arguments prints the engine help', () => {
  const home = mkdtempSync(join(tmpdir(), 'dev-skills-cli-'));
  try {
    const result = run([], home);
    assert.equal(result.status, 0, result.stderr);
    assert.match(result.stdout, /usage: dev-learn\.py/);
  } finally {
    rmSync(home, { recursive: true, force: true });
  }
});
