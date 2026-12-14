// The action groups (tokens.js ACTION_GROUPS): every rule's activity kind is
// listed in a group, so a new rule can never fall outside every Actions
// filter. The ids, words, order and lists are the Sentinel console's.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'
import {
  ACTION_GROUPS, groupOf, listedGroupOf, kindsOfGroups, groupsOn,
} from '../src/styles/tokens.js'

const here = dirname(fileURLToPath(import.meta.url))
const RULES = join(here, '..', '..', 'config', 'behavior_rules.json')
const rules = JSON.parse(readFileSync(RULES, 'utf8')).rules

test('the groups are Sentinel\'s, in its order', () => {
  assert.deepEqual(ACTION_GROUPS.map((g) => g.words),
    ['Sign-ins', 'Devices', 'Browser', 'Programs', 'Files', 'Network', 'AI agents', 'System'])
  assert.deepEqual(ACTION_GROUPS.map((g) => g.id),
    ['signins', 'devices', 'browser', 'programs', 'files', 'network', 'ai_agents', 'system'])
})

test('each group says what its Next step finds', () => {
  assert.deepEqual(ACTION_GROUPS.map((g) => g.next), ['Next sign-in', 'Next device', 'Next browser activity',
    'Next program', 'Next file activity', 'Next network activity', 'Next AI agent activity', 'Next system activity'])
})

test('every rule\'s activity is listed in a group, not only reached by the fall-through', () => {
  assert.ok(rules.length > 50, 'the rules file was read')
  const lost = [...new Set(rules.map((r) => r.activity))].filter((a) => listedGroupOf(a) === null)
  assert.deepEqual(lost, [], 'kinds in no group: ' + lost.join(', '))
})

test('a kind no list names falls to its family, else to System, at run time', () => {
  assert.equal(listedGroupOf('made_up_kind'), null)
  assert.equal(groupOf('made_up_kind'), 'system')
  assert.equal(listedGroupOf('file_wiped'), null)
  assert.equal(groupOf('file_wiped'), 'files')
  assert.equal(groupOf('network_tunnel'), 'network')
  assert.equal(groupOf(''), null)
})

test('a listed kind beats a prefix: a download is a Browser action, not a file one', () => {
  assert.equal(groupOf('file_download'), 'browser')
  assert.equal(groupOf('file_upload'), 'browser')
  assert.equal(groupOf('file_deleted'), 'files')
  assert.equal(groupOf('files_collected'), 'files')
  assert.equal(groupOf('network_share'), 'network')
  assert.equal(groupOf('ai_agent_command'), 'ai_agents')
  assert.equal(groupOf('logon'), 'signins')
  assert.equal(groupOf('usb_connected'), 'devices')
})

test('no kind is listed by two groups', () => {
  const seen = new Map()
  for (const g of ACTION_GROUPS) for (const k of g.kinds) {
    assert.ok(!seen.has(k), `${k} is in ${seen.get(k)} and ${g.id}`)
    seen.set(k, g.id)
  }
})

test('a group\'s kinds include the case\'s own kinds that fall in it', () => {
  const ks = kindsOfGroups(['files'], ['file_wiped', 'logon', 'odd_kind'])
  assert.ok(ks.includes('file_wiped'))
  assert.ok(ks.includes('folder_browsing'))
  assert.ok(ks.includes('local_search'))
  assert.ok(!ks.includes('logon'))
  assert.ok(!ks.includes('odd_kind'))
  assert.ok(kindsOfGroups(['system'], ['odd_kind']).includes('odd_kind'))
  assert.deepEqual(kindsOfGroups([], ['logon']), [])
})

test('a group is on only when the filter holds all of its kinds', () => {
  const seen = ['logon', 'file_opened']
  const signins = kindsOfGroups(['signins'], seen)
  assert.deepEqual(groupsOn(signins, seen), ['signins'])
  assert.deepEqual(groupsOn(signins.slice(1), seen), [])
  assert.deepEqual(groupsOn([], seen), [])
})
