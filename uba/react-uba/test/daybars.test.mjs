/* Round D152-DAYBARS (Crow-Eye desktop 0.15.2): the Workday day card's bars say what its text says,
   and Reset all clears every filter (no search debounce writes an old filter back).

     1  src/workday.js secondsWords, durationWords and appActiveWords say the engine's words
        (uba/engine/workday.py seconds_words, duration_words and _app_words' active rule) at every
        boundary of uba/tests/fixtures/d152_daybars_words.json;
     2  every app bar's time in front, active time and call (and its tooltip) appear word for word
        in that app's card text (_app_words), for every app of workday_public_day.json and six
        synthetic apps; "not active" is on a bar only when the text says it;
     3  the bars render "31 s in front" and "2 s active", never "1 min" or "not active" for those
        apps, and keep their label's promises (in front, work time, not the Workday's measure);
     4  type a search, press a chip, clear the search and press Reset all within 300 ms: after the
        debounce, the filters are resetFilters' and no chip is pressed;
     5  type, then press a chip within 300 ms: after the debounce, both are on.

   The real src/ is bundled with rolldown from node_modules (nothing installed) into a scratch
   folder removed after. 2 and 3 render WorkdayPanel's own AppBars with react-dom/server (as the
   D152-SLIM render tests do); 4 and 5 run FilterBar's real code on test/daybars_react.mjs, a
   stand-in for 'react' that runs hooks and effects in Node, with node:test's fake timers.

   Locked before any fix on 2026-12-14 by the round's test author, by
   uba/tests/D152-DAYBARS-LOCK.sha256; the terms are uba/tests/D152-DAYBARS-TEST-CONTRACT.md.
   Synthetic data only. Run: node --test test/daybars.test.mjs */
import { test, before, after } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, dirname } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { rolldown } from 'rolldown'
import * as WD from '../src/workday.js'

const here = dirname(fileURLToPath(import.meta.url))
const root = join(here, '..')
const TABLE = JSON.parse(readFileSync(join(root, '..', 'tests', 'fixtures', 'd152_daybars_words.json'), 'utf8'))
const SHIM = join(here, 'daybars_react.mjs')
const MEASURE_PROBE = 'PROBE-MEASURE working time, from keyboard and mouse'

let out = null
let P = null      // react-dom/server and WorkdayPanel's AppBars
let F = null      // FilterBar on the stand-in react
let hadDocument = false
let hadWindow = false

async function build(name, lines, opts = {}) {
  const entry = join(out, name + '.jsx')
  writeFileSync(entry, lines.join('\n') + '\n')
  const b = await rolldown({
    input: entry, platform: 'node', cwd: root, logLevel: 'silent',
    resolve: { modules: [join(root, 'node_modules')] },
    transform: { jsx: 'react-jsx' },
    plugins: opts.plugins || [],
  })
  await b.write({ file: join(out, name + '.mjs'), format: 'esm' })
  await b.close()
  return import(pathToFileURL(join(out, name + '.mjs')).href)
}

before(async () => {
  out = mkdtempSync(join(tmpdir(), 'd152daybars-'))
  const src = (p) => JSON.stringify(join(root, 'src', p).replace(/\\/g, '/'))
  // AppBars is WorkdayPanel's own component; it is exported for the render alone (the panel reads
  // its day in an effect, which a static render never runs)
  P = await build('panel', [
    `export { __AppBars } from ${src('components/WorkdayPanel.jsx')}`,
    `export { createElement } from 'react'`,
    `export { renderToStaticMarkup } from 'react-dom/server'`,
  ], { plugins: [{ name: 'd152-daybars-export', transform(code, id) {
    if (id.split('\\').join('/').endsWith('components/WorkdayPanel.jsx')) {
      return { code: code + '\nexport { AppBars as __AppBars }\n' }
    }
    return null
  } }] })
  const shim = JSON.stringify(SHIM.replace(/\\/g, '/'))
  F = await build('filterbar', [
    `export { default as FilterBar } from ${src('components/FilterBar.jsx')}`,
    `export { resetFilters, activeCount, EMPTY_FILTERS } from ${src('filters.js')}`,
    `export { EditionContext, SLIM_EDITION, FULL_EDITION } from ${src('edition.js')}`,
    `export * as R from ${shim}`,
  ], { plugins: [{ name: 'd152-daybars-react', resolveId(id) {
    if (id === 'react' || id.startsWith('react/')) return SHIM
    return null
  } }] })
  hadDocument = 'document' in globalThis
  if (!hadDocument) globalThis.document = { addEventListener() {}, removeEventListener() {} }
  // the window's timers are the (fake) global ones: window.setTimeout is setTimeout
  hadWindow = 'window' in globalThis
  if (!hadWindow) globalThis.window = globalThis
})

