// The activity icons (src/components/activityIcons.js, 2026-11-12: bold
// shapes + group colour): every kind an action group lists has its own
// drawing, on a tile in its group's colour; a kind with no drawing wears its
// group's tile and a generic glyph; an analyst's rule wears its activity's
// group tile; and the tile colours are the list that passed the dataviz
// validator (validate_palette.js) in both modes.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  ACTIVITY_ICONS, GROUP_TILE, FALLBACK_ICONS, USER_RULE_ICONS, activityIconMarkup,
} from '../src/components/activityIcons.js'
import { ACTION_GROUPS, groupOf } from '../src/styles/tokens.js'

// The list validate_palette.js passed, in the groups' order, dark (#070911,
// #0d121f, #1a1d24) and light (#ffffff, #f6f7f9): adjacent CVD 12.9, normal
// 20.8. A changed tile is a new palette: validate it again, then change this.
const VALIDATED = ['#b18334', '#8056a0', '#249e02', '#bb68bb', '#a74f21', '#00a084', '#8455f8', '#6e7604']
const RESERVED = ['#ff3b56', '#ff2020', '#4f8eff', '#22d3ee', '#e879f9', '#525b72', '#2861eb', '#00ff9c', '#34e0a1',
  '#ffb020', '#f0a93b', '#367f96', '#fb5c34', '#ff4d8d', '#7c8592', '#a78bfa']

const tileOf = (markup) => {
  const m = /^<rect width="24" height="24" rx="5" fill="(#[0-9a-f]{6})"\/>/.exec(markup)
  return m ? m[1] : null
}
const lum = (hex) => {
  const c = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
    .map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
  return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
}
const contrast = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05) }

// what the tests check, as functions, so each negative case runs the same check
export function kindsWithoutIcon(groups, icons) {
  return groups.flatMap((g) => g.kinds).filter((k) => !Object.prototype.hasOwnProperty.call(icons, k))
}
export function tilesOffGroup(groups, icons, tiles) {
  const out = []
  for (const g of groups) for (const k of g.kinds) {
    if (icons[k] !== undefined && tileOf(icons[k]) !== tiles[g.id]) out.push(`${k}: ${tileOf(icons[k])}, ${g.id} is ${tiles[g.id]}`)
  }
  return out
}

test('every kind an action group lists has a drawing of its own', () => {
  assert.deepEqual(kindsWithoutIcon(ACTION_GROUPS, ACTIVITY_ICONS), [])
  assert.ok(ACTION_GROUPS.flatMap((g) => g.kinds).length >= 69, 'the groups were read')
})

test('a kind the groups list but nobody drew fails (negative case)', () => {
  const groups = ACTION_GROUPS.map((g) => (g.id === 'browser' ? { ...g, kinds: [...g.kinds, 'audit_new_kind'] } : g))
  assert.deepEqual(kindsWithoutIcon(groups, ACTIVITY_ICONS), ['audit_new_kind'])
})

test('every drawing sits on its group\'s tile', () => {
  assert.deepEqual(tilesOffGroup(ACTION_GROUPS, ACTIVITY_ICONS, GROUP_TILE), [])
  for (const [k, m] of Object.entries(ACTIVITY_ICONS)) assert.ok(tileOf(m), k + ' starts with its tile')
  assert.equal(tileOf(ACTIVITY_ICONS.user_rule), GROUP_TILE.system)
})

test('a drawing on another group\'s tile fails (negative case)', () => {
  const icons = { ...ACTIVITY_ICONS, logon: ACTIVITY_ICONS.logon.replace(GROUP_TILE.signins, GROUP_TILE.files) }
  assert.deepEqual(tilesOffGroup(ACTION_GROUPS, icons, GROUP_TILE), [`logon: ${GROUP_TILE.files}, signins is ${GROUP_TILE.signins}`])
})

