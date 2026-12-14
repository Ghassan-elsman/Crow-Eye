/* Round D152-DAYBARS: a small stand-in for 'react' that runs a component's hooks and effects in
   Node with no DOM, so FilterBar's real code can be driven with fake timers: typed into, its chips
   and Reset all clicked, and its filters read after its debounce has run.

   Not a test module (npm test runs test/*.test.mjs): daybars.test.mjs bundles src/ with rolldown
   and resolves 'react' and 'react/jsx-runtime' here. It renders every function component on each
   update (hooks keyed by the component's place in the tree), runs effects after each render
   (cleanups first, as React does) and batches the state set inside act(). Host elements become
   plain nodes ({type, props, children}) to search and click. Locked by
   uba/tests/D152-DAYBARS-LOCK.sha256; the terms are uba/tests/D152-DAYBARS-TEST-CONTRACT.md. */

const EL = Symbol.for('daybars.element')
export const Fragment = Symbol.for('daybars.fragment')
export const StrictMode = Fragment
export const Suspense = Fragment
export const version = '19.0.0-daybars'

function element(type, props, key) {
  return { $$typeof: EL, type, props, key: key === undefined || key === null ? null : String(key) }
}

export function jsx(type, config, maybeKey) {
  const props = { ...(config || {}) }
  let key = maybeKey
  if (props.key !== undefined) { if (key === undefined) key = props.key; delete props.key }
  return element(type, props, key)
}
export const jsxs = jsx
export const jsxDEV = jsx

export function createElement(type, config, ...children) {
  const props = { ...(config || {}) }
  const key = props.key
  delete props.key
  if (children.length === 1) props.children = children[0]
  else if (children.length > 1) props.children = children
  return element(type, props, key)
}
export function cloneElement(el, config, ...children) {
  const next = createElement(el.type, { ...el.props, key: el.key, ...(config || {}) }, ...children)
  if (!children.length && el.props.children !== undefined && !(config && 'children' in config)) {
    next.props.children = el.props.children
  }
  return next
}
export function isValidElement(x) { return Boolean(x && x.$$typeof === EL) }

export function createContext(defaultValue) {
  const ctx = { $$context: true, _dv: defaultValue }
  ctx.Provider = { $$provider: ctx }
  ctx.Consumer = { $$consumer: ctx }
  return ctx
}
export function memo(component) { return component }
export function forwardRef(render) {
  const f = (props) => render(props, props.ref === undefined ? null : props.ref)
  Object.defineProperty(f, 'name', { value: render.name || 'ForwardRef' })
  return f
}
export function startTransition(fn) { fn() }

const flat = (c, out = []) => {
  if (Array.isArray(c)) c.forEach((x) => flat(x, out))
  else if (c !== null && c !== undefined && typeof c !== 'boolean') out.push(c)
  return out
}
export const Children = {
  toArray: (c) => flat(c),
  map: (c, fn) => flat(c).map(fn),
  forEach: (c, fn) => { flat(c).forEach(fn) },
  count: (c) => flat(c).length,
  only: (c) => { const a = flat(c); if (a.length !== 1) throw new Error('Children.only'); return a[0] },
}

export class Component {
  constructor(props) { this.props = props }
}

// ------------------------------------------------------------------ the renderer
const instances = new Map()
let visited = null
let current = null
let ctxStack = []
let effects = []
let rootEl = null
let tree = []
let batch = 0
let dirty = false
let flushing = false
let ids = 0
let renders = 0

function hook() {
  if (!current) throw new Error('a hook was called outside a component')
  const i = current.i++
  return [current.inst.hooks, i]
}

function changed(prev, next) {
  if (!prev || !next || prev.length !== next.length) return true
  return next.some((v, i) => !Object.is(v, prev[i]))
}

function schedule() {
  dirty = true
  if (batch === 0 && !flushing) flush()
}

export function useState(init) {
  const [hooks, i] = hook()
  if (!hooks[i]) {
    const h = { v: typeof init === 'function' ? init() : init }
    h.set = (a) => {
      const nv = typeof a === 'function' ? a(h.v) : a
      if (!Object.is(nv, h.v)) { h.v = nv; schedule() }
    }
    hooks[i] = h
  }
  return [hooks[i].v, hooks[i].set]
}

export function useReducer(reducer, initArg, init) {
  const [hooks, i] = hook()
  if (!hooks[i]) {
    const h = { v: init ? init(initArg) : initArg }
    h.dispatch = (action) => {
      const nv = h.reducer(h.v, action)
      if (!Object.is(nv, h.v)) { h.v = nv; schedule() }
    }
    hooks[i] = h
  }
  hooks[i].reducer = reducer
  return [hooks[i].v, hooks[i].dispatch]
}

export function useRef(init) {
  const [hooks, i] = hook()
  if (!hooks[i]) hooks[i] = { current: init }
  return hooks[i]
}

export function useMemo(fn, deps) {
  const [hooks, i] = hook()
  if (!hooks[i] || deps === undefined || deps === null || changed(hooks[i].deps, deps)) {
    hooks[i] = { v: fn(), deps }
  }
  return hooks[i].v
}
export function useCallback(fn, deps) { return useMemo(() => fn, deps) }