after(() => {
  if (!hadDocument) delete globalThis.document
  if (!hadWindow) delete globalThis.window
  try { rmSync(out, { recursive: true, force: true }) } catch (e) { /* the scratch folder only */ }
})

// ------------------------------------------------------------------ 1 the words
for (const name of ['secondsWords', 'durationWords', 'appActiveWords']) {
  test(`1 src/workday.js exports ${name}`, () => {
    assert.equal(typeof WD[name], 'function', `src/workday.js has no ${name}()`)
  })
}

for (const row of TABLE.words) {
  test(`1 the words for ${row.seconds} s are workday.py's`, () => {
    assert.equal(typeof WD.secondsWords, 'function', 'src/workday.js has no secondsWords()')
    assert.equal(WD.secondsWords(row.seconds), row.seconds_words, `secondsWords(${row.seconds})`)
    assert.equal(WD.durationWords(row.seconds), row.duration_words, `durationWords(${row.seconds})`)
    assert.equal(WD.appActiveWords(row.seconds), row.active_words, `appActiveWords(${row.seconds})`)
  })
}

// ------------------------------------------------------------------ reading the rendered bars
const VOID = new Set(['area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source', 'track', 'wbr'])
const TAG = /<(\/?)([a-zA-Z][\w-]*)([^>]*?)(\/?)>/g

