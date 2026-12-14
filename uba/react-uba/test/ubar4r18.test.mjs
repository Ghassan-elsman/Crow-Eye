// Round UBA-R4, revision 18 (2026-12-03), item 7: a flagged carry-over is
// never hidden. Written by the round's test author, failing first against
// origin/ubar4 7efe608, before any fix; locked by uba/tests/UBAR4-LOCK.sha256;
// the terms are uba/tests/UBAR4-TEST-CONTRACT.md ("Revision 18"). A source
// check (no DOM here). Either the "Continuing from the day before" block opens
// when it holds a flagged row (suspicious or critical), or flagged rows show
// outside it.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const read = (p) => readFileSync(new URL(p, import.meta.url), 'utf8')
const STORY = read('../src/components/StorylineView.jsx')

function code(src) {
  return src.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:'"`])\/\/.*$/gm, '$1')
}

const FLAG = /suspicious|critical|flagged|isFlag|flag\(/

// The expression an identifier is defined as (const/let NAME = ...; or a function NAME), or ''.
function definition(src, name) {
  const m = src.match(new RegExp('(?:const|let|var)\\s+' + name + '\\s*=([\\s\\S]{0,600}?)(?:\\n\\s*\\n|;\\s*\\n)')) ||
    src.match(new RegExp('function\\s+' + name + '\\s*\\(([\\s\\S]{0,600}?)\\n\\}'))
  return m ? m[1] : ''
}

test('7: a flagged carry-over is never hidden inside the closed "Continuing from the day before" block', () => {
  const c = code(STORY)
  const at = c.indexOf('Continuing from the day before')
  assert.ok(at > 0, 'the story names the carry-over block')
  const open = c.lastIndexOf('<details', at)
  assert.ok(open >= 0 && at - open < 600, 'the block is a <details> element')
  const tag = c.slice(open, c.indexOf('>', open) + 1)

  // (a) the block opens when it holds a flagged row
  const attr = tag.match(/\bopen=\{([^}]*)\}/)
  let opens = false
  if (attr && !/^\s*false\s*$/.test(attr[1])) {
    const expr = attr[1]
    const names = expr.match(/[A-Za-z_$][\w$]*/g) || []
    opens = FLAG.test(expr) || names.some((n) => FLAG.test(definition(c, n)))
  }

  // (b) flagged rows never join the block: the loop that fills `carried` keeps them out
  const fill = c.indexOf('const carried = []')
  const done = fill >= 0 ? c.indexOf('carried }', fill) : -1
  const loop = fill >= 0 && done > fill ? c.slice(fill, done) : ''
  const push = loop.indexOf('carried.push(')
  const outside = push > 0 && FLAG.test(loop.slice(0, push)) && /place\.since/.test(loop.slice(0, push))

  assert.ok(opens || outside,
    'a carry-over rated suspicious or critical is hidden in the closed block: ' + tag)
})

test('7 guard: the block stays collapsed when it holds no flagged row', () => {
  const c = code(STORY)
  const at = c.indexOf('Continuing from the day before')
  const open = c.lastIndexOf('<details', at)
  const tag = c.slice(open, c.indexOf('>', open) + 1)
  assert.ok(!/\bopen(\s|>|=\{\s*true\s*\})/.test(tag), 'the block is always open: ' + tag)
})
