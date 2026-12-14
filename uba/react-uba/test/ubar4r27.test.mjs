// Round UBA-R4, revision 27 (2026-12-04), M5 and L8: the window's Held
// figure counts the held rows without a time; the story's "without an exact
// time" list shows every timeless row (paging or "show more", never a silent
// 500 cap); the Workday labels its figure "Without a time (whole machine)".
// Written by the round's test author, failing first before any fix; locked by
// uba/tests/UBAR4-LOCK.sha256; the terms are uba/tests/UBAR4-TEST-CONTRACT.md
// ("Revision 27"). Source checks (no DOM here); the server's half is
// uba/tests/test_ubar4r27.py's M5.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const read = (p) => readFileSync(new URL(p, import.meta.url), 'utf8')

function code(src) {
  return src.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:'"`])\/\/.*$/gm, '$1')
}

test('M5: the window\'s Held figure reads the summary\'s held_without_time', () => {
  const c = code(read('../src/components/StorylineView.jsx'))
  assert.ok(/held_without_time/.test(c), 'StorylineView reads summary.held_without_time')
})

test('L8: the story\'s timeless list is never a single capped page', () => {
  const c = code(read('../src/components/StorylineView.jsx'))
  const at = c.search(/timeless:\s*true/)
  assert.ok(at >= 0, 'StorylineView asks for the timeless rows')
  // the timeless fetch itself (at 2044d37: one page_size 500 request whose
  // events are the whole list)
  const fetch = c.slice(at, at + 400)
  const pages = /next_cursor|cursor|offset/.test(fetch)
  // the list's own block: a "Show more" control there
  const block = c.search(/className="timeless"/)
  const more = block >= 0 && /show more|load more/i.test(c.slice(block, block + 1500))
  const sized = /page_size:\s*[^,}]*without_time/.test(c)
  assert.ok(pages || more || sized,
    'the timeless list pages (cursor or offset), offers "Show more", or asks for without_time rows')
})

test('L8: the Workday labels its figure "Without a time (whole machine)"', () => {
  const c = code(read('../src/components/WorkdayPanel.jsx'))
  assert.ok(/Without a time \(whole machine\)/.test(c), 'WorkdayPanel says "Without a time (whole machine)"')
})