function decode(s) {
  return s.replace(/&#x([0-9a-f]+);/gi, (_, h) => String.fromCodePoint(parseInt(h, 16)))
    .replace(/&#(\d+);/g, (_, d) => String.fromCodePoint(Number(d)))
    .replace(/&quot;/g, '"').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&')
}

// Every element whose start tag's attributes pass `pred`: {attrs, inner, outer}.
function elements(html, pred) {
  const found = []
  const tags = [...html.matchAll(TAG)]
  tags.forEach((m, k) => {
    if (m[1] || !pred(m[3])) return
    const name = m[2].toLowerCase()
    const start = m.index + m[0].length
    if (m[4] || VOID.has(name)) { found.push({ attrs: m[3], inner: '', outer: m[0] }); return }
    let depth = 0
    for (const t of tags.slice(k + 1)) {
      const tn = t[2].toLowerCase()
      if (t[4] || VOID.has(tn)) continue
      if (!t[1]) { depth += 1; continue }
      if (depth > 0) { depth -= 1; continue }
      found.push({ attrs: m[3], inner: html.slice(start, t.index), outer: html.slice(m.index, t.index + t[0].length) })
      return
    }
    throw new Error('an unclosed <' + name + '> in the rendered bars')
  })
  return found
}
const text = (h) => decode(h.replace(/<[^>]*>/g, '')).replace(/\s+/g, ' ').trim()
const attr = (attrs, name) => {
  const m = attrs.match(new RegExp('\\s' + name + '="([^"]*)"'))
  return m ? decode(m[1]) : null
}
const byUa = (ua) => (a) => attr(a, 'data-ua') === ua

function renderBar(card) {
  assert.ok(P.__AppBars, 'WorkdayPanel.jsx has no AppBars component to render')
  const w = {
    account: 'alice', measure: MEASURE_PROBE,
    kinds: [{ id: card.kind, label: 'Kind of work', seconds: card.app.seconds || 0, apps: [card.app] }],
    lines: [{ id: 'apps', text: 'Time in each app', filter: { apps: [card.app.name] } }],
  }
  const html = P.renderToStaticMarkup(P.createElement(P.__AppBars, { w, colours: {}, onOpen: () => {} }))
  const one = (ua) => {
    const els = elements(html, byUa(ua))
    assert.ok(els.length <= 1, `${card.app.name}: ${els.length} elements data-ua="${ua}"`)
    return els[0] || null
  }
  const front = one('workday-front')
  const active = one('workday-active')
  const call = one('workday-call')
  assert.ok(front, `${card.app.name}: no data-ua="workday-front" in ${html}`)
  assert.ok(active, `${card.app.name}: no data-ua="workday-active" in ${html}`)
  const activeText = text(call && active.inner.includes(call.outer) ? active.inner.replace(call.outer, '') : active.inner)
    .replace(/[\s·]+$/, '')
  const callText = call ? text(call.inner).replace(/^[\s·]+/, '') : null
  const buttons = elements(html, (a) => /\sclass="[^"]*\bwkd-app\b/.test(a))
  return {
    html, front: text(front.inner), active: activeText, call: callText,
    title: buttons.length === 1 ? attr(buttons[0].attrs, 'title') : null,
    shown: [text(front.inner), activeText, callText || ''].join(' | '),
  }
}

// ------------------------------------------------------------------ 2 bars agree with the card text
for (const card of TABLE.cards) {
  test(`2 ${card.app.name}'s bar says what its card text says (${card.text})`, () => {
    const bar = renderBar(card)
    const fm = bar.front.match(/^(.+) in front$/)
    assert.ok(fm, `${card.app.name}: the bar's front reads ${JSON.stringify(bar.front)}`)
    assert.ok(card.text.includes(`${card.app.name} ${fm[1]} in front`),
      `${card.app.name}: the bar says "${bar.front}", the card text "${card.text}"`)
    assert.ok(bar.active === 'not active' || /^.+ active$/.test(bar.active),
      `${card.app.name}: the bar's active reads ${JSON.stringify(bar.active)}`)
    assert.ok(card.text.includes(`in front, ${bar.active}`),
      `${card.app.name}: the bar says "${bar.active}", the card text "${card.text}"`)
    assert.equal(bar.active === 'not active', card.text.includes('not active'),
      `${card.app.name}: "not active" on the bar (${bar.active}) and in the text (${card.text}) disagree`)
    if (card.app.call_seconds > 0) {
      assert.ok(bar.call && /^in a call .+$/.test(bar.call), `${card.app.name}: the call reads ${JSON.stringify(bar.call)}`)
      assert.ok(card.text.includes(`(${bar.call})`), `${card.app.name}: the bar says "${bar.call}", the card text "${card.text}"`)
    } else {
      assert.equal(bar.call, null, `${card.app.name}: a call figure on an app with no call`)
    }
  })

  test(`2 ${card.app.name}'s tooltip says the card's words`, () => {
    const bar = renderBar(card)
    assert.ok(bar.title, `${card.app.name}: the bar has no tooltip`)
    const rest = card.text.slice(card.app.name.length + 1)
    const front = rest.match(/^(.+?) in front, /)
    const active = rest.match(/ in front, (not active|.+? active)(?: \(|$)/)
    assert.ok(front && active, card.text)
    assert.ok(bar.title.includes(`${front[1]} in front`), `${card.app.name}: tooltip "${bar.title}", text "${card.text}"`)
    assert.ok(bar.title.includes(active[1]), `${card.app.name}: tooltip "${bar.title}", text "${card.text}"`)
    const call = card.text.match(/\((in a call [^)]+)\)/)
    if (call) assert.ok(bar.title.includes(call[1]), `${card.app.name}: tooltip "${bar.title}", text "${card.text}"`)
  })
}

// ------------------------------------------------------------------ 3 the render check
const cardOf = (name) => TABLE.cards.find((c) => c.app.name === name)

test('3 a 31 s app reads "31 s in front", never "1 min"', () => {
  const bar = renderBar(cardOf('REDlauncher'))
  assert.equal(bar.front, '31 s in front')
  assert.ok(!bar.shown.includes('1 min'), `the bar shows ${bar.shown}`)
  assert.equal(bar.active, 'not active', 'REDlauncher had no active use')
})

test('3 an app with 2 s of active use reads "2 s active", never "not active"', () => {
  const bar = renderBar(cardOf('Settings'))
  assert.equal(bar.front, '39 min in front')
  assert.equal(bar.active, '2 s active')
  assert.ok(!bar.shown.includes('not active') && !bar.shown.includes('under'), `the bar shows ${bar.shown}`)
})

test('3 a call reads "in a call 3 h 11 min" beside "39 min in front"', () => {
  const bar = renderBar(cardOf('Zoom'))
  assert.equal(bar.front, '39 min in front')
  assert.equal(bar.active, '12 min active')
  assert.equal(bar.call, 'in a call 3 h 11 min')
})

test('3 no bar reads "under 1 min"', () => {
  for (const card of TABLE.cards) {
    const bar = renderBar(card)
    assert.ok(!/under 1 min/.test(bar.shown), `${card.app.name}: ${bar.shown}`)
  }
})

test("3 the bars keep their label's promises: in front, work time, not the Workday's measure", () => {
  for (const card of TABLE.cards) {
    const bar = renderBar(card)
    const first = bar.html.match(/^<[a-zA-Z][\w-]*([^>]*)>/)
    const label = ((first && attr(first[1], 'aria-label')) || '').toLowerCase()
    assert.ok(label.includes('in front') && label.includes('work time'), `AppBars is labelled ${JSON.stringify(label)}`)
    assert.ok(!bar.html.includes('PROBE-MEASURE'), "an app's bar is titled with the Workday's measure")
  }
})

// ------------------------------------------------------------------ 4 and 5: FilterBar
const SUMMARY = { time_span: { start: '2026-06-12 07:00:00', end: '2026-06-12 18:00:00' }, by_lane: [], by_activity: [] }

function mountBar(edition, init) {
  const { R, FilterBar, EditionContext } = F
  const probe = { filters: init }
  function Host() {
    const [filters, setFilters] = R.useState(init)
    probe.filters = filters
    const onChange = R.useCallback((next) => setFilters((cur) => (typeof next === 'function' ? next(cur) : next)), [])
    return R.createElement(EditionContext.Provider, { value: edition },
      R.createElement(FilterBar, {
        filters, onChange, users: [], apps: [], rules: [], summary: SUMMARY, caseSummary: SUMMARY,
        origin: '', onClearOrigin: () => {},
      }))
  }
  const view = R.mount(R.createElement(Host, {}))
  const all = (pred) => R.findAll(view(), pred)
  const one = (what, pred) => {
    const found = all(pred)
    assert.equal(found.length, 1, `${found.length} ${what} in the filter bar`)
    return found[0]
  }
  const search = () => one('search boxes', (n) => n.type === 'input' && n.props.type === 'search')
  const seg = (label) => one(`"${label}" groups`, (n) => n.type === 'div' && R.hasClass(n, 'fb-seg')
    && R.findAll(n.children, (c) => R.hasClass(c, 'fb-seg-label') && R.textOf(c) === label).length === 1)
  const chip = (segLabel, label) => {
    const found = R.findAll(seg(segLabel).children, (n) => n.type === 'button' && R.textOf(n).trim() === label)
    assert.equal(found.length, 1, `${found.length} "${label}" chips under ${segLabel}`)
    return found[0]
  }
  const ev = (value) => ({ target: { value }, currentTarget: { value }, preventDefault() {}, stopPropagation() {} })
  return {
    probe,
    type: (value) => R.act(() => search().props.onChange(ev(value))),
    press: (segLabel, label) => R.act(() => chip(segLabel, label).props.onClick(ev(undefined))),
    reset: () => {
      const b = one('Reset all buttons', (n) => n.type === 'button' && R.hasClass(n, 'fb-reset'))
      assert.ok(!b.props.disabled, 'Reset all is disabled with filters on')
      R.act(() => b.props.onClick(ev(undefined)))
    },
    searchValue: () => search().props.value,
    count: () => R.textOf(one('counts', (n) => R.hasClass(n, 'fb-count'))).trim(),
    pressed: () => all((n) => n.type === 'button' && n.props['aria-pressed'] === true).map((n) => R.textOf(n).trim()),
    segPressed: (segLabel) => R.findAll(seg(segLabel).children, (n) => n.type === 'button' && n.props['aria-pressed'] === true)
      .map((n) => R.textOf(n).trim()),
    unmount: () => R.unmount(),
  }
}

const EDITIONS = () => [['full', F.FULL_EDITION], ['slim', F.SLIM_EDITION]]

for (const ed of ['full', 'slim']) {
  test(`4 Reset all within 300 ms of clearing the search clears every filter (${ed})`, (t) => {
    t.mock.timers.enable({ apis: ['setTimeout'] })
    const edition = EDITIONS().find(([k]) => k === ed)[1]
    const clean = F.resetFilters(F.EMPTY_FILTERS)
    const fresh = mountBar(edition, clean)
    const pressedWhenClean = fresh.pressed()
    fresh.unmount()

    const bar = mountBar(edition, clean)
    try {
      const tick = (ms) => F.R.act(() => t.mock.timers.tick(ms))
      bar.type('Zoom')
      tick(400)
      assert.equal(bar.probe.filters.search, 'Zoom', 'the typed search was not applied after its debounce')
      bar.press('Severity', 'Suspicious')
      assert.deepEqual(bar.probe.filters.severities, ['suspicious'])
      bar.type('')
      tick(100)
      bar.reset()
      tick(1000)
      assert.deepEqual(bar.probe.filters, F.resetFilters(bar.probe.filters),
        'after Reset all and the debounce, the filters are not resetFilters\'')
      assert.deepEqual(bar.probe.filters, clean)
      assert.equal(F.activeCount(bar.probe.filters), 0)
      assert.deepEqual(bar.segPressed('Severity'), [], 'a severity chip is still pressed after Reset all')
      assert.deepEqual(bar.pressed(), pressedWhenClean, 'the chips pressed after Reset all are not a clean bar\'s')
      assert.equal(bar.count(), 'Showing everything')
      assert.equal(bar.searchValue(), '')
    } finally {
      bar.unmount()
    }
  })

  test(`5 a chip pressed within 300 ms of typing stays on with the search (${ed})`, (t) => {
    t.mock.timers.enable({ apis: ['setTimeout'] })
    const edition = EDITIONS().find(([k]) => k === ed)[1]
    const bar = mountBar(edition, F.resetFilters(F.EMPTY_FILTERS))
    try {
      const tick = (ms) => F.R.act(() => t.mock.timers.tick(ms))
      bar.type('Zoom')
      tick(100)
      bar.press('Severity', 'Suspicious')
      tick(1000)
      assert.equal(bar.probe.filters.search, 'Zoom', 'the search was lost')
      assert.deepEqual(bar.probe.filters.severities, ['suspicious'], 'the chip pressed while typing was lost')
      assert.equal(F.activeCount(bar.probe.filters), 2)
      assert.deepEqual(bar.segPressed('Severity'), ['Suspicious'])
      assert.equal(bar.searchValue(), 'Zoom')
      assert.equal(bar.count(), '2 filters on')
    } finally {
      bar.unmount()
    }
  })

  test(`4 guard: a chip and Reset all, no search typed, clears every filter (${ed})`, (t) => {
    t.mock.timers.enable({ apis: ['setTimeout'] })
    const edition = EDITIONS().find(([k]) => k === ed)[1]
    const clean = F.resetFilters(F.EMPTY_FILTERS)
    const bar = mountBar(edition, clean)
    try {
      const tick = (ms) => F.R.act(() => t.mock.timers.tick(ms))
      bar.press('Severity', 'Suspicious')
      tick(1000)
      assert.equal(F.activeCount(bar.probe.filters), 1)
      bar.reset()
      tick(1000)
      assert.deepEqual(bar.probe.filters, clean)
      assert.deepEqual(bar.segPressed('Severity'), [])
      assert.equal(bar.count(), 'Showing everything')
    } finally {
      bar.unmount()
    }
  })
}
