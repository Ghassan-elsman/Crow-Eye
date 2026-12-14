// Round UBA-R4, revision 28 (2026-12-04), items 1 and 13: the story's
// "Show more" for the rows without a time really adds rows, page by page
// through the bridge's cursor; a timeless held row sits under a "Without a
// time" heading, never a blank day. Written by the round's test author,
// failing first against e0b1f5f, before any fix; locked by
// uba/tests/UBAR4-LOCK.sha256; the terms are uba/tests/UBAR4-TEST-CONTRACT.md
// ("Revision 28"). The server's half is uba/tests/test_ubar4r28.py's item 1.
//
// No DOM library is installed here (react-uba has no jsdom, and the round
// installs no packages), so the press is pinned as behaviour: the pager the
// button calls, story.js nextTimelessPage(read, filters, prev), run against a
// fake bridge that pages by cursor, plus the button's wiring to it.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const read = (p) => readFileSync(new URL(p, import.meta.url), 'utf8')

function code(src) {
  return src.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:'"`])\/\/.*$/gm, '$1')
}

// a bridge holding 620 rows without a time, paging by cursor, at most 500 a page
function fakeBridge(n = 620) {
  const all = Array.from({ length: n }, (_, i) => 't' + String(i).padStart(3, '0'))
  const calls = []
  const call = (name, json) => {
    const q = JSON.parse(json)
    calls.push({ name, q })
    const start = q.cursor ? Number(String(q.cursor).slice(1)) : 0
    const size = Math.max(1, Math.min(Number(q.page_size || 200), 500))
    const events = all.slice(start, start + size).map((id) => ({ event_id: id, ts_start: null }))
    const end = start + events.length
    return Promise.resolve({ events, next_cursor: end < n ? 'c' + end : null, total: n })
  }
  return { call, calls, all }
}

test('1: "Show more" adds the next page of rows without a time until all are shown', async () => {
  const story = await import(new URL('../src/story.js', import.meta.url).href)
  assert.equal(typeof story.nextTimelessPage, 'function', 'story.js exports nextTimelessPage(read, filters, prev)')
  const bridge = fakeBridge()
  const filters = { severities: ['suspicious'] }
  let state = await story.nextTimelessPage(bridge.call, filters, null)
  assert.ok(state.events.length > 0 && state.events.length < 620, 'the first page is a page, not everything')
  assert.ok(state.cursor, 'the first page keeps the bridge\'s next cursor')
  assert.equal(Number(state.total), 620)
  let presses = 0
  while (state.cursor && presses < 10) {
    const before = state.events.length
    state = await story.nextTimelessPage(bridge.call, filters, state)
    presses += 1
    assert.ok(state.events.length > before, 'each press adds rows')
  }
  const ids = state.events.map((e) => e.event_id)
  assert.equal(ids.length, 620, 'every row is shown')
  assert.equal(new Set(ids).size, 620, 'no row twice')
  assert.deepEqual(ids, bridge.all, 'in the bridge\'s order, no gap')
  for (const c of bridge.calls) {
    assert.equal(c.name, 'getBehaviorEvents')
    assert.equal(c.q.timeless, true, 'it asks for the rows without a time')
    assert.deepEqual(c.q.severities, ['suspicious'], 'it keeps the view\'s filter')
  }
  for (let i = 1; i < bridge.calls.length; i++) {
    assert.ok(bridge.calls[i].q.cursor, 'a later page sends the cursor the last one gave')
  }
  const n = bridge.calls.length
  const done = await story.nextTimelessPage(bridge.call, filters, state)
  assert.equal(bridge.calls.length, n, 'with no cursor left, a press asks nothing')
  assert.equal(done.events.length, 620)
})

test('1: StorylineView\'s timeless "Show more" calls the pager', () => {
  const c = code(read('../src/components/StorylineView.jsx'))
  assert.ok(/import\s*\{[^}]*\bnextTimelessPage\b[^}]*\}\s*from\s*['"]\.\.\/story\.js['"]/.test(c),
    'StorylineView imports nextTimelessPage from ../story.js')
  const block = c.search(/className="timeless"/)
  assert.ok(block >= 0, 'the timeless list')
  const slice = c.slice(block, block + 2000)
  assert.ok(/Show more/.test(slice), 'its "Show more" button')
  assert.ok((c.match(/\bnextTimelessPage\s*\(/g) || []).length >= 1, 'StorylineView calls nextTimelessPage')
})

test('13: a day with no date is headed "Without a time", never blank', () => {
  const c = code(read('../src/components/StorylineView.jsx'))
  const at = c.search(/className="day-header"/)
  assert.ok(at >= 0, 'the day header')
  const around = c.slice(Math.max(0, at - 600), at + 600)
  const fn = c.search(/function dayLabel\s*\(/)
  const label = fn >= 0 ? c.slice(fn, fn + 400) : ''
  assert.ok(/Without a time/.test(around) || /Without a time/.test(label),
    'the day header (or dayLabel) says "Without a time" for a row with no date')
})