test('kinds of one group are told apart by their shape, not only the tile', () => {
  for (const g of ACTION_GROUPS) {
    const glyphs = g.kinds.map((k) => ACTIVITY_ICONS[k].replace(/^<rect[^>]*\/>/, '').replaceAll(GROUP_TILE[g.id], 'T'))
    assert.equal(new Set(glyphs).size, glyphs.length, g.id + ' has two kinds with one shape')
  }
})

test('the tile colours are the list the validator passed, one per group, in the groups\' order', () => {
  assert.deepEqual(ACTION_GROUPS.map((g) => GROUP_TILE[g.id]), VALIDATED)
  assert.deepEqual(Object.keys(GROUP_TILE), ACTION_GROUPS.map((g) => g.id))
  assert.equal(new Set(VALIDATED).size, 8)
})

test('the white glyph reads on every tile (3:1) and no tile is a reserved colour', () => {
  for (const c of VALIDATED) {
    assert.ok(contrast('#ffffff', c) >= 3.3, c + ' white ' + contrast('#ffffff', c).toFixed(2))
    for (const s of ['#070911', '#0d121f', '#1a1d24', '#ffffff']) assert.ok(contrast(c, s) >= 3, c + ' on ' + s)
    assert.ok(!RESERVED.includes(c), c + ' is a reserved colour')
  }
  // negative case: the selection blue would pass contrast but is reserved
  assert.ok(RESERVED.includes('#2861eb'))
  assert.ok(contrast('#ffffff', '#00e5ff') < 3, 'a pale tile fails the glyph contrast')
})

test('a kind with no drawing wears its group\'s tile and the generic glyph', () => {
  assert.equal(activityIconMarkup('file_wiped', groupOf('file_wiped')), FALLBACK_ICONS.files)
  assert.equal(activityIconMarkup('network_tunnel', groupOf('network_tunnel')), FALLBACK_ICONS.network)
  assert.equal(activityIconMarkup('made_up_kind', groupOf('made_up_kind')), FALLBACK_ICONS.system)
  assert.equal(activityIconMarkup('anything', 'no_such_group'), FALLBACK_ICONS.system)
  assert.equal(activityIconMarkup(undefined, null), FALLBACK_ICONS.system)
  for (const g of ACTION_GROUPS) assert.equal(tileOf(FALLBACK_ICONS[g.id]), GROUP_TILE[g.id], g.id)
  assert.equal(new Set(Object.values(FALLBACK_ICONS).map((m) => m.replace(/^<rect[^>]*\/>/, ''))).size, 1, 'one generic glyph')
  // negative case: a drawn kind never falls back
  assert.notEqual(activityIconMarkup('logon', 'signins'), FALLBACK_ICONS.signins)
  assert.equal(activityIconMarkup('logon', 'signins'), ACTIVITY_ICONS.logon)
})

test('an inherited name is no drawing (SEC-H11)', () => {
  for (const k of ['constructor', '__proto__', 'toString', 'hasOwnProperty']) {
    assert.equal(typeof activityIconMarkup(k, groupOf(k)), 'string', k)
    assert.equal(activityIconMarkup(k, groupOf(k)), FALLBACK_ICONS.system, k)
  }
  assert.equal(activityIconMarkup('logon', 'constructor'), ACTIVITY_ICONS.logon)
})

test('an analyst\'s rule wears the rule glyph on its activity\'s group tile', () => {
  assert.equal(activityIconMarkup('logon', 'signins', true), USER_RULE_ICONS.signins)
  assert.equal(tileOf(USER_RULE_ICONS.files), GROUP_TILE.files)
  assert.equal(activityIconMarkup('x', undefined, true), USER_RULE_ICONS.system)
})

test('the drawings are static: no template holes, no script, no handler', () => {
  for (const m of [...Object.values(ACTIVITY_ICONS), ...Object.values(FALLBACK_ICONS), ...Object.values(USER_RULE_ICONS)]) {
    assert.ok(!/\$\{|<script|\son\w+=|javascript:|href=/i.test(m), m.slice(0, 80))
  }
})
