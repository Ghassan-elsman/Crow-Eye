// Round UBA-R2, revision 12 (2026-12-01), the lead's ruling 5, the desktop's
// page: actor_type is compared as the engine's models.is_user_type compares
// it in replay.js personOf (~53) and tokens.js displayUser (~461).
// Re-owned 2026-12-01 (revision 14): this said "trimmed of any whitespace,
// any case"; the one meaning is revision 13's L4 (the Unicode White_Space
// characters trimmed, ASCII lower-casing), and every revision-12 spelling
// below is a User under it. Written by the round's test author before the
// fix, on EXE ubar2-tests14 from ubar2l fa5cfb1; locked by
// uba/tests/UBAR2-LOCK.sha256; the terms are the round's contract,
// "Revision 12".
// Revision 13 (2026-12-01, EXE ubar2-tests15 from ubar2l 7691c741a): the
// tests after "Revision 13" below (rulings L4 and L5), the contract's
// "Revision 13". Revision 14 (2026-12-01, EXE ubar2-tests16 from ubar2l
// f4df2b468): the tests after "Revision 14" below (rulings F5 and F8).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'
import { personOf, personLanes } from '../src/replay.js'
import { displayUser, isUserType } from '../src/styles/tokens.js'
import * as TOKENS from '../src/styles/tokens.js'

const here = dirname(fileURLToPath(import.meta.url))

const SPELLINGS = ['User', 'user', ' User ', 'USER', '\tuser\n', 'user\n', '\xa0user']
const ev = (actorType) => ({
  event_id: 'e1', ts_start: '2026-06-13 16:00:00', activity: 'file_created', actor_type: actorType,
  actor_name: 'alice', actor_sid: 'S-1-5-21-1-2-3-1001',
})

test('r12-5 the replay names the person of a User row in any spelling', () => {
  for (const t of SPELLINGS) {
    const p = personOf(ev(t))
    assert.ok(p, JSON.stringify(t))
    assert.equal(p.key, 'sid:S-1-5-21-1-2-3-1001', JSON.stringify(t))
    assert.equal(p.words, 'alice')
  }
  const lanes = personLanes(SPELLINGS.map(ev))
  assert.deepEqual(lanes.map((l) => l.key), ['sid:S-1-5-21-1-2-3-1001'], JSON.stringify(lanes))
})

test('r12-5 the card shows a User row as the definitive user in any spelling', () => {
  for (const t of SPELLINGS) {
    const u = displayUser(ev(t))
    assert.equal(u.basis, 'definitive', JSON.stringify(t))
    assert.equal(u.text, 'alice')
  }
})

test('r12-5 the premise: a System row is not a person', () => {
  assert.equal(personOf({ ...ev('System'), actor_name: 'SYSTEM' }), null)
  assert.equal(displayUser({ actor_type: 'System', actor_name: '' }).basis, 'system')
})

// == Revision 13 (2026-12-01), the lead's rulings L4 and L5 ====================================================
// L4: ONE meaning of "user", the same in Python and JS: trim the characters of the Unicode White_Space property
// only (U+0085 among them; never U+001C..U+001F or U+FEFF, which String.prototype.trim takes), then compare with
// ASCII-only lower-casing. The same table is in the desktop's uba/tests/test_ubar2.py and Sentinel's
// tests/test_ubar2.py.
const USER_YES = ['User', 'user', ' USER ', '\tuser\n', 'user\n', '\xa0user', 'user\u0085', 'USER\u3000',
  '\u2028user\u2029', '\u1680user\u202f', '\u2003User\u205f', '\u000buser\u000c\r', '\u2000user\u200a']
const USER_NO = ['u\u017fer', 'U\u017fER', 'user\u200b', '\u200duser', 'users', 'UserX', '\ufeffuser', 'user\u001c',
  '\u001fuser', 'u\u0307ser', 'System', '\u0130user', 'user\xad', '', null, 'Application', 'us er']

test('r13-l4 isUserType, personOf and displayUser give the one meaning of "user"', () => {
  const wrong = []
  for (const t of USER_YES) {
    if (isUserType(t) !== true) wrong.push(['isUserType', t, 'should be a User'])
    if (!personOf(ev(t))) wrong.push(['personOf', t, 'should be a User'])
    if (displayUser(ev(t)).basis !== 'definitive') wrong.push(['displayUser', t, 'should be a User'])
  }
  for (const t of USER_NO) {
    if (isUserType(t)) wrong.push(['isUserType', t, 'is no User'])
    if (personOf(ev(t))) wrong.push(['personOf', t, 'is no User'])
    if (displayUser(ev(t)).basis === 'definitive') wrong.push(['displayUser', t, 'is no User'])
  }
  assert.deepEqual(wrong, [], JSON.stringify(wrong))
})

