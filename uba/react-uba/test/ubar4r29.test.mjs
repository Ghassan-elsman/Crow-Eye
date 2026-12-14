// Round UBA-R4, revision 29 (2026-12-04), item 7: the story's "Show more"
// for the rows without a time has a stale guard, so a response asked for an
// old filter never overwrites the new list (as the timed list's `load` does
// with its reqId). Written by the round's test author, failing first against
// dbca526, before any fix; locked by uba/tests/UBAR4-LOCK.sha256; the terms are
// uba/tests/UBAR4-TEST-CONTRACT.md ("Revision 29"). Source checks (no DOM
// here); the totals' half is uba/tests/test_ubar4r29.py's item 7.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const read = (p) => readFileSync(new URL(p, import.meta.url), 'utf8')

function code(src) {
  return src.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:'"`])\/\/.*$/gm, '$1')
}

// the body of `const showMoreTimeless = useCallback(...)`, up to its deps list
function showMoreBody(c) {
  const at = c.search(/const\s+showMoreTimeless\s*=/)
  if (at < 0) return ''
  const end = c.indexOf('}, [', at)
  return c.slice(at, end > at ? end : at + 800)
}

test('7: "Show more" drops a response asked for an older filter', () => {
  const c = code(read('../src/components/StorylineView.jsx'))
  const body = showMoreBody(c)
  assert.ok(body, 'StorylineView defines showMoreTimeless')
  assert.ok(/\.current\b/.test(body) && /(!==|===)/.test(body),
    'showMoreTimeless compares a request ref (a .current id or key) before it sets the list')
})

test('7: the first timeless page and a filter change bump the same guard', () => {
  const c = code(read('../src/components/StorylineView.jsx'))
  const body = showMoreBody(c)
  const ref = (body.match(/\b([A-Za-z_$][\w$]*)\.current\b/) || [])[1]
  assert.ok(ref, 'showMoreTimeless reads a ref')
  const uses = c.split(new RegExp('\\b' + ref + '\\.current\\b')).length - 1
  assert.ok(uses >= 3, 'the ref is set when the filter changes and read by both the first page and "Show more"')
})
