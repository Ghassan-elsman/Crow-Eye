// THE FULL EDITION'S VIEWS AND LINES (round D152-SLIM3): React components in
// ./components/private/ (the manifest uba/PRIVATE_MODULES.txt names the
// folder), found by Vite at build time. A copy without the folder - the
// desktop's slim edition, or a test bundle - finds none, and each caller
// draws without them. Looked up when drawn, never when a module loads.

function found() {
  try {
    return import.meta.glob('./components/private/*.jsx', { eager: true })
  } catch (e) {
    return {}
  }
}

const VIEWS = found()

// The named export `name` of the full edition's components, or null.
export function editionPart(name) {
  for (const mod of Object.values(VIEWS)) {
    if (mod && mod[name]) return mod[name]
  }
  return null
}

// The view a private module opens under `id` (its VIEW_ID), or null.
export function editionView(id) {
  const mod = Object.values(VIEWS).find((m) => m && m.VIEW_ID === id)
  return (mod && mod.default) || null
}