function effect(fn, deps) {
  const [hooks, i] = hook()
  const h = hooks[i] || (hooks[i] = { deps: null, cleanup: null, mounted: false })
  if (!h.mounted || deps === undefined || deps === null || changed(h.deps, deps)) {
    h.mounted = true
    h.deps = deps
    effects.push({ h, fn })
  }
}
export function useEffect(fn, deps) { effect(fn, deps) }
export function useLayoutEffect(fn, deps) { effect(fn, deps) }
export function useInsertionEffect(fn, deps) { effect(fn, deps) }
export function useImperativeHandle(ref, create, deps) {
  effect(() => {
    if (typeof ref === 'function') { ref(create()); return () => ref(null) }
    if (ref) { ref.current = create(); return () => { ref.current = null } }
    return undefined
  }, deps)
}
export function useEffectEvent(fn) {
  const [hooks, i] = hook()
  if (!hooks[i]) { const h = {}; h.call = (...a) => h.fn(...a); hooks[i] = h }
  hooks[i].fn = fn
  return hooks[i].call
}

export function useContext(ctx) {
  for (let k = ctxStack.length - 1; k >= 0; k -= 1) if (ctxStack[k].ctx === ctx) return ctxStack[k].value
  return ctx._dv
}
export function use(x) {
  if (x && x.$$context) return useContext(x)
  throw new Error('use() of a promise is not supported here')
}
export function useId() {
  const [hooks, i] = hook()
  if (!hooks[i]) hooks[i] = { v: ':d' + (ids += 1) + ':' }
  return hooks[i].v
}
export function useSyncExternalStore(subscribe, getSnapshot) { return getSnapshot() }
export function useTransition() { return [false, (fn) => fn()] }
export function useDeferredValue(v) { return v }
export function useDebugValue() {}
export function useOptimistic(v) { return [v, () => {}] }

function renderNode(node, path) {
  if (node === null || node === undefined || typeof node === 'boolean') return []
  if (typeof node === 'string' || typeof node === 'number' || typeof node === 'bigint') return [String(node)]
  if (Array.isArray(node)) {
    return node.flatMap((n, k) => renderNode(n, path + '/' + (n && n.key != null ? 'k' + n.key : 'i' + k)))
  }
  if (node.$$typeof !== EL) throw new Error('not a renderable node: ' + String(node))
  const { type, props } = node
  if (typeof type === 'string') {
    const { children, ...rest } = props
    return [{ type, props: rest, children: renderNode(children, path + '/' + type) }]
  }
  if (type === Fragment) return renderNode(props.children, path + '/f')
  if (type && (type.$$provider || type.$$context)) {
    const ctx = type.$$provider || type
    ctxStack.push({ ctx, value: props.value })
    try { return renderNode(props.children, path + '/p') } finally { ctxStack.pop() }
  }
  if (type && type.$$consumer) return renderNode(props.children(useContext(type.$$consumer)), path + '/c')
  if (typeof type === 'function') {
    if (type.prototype && type.prototype instanceof Component) throw new Error('class components are not supported')
    const p = path + ':' + (type.name || 'anonymous')
    let inst = instances.get(p)
    if (!inst || inst.type !== type) { inst = { type, hooks: [] }; instances.set(p, inst) }
    visited.add(p)
    const saved = current
    current = { inst, i: 0 }
    let out
    try { out = type(props) } finally { current = saved }
    return renderNode(out, p)
  }
  throw new Error('unknown element type: ' + String(type))
}

function renderRoot() {
  visited = new Set()
  effects = []
  ctxStack = []
  tree = renderNode(rootEl, 'root')
  renders += 1
  for (const [p, inst] of [...instances]) {
    if (visited.has(p)) continue
    for (const h of inst.hooks) if (h && typeof h.cleanup === 'function') { const c = h.cleanup; h.cleanup = null; c() }
    instances.delete(p)
  }
  const run = effects
  effects = []
  for (const e of run) if (typeof e.h.cleanup === 'function') { const c = e.h.cleanup; e.h.cleanup = null; c() }
  for (const e of run) { const r = e.fn(); e.h.cleanup = typeof r === 'function' ? r : null }
}

function flush() {
  flushing = true
  try {
    let n = 0
    while (dirty) {
      dirty = false
      if ((n += 1) > 100) throw new Error('more than 100 renders in a row: an update loop')
      renderRoot()
    }
  } finally {
    flushing = false
  }
}

// Mount an element as the root (anything mounted before is unmounted first).
export function mount(el) {
  unmount()
  rootEl = el
  dirty = true
  act(() => {})
  return () => tree
}

export function unmount() {
  for (const inst of instances.values()) {
    for (const h of inst.hooks) if (h && typeof h.cleanup === 'function') { const c = h.cleanup; h.cleanup = null; c() }
  }
  instances.clear()
  rootEl = null
  tree = []
}

// Run fn (an event, a timer tick) with its state set batched, then render until settled.
export function act(fn) {
  batch += 1
  try { fn() } finally { batch -= 1 }
  if (batch === 0) flush()
}

export function currentTree() { return tree }
export function renderCount() { return renders }

// ------------------------------------------------------------------ reading the tree
export function findAll(nodes, pred, out = []) {
  for (const n of nodes || []) {
    if (n && typeof n === 'object') {
      if (pred(n)) out.push(n)
      findAll(n.children, pred, out)
    }
  }
  return out
}

export function textOf(n) {
  if (typeof n === 'string') return n
  return (n.children || []).map(textOf).join('')
}

export function hasClass(n, c) {
  return typeof n.props.className === 'string' && n.props.className.split(/\s+/).includes(c)
}
