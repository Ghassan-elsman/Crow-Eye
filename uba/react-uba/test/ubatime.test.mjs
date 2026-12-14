/* Round D152-UBATIME: an app's time, true to the evidence (uba/tests/test_d152_ubatime.py holds the
   engine). A call is use: a program that used the microphone was in a call for that time, in front
   or not; sound out alone is playing sound. In front and in a call stay separate, labelled figures.
   The helpers are bundled from src/ with rolldown, vite's own bundler, already in node_modules. */
import { test, before } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync, rmSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, dirname } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { rolldown } from 'rolldown'

const here = dirname(fileURLToPath(import.meta.url))
const root = join(here, '..')
let M = null
let out = null

before(async () => {
  out = mkdtempSync(join(tmpdir(), 'd152ubatime-uba-'))
  const entry = join(out, 'entry.jsx')
  const src = (p) => JSON.stringify(join(root, 'src', p).replace(/\\/g, '/'))
  writeFileSync(entry, `export { laneWords, numsTitle, frontTime } from ${src('components/AgentActivity.jsx')}\n`
    + `export { appTitle, appFigures } from ${src('components/WorkdayPanel.jsx')}\n`)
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

const mins = (s) => {
  const m = Math.round(s / 60)
  if (m < 1) return 'under 1 min'
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h${m % 60 ? ` ${m % 60} min` : ''}`
}

test('a program in a call but never in front says so, not "only in the background"', () => {
  assert.equal(M.laneWords({ in_front: false, call_s: 3600 }), 'in a call, never in front')
  assert.equal(M.laneWords({ in_front: true, call_s: 3600 }), 'in front at times')
  assert.equal(M.laneWords({ in_front: false, call_s: 0, sound_s: 3500 }), 'only in the background')
  // any other program only used the microphone: never a call
  assert.equal(M.laneWords({ in_front: false, call_s: 0, mic_s: 3500 }), 'used the microphone, never in front')
})

test('the figures say the call and the sound apart from the time in front', () => {
  const zoom = M.numsTitle({ focus_s: 2327, call_s: 11442, sound_s: 0 })
  assert.match(zoom, /In a call 3\.2 h: the microphone was in use, in front or not/)
  assert.doesNotMatch(zoom, /Playing sound/)
  // the figures are this day's alone: a record across midnight counts only its share
  assert.match(zoom, /^Over this day only \(an hourly record across midnight counts its share\)/)
  const player = M.numsTitle({ focus_s: 600, call_s: 0, sound_s: 3500 })
  assert.match(player, /Playing sound 58 min: sound out with no microphone, not counted as use/)
  assert.doesNotMatch(player, /In a call/)
  const obs = M.numsTitle({ focus_s: 0, call_s: 0, mic_s: 4500, sound_s: 0 })
  assert.match(obs, /Used the microphone 1.3 h: not a meetings or messaging app, so not a call and not counted as use/)
  assert.doesNotMatch(obs, /In a call/)
  // the time in front itself is unchanged by a call
  assert.deepEqual(M.frontTime({ focus_s: 2327, active_s: 700, idle_s: 1627, call_s: 11442 }),
    { front: 2327, active: 700, idle: 1627 })
})

test("the Workday's bar names Time in front's figures, the call and the work time (round D152-UBATIME3)", () => {
  const zoom = M.appTitle({ name: 'Zoom', seconds: 11614, call_seconds: 11442, front_seconds: 2364,
    active_seconds: 702, programs: ['Zoom'] }, mins)
  assert.equal(zoom, 'Zoom: 39 min in front, 12 min active, in a call 3 h 11 min, as Time in front counts them; '
    + '3 h 14 min counted in the work time (Zoom)')
  const wez = M.appTitle({ name: 'wezterm-gui', seconds: 3654, front_seconds: 19290, active_seconds: 5844,
    programs: ['wezterm-gui'] }, mins)
  assert.equal(wez, 'wezterm-gui: 5 h 22 min in front, 1 h 37 min active, as Time in front counts them; '
    + '1 h 1 min counted in the work time (wezterm-gui)')
  // an answer from before the figures: its work time as both
  assert.deepEqual(M.appFigures({ seconds: 600 }), { front: 600, active: 600, call: 0 })
  for (const t of [zoom, wez]) assert.doesNotMatch(t, /idle/)
})

test('no new sentence uses the banned wording for the machine\'s records', () => {
  // built in two pieces so this file never holds the banned wording itself
  const banned = new RegExp(['computer', "'s own records"].join(''))
  for (const f of ['components/AgentActivity.jsx', 'components/WorkdayPanel.jsx', 'components/ActivityCard.jsx']) {
    const text = readFileSync(join(root, 'src', f), 'utf8')
    for (const line of text.split('\n').filter((l) => /in a call|playing sound|In front or behind/i.test(l))) {
      assert.doesNotMatch(line, banned, `${f}: ${line}`)
    }
  }
})