// L5: the card's pill and the evidence modal look ACTOR_STYLE up through the normaliser, and displayUser compares
// System and Application through it too: a ' user ' row shows the person pill (ACTOR_STYLE.User), never
// 'Unattributed', and a ' system ' row is the System's.
test('r13-l5 displayUser reads System and Application in any spelling', () => {
  for (const t of ['System', ' system ', 'SYSTEM\n', '\xa0System']) {
    assert.equal(displayUser({ actor_type: t, actor_name: '' }).basis, 'system', JSON.stringify(t))
  }
  for (const t of ['Application', ' application ', 'APPLICATION\t']) {
    const u = displayUser({ actor_type: t, actor_name: 'helper.exe' })
    assert.equal(u.basis, 'app', JSON.stringify(t))
    assert.equal(u.text, 'helper.exe')
  }
})

test('r13-l5 no card or modal looks ACTOR_STYLE up by the raw actor_type, no exact actor_type compare is left', () => {
  const src = (p) => readFileSync(join(here, '..', 'src', p), 'utf8')
  const found = []
  for (const p of ['components/ActivityCard.jsx', 'components/EvidenceModal.jsx']) {
    src(p).split('\n').forEach((line, i) => {
      if (/ACTOR_STYLE\[\s*[\w.?]*actor_type\s*\]/.test(line)) found.push(`${p}:${i + 1} ${line.trim()}`)
    })
  }
  src('styles/tokens.js').split('\n').forEach((line, i) => {
    if (/actor_type\s*[!=]==?\s*['"]/.test(line)) found.push(`styles/tokens.js:${i + 1} ${line.trim()}`)
  })
  assert.deepEqual(found, [])
})

// == Revision 14 (2026-12-01), the lead's rulings F5 and F8 ====================================================
// F8: every actor_type compare (User, System, Application) goes through ONE normaliser, actorTypeKey: the
// canonical key in any spelling the White_Space trim and ASCII lower-casing allow, null otherwise. The same
// table is in the desktop's uba/tests/test_ubar2.py, Sentinel's tests/test_ubar2.py and its console's
// live/ubar2.test.mjs (the kind compared case-insensitively with the key returned).
const KINDS = [
  ['user', USER_YES],
  ['system', ['System', ' system ', 'SYSTEM\n', '\xa0System', 'system\u0085', 'SYSTEM\u3000', '\u2028system']],
  ['application', ['Application', ' application ', 'APPLICATION\t', 'application\u0085']],
  [null, ['system\u001c', '\u001csystem', '\ufeffsystem', '\u017fystem', 'Systems', 'Service', 'constructor',
    '__proto__', '', null, 'users', 'user\u001c', '\ufeffuser', 'u\u017fer', '\u0130user', 'user\xad',
    'us er', 'Sys tem', 'applications']],
]
const kindOf = (k) => (k === null || k === undefined ? null : String(k).toLowerCase())

test('r14-f8 actorTypeKey: the canonical key or null, the same table as Python', () => {
  const wrong = []
  for (const [kind, spellings] of KINDS) {
    for (const t of spellings) {
      const got = kindOf(TOKENS.actorTypeKey(t))
      if (got !== kind) wrong.push([t, kind, got])
    }
  }
  assert.deepEqual(wrong, [], JSON.stringify(wrong))
})

test('r14-f8 displayUser reads System and Application through it ("system\\x1c" is none, "system\\x85" is System)', () => {
  const wrong = []
  for (const [kind, spellings] of KINDS) {
    for (const t of spellings) {
      const basis = displayUser({ actor_type: t, actor_name: 'x.exe' }).basis
      const want = { user: 'definitive', system: 'system', application: 'app' }[kind] || 'none'
      if (basis !== want) wrong.push([t, want, basis])
    }
  }
  assert.deepEqual(wrong, [], JSON.stringify(wrong))
})

// F5: the card's and the modal's pill, behaviourally: actorStyleOf gives ACTOR_STYLE's entry for every
// spelling of the table; anything of no kind ('Service', 'constructor', '__proto__', '') is 'Unattributed'.
test('r14-f5 actorStyleOf gives the pill of every spelling', () => {
  const S = TOKENS.ACTOR_STYLE
  assert.equal(TOKENS.actorStyleOf(' user '), S.User)
  assert.equal(TOKENS.actorStyleOf('USER'), S.User)
  assert.equal(TOKENS.actorStyleOf(' system '), S.System)
  assert.equal(TOKENS.actorStyleOf('APPLICATION\t'), S.Application)
  for (const t of ['Service', 'constructor', '__proto__', '', null, undefined, 'toString']) {
    assert.equal(TOKENS.actorStyleOf(t), S[''], JSON.stringify(t))
  }
  const want = { user: S.User, system: S.System, application: S.Application }
  for (const [kind, spellings] of KINDS) {
    for (const t of spellings) assert.equal(TOKENS.actorStyleOf(t), want[kind] || S[''], JSON.stringify(t))
  }
})

test('r14-f5 the card and the modal take their pill from actorStyleOf', () => {
  for (const p of ['components/ActivityCard.jsx', 'components/EvidenceModal.jsx']) {
    const text = readFileSync(join(here, '..', 'src', p), 'utf8')
    assert.ok(/actorStyleOf\(\s*\w+\??\.actor_type\s*\)/.test(text), p)
  }
})
