/* Round D152-SLIM2, L2: time in front's active and idle are the engine's.

   A test author's file, locked by uba/tests/D152-SLIM-LOCK.sha256; the terms are the "SLIM2 (12-11)"
   section of uba/tests/D152-SLIM-TEST-CONTRACT.md. Run by test_d152_slim2_public.py (and by
   `node --test` in react-uba). frontTime is bundled from src/ with rolldown, vite's own bundler,
   already in node_modules; nothing is installed.

   The engine calls an input window active when its keyboard and mouse reach ACTIVE_SHARE (10%) of
   its time in front (uba/engine/input_windows.active), and then the whole window's time in front is
   active time. frontTime took active = min(front, input seconds): Code.exe with 1800 s of input in
   3000 s in front read 1800 s active and 1200 s idle, where the engine reads 3000 s active. The
   bridge now sends each program's active_s and idle_s; frontTime reads them. */
import { test, before } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, dirname } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { rolldown } from 'rolldown'

const here = dirname(fileURLToPath(import.meta.url))
const root = join(here, '..')
let M = null
let out = null

before(async () => {
  out = mkdtempSync(join(tmpdir(), 'd152slim2-uba-'))
  const entry = join(out, 'entry.jsx')
  const src = (p) => JSON.stringify(join(root, 'src', p).replace(/\\/g, '/'))
  writeFileSync(entry, `export { frontTime } from ${src('components/AgentActivity.jsx')}\n`)
  const bundle = await rolldown({
    input: entry, platform: 'node', cwd: root, logLevel: 'silent',
    resolve: { modules: [join(root, 'node_modules')] },
    transform: { jsx: 'react-jsx' },
  })
  await bundle.write({ file: join(out, 'bundle.mjs'), format: 'esm' })
  await bundle.close()
  M = await import(pathToFileURL(join(out, 'bundle.mjs')).href)
  process.on('exit', () => { try { rmSync(out, { recursive: true, force: true }) } catch (e) { /* */ } })
})

test('an active window counts its whole time in front as active', () => {
  // Code.exe in the D152-SLIM case: 3000 s in front, 1800 s of keyboard and mouse
  const f = M.frontTime({ app: 'Code.exe', focus_s: 3000, input_s: 1800, active_s: 3000, idle_s: 0 })
  assert.deepEqual(f, { front: 3000, active: 3000, idle: 0 })
})

test('a window below the active share is idle time in front', () => {
  // 60 s of input in 1800 s in front: under 10%, so the engine reads it idle
  const f = M.frontTime({ app: 'notepad.exe', focus_s: 1800, input_s: 60, active_s: 0, idle_s: 1800 })
  assert.deepEqual(f, { front: 1800, active: 0, idle: 1800 })
})

test('active and idle always add up to the time in front', () => {
  for (const p of [
    { focus_s: 3000, input_s: 3000, active_s: 3000, idle_s: 0 },
    { focus_s: 4800, input_s: 1900, active_s: 3000, idle_s: 1800 },
    { focus_s: 0, input_s: 0, active_s: 0, idle_s: 0 },
  ]) {
    const f = M.frontTime(p)
    assert.equal(f.front, p.focus_s)
    assert.equal(f.active, p.active_s)
    assert.equal(f.active + f.idle, f.front)
  }
})
