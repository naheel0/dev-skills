#!/usr/bin/env node
// Thin Node wrapper around skills/dev-learn/dev-learn.py so the CLI can run
// through npx without users typing the Python path on every command.
import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const engine = join(root, 'skills', 'dev-learn', 'dev-learn.py');

// Prefer the copy of the skills the user installed so doctor reports their
// actual sibling skills; fall back to the copies bundled in this package.
function skillsDir() {
  if (process.env.DEVTO_SKILLS_DIR) return process.env.DEVTO_SKILLS_DIR;
  const candidates = [
    join(process.cwd(), '.agents', 'skills'),
    join(process.cwd(), '.claude', 'skills'),
    join(homedir(), '.agents', 'skills'),
    join(homedir(), '.claude', 'skills'),
  ];
  for (const dir of candidates) {
    if (existsSync(join(dir, 'dev-learn', 'dev-learn.py'))) return dir;
  }
  return join(root, 'skills');
}

const candidates = [
  process.env.PYTHON && [process.env.PYTHON],
  ...(process.platform === 'win32' ? [['python'], ['py', '-3']] : [['python3'], ['python']]),
].filter(Boolean);

const args = [engine, ...(process.argv.slice(2).length ? process.argv.slice(2) : ['--help'])];
const env = {
  ...process.env,
  DEVTO_SKILLS_DIR: skillsDir(),
  PYTHONIOENCODING: process.env.PYTHONIOENCODING || 'utf-8',
};

for (const [bin, ...prefix] of candidates) {
  const result = spawnSync(bin, [...prefix, ...args], { stdio: 'inherit', env });
  if (result.error && result.error.code === 'ENOENT') continue;
  if (result.error) console.error(`dev-skills: ${result.error.message}`);
  process.exit(result.status ?? 1);
}

console.error('dev-skills needs Python 3.9+ on PATH (or set PYTHON to its executable).');
process.exit(1);
