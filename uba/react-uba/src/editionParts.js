// THE FULL EDITION'S PARTS (round D152-SLIM3): its words, its lanes' names and
// the lines it reads off a row live in ./components/private/ (the manifest
// uba/PRIVATE_MODULES.txt names the folder). Each .js module there exports
// EDITION_PARTS; this module merges them. Vite finds them at build time; under
// Node (the tests, which import src/ directly) they are read from the folder.
// A copy without the folder is the slim edition: no part is present, and each
// reader falls back to its slim words.
//
// Never slim by accident (round D152-SLIM4): while the folder is there, a part
// that fails to load throws - it never reads as the slim edition. Vite fails
// the build on a broken part the same way.
//
// The Node it needs (round D152-SLIM5): Node 20.16 (20.x) or 22.3 and later,
// the ones with process.getBuiltinModule (package.json "engines"). An older
// Node gets a clear upgrade message, in a full or a public checkout alike;
// nothing here probes the folder another way.
//
// The modules found here import nothing, so no part ever waits on a module
// that waits on it.

const FOLDER = './components/private/'

function fromFolder() {
  // Node only: process.getBuiltinModule reads the folder beside this file
  const proc = globalThis.process
  if (!proc || !proc.versions || !proc.versions.node) return {}
  const here = import.meta.url
  if (!String(here).startsWith('file:')) return {}
  if (typeof proc.getBuiltinModule !== 'function') {
    throw new Error('editionParts.js needs Node 20.16 (20.x) or Node 22.3 and later; this is Node '
      + proc.version + ', which has no process.getBuiltinModule to read ' + FOLDER
      + '. Upgrade Node (package.json "engines": >=20.16 <21 || >=22.3).')
  }
  const fs = proc.getBuiltinModule('fs')
  const url = proc.getBuiltinModule('url')
  const mod = proc.getBuiltinModule('module')
  const dir = url.fileURLToPath(new URL(FOLDER, here))
  if (!fs.existsSync(dir)) return {}
  const load = mod.createRequire(here)
  const out = {}
  for (const name of fs.readdirSync(dir).sort()) {
    if (!name.endsWith('.js')) continue
    try {
      out[name] = load(url.fileURLToPath(new URL(FOLDER + name, here)))
    } catch (e) {
      throw new Error('editionParts.js: the full edition\'s part ' + FOLDER + name + ' did not load: '
        + String((e && e.message) || e))
    }
  }
  if (!Object.keys(out).length) {
    throw new Error('editionParts.js: ' + FOLDER + ' holds no part (.js) of the full edition')
  }
  return out
}

function found() {
  // Vite replaces import.meta.glob at build time; under Node it is not a
  // function, and the folder is read instead
  let glob = null
  try {
    glob = import.meta.glob('./components/private/*.js', { eager: true })
  } catch (e) {
    glob = null
  }
  return glob || fromFolder()
}

function merged(mods) {
  const out = {}
  for (const key of Object.keys(mods || {}).sort()) {
    const parts = mods[key] && mods[key].EDITION_PARTS
    if (!parts) continue
    for (const [k, v] of Object.entries(parts)) {
      out[k] = k === 'words' ? { ...(out.words || {}), ...v } : v
    }
  }
  return Object.freeze(out)
}

export const PARTS = merged(found())

// Whether the full edition's parts are in this build.
export const HAS_FULL = Object.keys(PARTS).length > 0

// One of the full edition's words, or the slim words given.
export function word(key, slimWords) {
  const w = PARTS.words && PARTS.words[key]
  return typeof w === 'string' ? w : slimWords
}

// One of the full edition's readings (a function), or null.
export function part(key) {
  return typeof PARTS[key] === 'function' ? PARTS[key] : null
}
