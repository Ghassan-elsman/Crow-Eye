// Round UBA-R4, revision 25 (2026-12-04), H4: the desktop's story tiles and
// Workday panel show the rows without a time apart, "Without a time: N" when
// N > 0, from the summary's and the Workday's without_time. Written by the
// round's test author, failing first against 943ecc3, before any fix; locked
// by uba/tests/UBAR4-LOCK.sha256; the terms are uba/tests/UBAR4-TEST-CONTRACT.md
// ("Revision 25"). Source checks (no DOM here); the server's half is
// uba/tests/test_ubar4r25.py's H4.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const read = (p) => readFileSync(new URL(p, import.meta.url), 'utf8')

function code(src) {
  return src.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:'"`])\/\/.*$/gm, '$1')
}

test('H4: the story tiles show "Without a time" from the summary', () => {
  const c = code(read('../src/components/StorylineView.jsx'))
  assert.ok(/Without a time/.test(c), 'StorylineView says "Without a time"')
  assert.ok(/without_time/.test(c), 'it reads the summary\'s without_time')
})

test('H4: the Workday panel shows "Without a time" from its numbers', () => {
  const c = code(read('../src/components/WorkdayPanel.jsx'))
  assert.ok(/Without a time/i.test(c), 'WorkdayPanel says "Without a time"')
  assert.ok(/without_time/.test(c), 'it reads numbers.without_time')
})
