// D152-TL3/TL4: the artifacts lane's marks and links, made by the
// Timeline's own code.
//
// Usage: node d152tl3_lane_marks.mjs <react-timeline/src>   (JSON on stdin)
//
// Takes TimelineView.jsx's `addPoint` (and `markIdTail`) as written, and runs
// them with the real utils/formatters.js and utils/laneSources.js in scope;
// runs the real hooks/useLinks.js with a `react` whose useMemo just calls its
// function. No packages: everything else is plain ES modules. Rows are fed
// the way the lane's 5.1 loop feeds them: every getForensicTimestamps time
// they carry, except those laneSkipsTimestamp drops.
//
// Input, one of:
//   {"rows": [{"type", "p"}...]}                -> {"marks": [{i, type, field, ts, id}]}
//   {"data": {...}, "active": {...}, "range": [start, end]}
//        -> {"marks": [{row, type, field, ts, id}],
//            "links": [[{row, type, field, id}, {row, type, field, id}]...]}
//      `row` is "<data key>:<index>" (or "<data key>.<table>:<index>", as
//      for data.registry.bam) of the row a mark or link end comes from. The
//      marks pass the lane's own 5.1 dedupe: its `const sig = ...` as written.
//   {"rowKeyOf": [[type, p]...], "markIdTail": [[type, item, name]...]}
//        -> {"rowKeyOf": [...], "markIdTail": [...]}
// or {"error": "..."} when the Timeline's code cannot be found or run.
import { readFileSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const REACT = 'data:text/javascript,' + encodeURIComponent(
  'export const useMemo = (f) => f(); export const useCallback = (f) => f;'
  + ' export default { useMemo: (f) => f(), useCallback: (f) => f };');

registerHooks({
  resolve(specifier, context, next) {
    // useLinks' only package: its useMemo, run at once.
    if (specifier === 'react') return { url: REACT, shortCircuit: true };
    try {
      return next(specifier, context);
    } catch (e) {
      // Vite resolves `./formatters` to `./formatters.js`; Node does not.
      if (specifier.startsWith('.') && !/\.[cm]?jsx?$/.test(specifier)) {
        return next(`${specifier}.js`, context);
      }
      throw e;
    }
  },
});

const src = process.argv[2];
const out = (o) => process.stdout.write(JSON.stringify(o));

// The text of `lead ... { body }`: the body opens at the first '{' after
// `opener` ('=>' for an arrow function, ')' for a declaration).
function blockFrom(text, lead, opener, what) {
  const start = text.indexOf(lead);
  if (start < 0) throw new Error(`control: ${what} not found in TimelineView.jsx`);
  const open = text.indexOf('{', text.indexOf(opener, start));
  let depth = 0;
  for (let i = open; i < text.length; i++) {
    if (text[i] === '{') depth++;
    else if (text[i] === '}' && --depth === 0) return text.slice(start, i + 1) + ';';
  }
  throw new Error(`control: the end of ${what} not found`);
}

try {
  const formatters = await import(pathToFileURL(join(src, 'utils', 'formatters.js')).href);
  const lane = await import(pathToFileURL(join(src, 'utils', 'laneSources.js')).href);
  const view = readFileSync(join(src, 'components', 'TimelineView.jsx'), 'utf8');
  const pts = [];
  const scope = {
    ...formatters,
    ...lane,
    getName: (p) => formatters.getForensicName(p),
    searchMatch: () => ({ match: false }),
    pts,
  };
  const names = Object.keys(scope);
  const build = (body, name) => new Function(...names, `${body}\nreturn ${name};`)(...names.map((n) => scope[n]));

  const input = JSON.parse(readFileSync(0, 'utf8'));

  if (input.rowKeyOf || input.markIdTail) {
    const answer = {};
    if (input.rowKeyOf) answer.rowKeyOf = input.rowKeyOf.map(([t, p]) => lane.rowKeyOf(t, p));
    if (input.markIdTail) {
      const markIdTail = build(blockFrom(view, 'function markIdTail(', ')', 'markIdTail'), 'markIdTail');
      answer.markIdTail = input.markIdTail.map(([t, item, name]) => markIdTail(t, item, name));
    }
    out(answer);
  } else {
    const addPoint = build(blockFrom(view, 'const addPoint = (', '=>', 'addPoint'), 'addPoint');
    const feed = (p, type, tag) => {
      const made = [];
      formatters.getForensicTimestamps(p).forEach((tsInfo) => {
        if (lane.laneSkipsTimestamp(type, tsInfo.field)) return;
        const before = pts.length;
        addPoint(p, tsInfo.time, type, tsInfo.field);
        for (const m of pts.slice(before)) {
          made.push({ ...tag, type, field: tsInfo.field, ts: tsInfo.time, id: m.id });
        }
      });
      return made;
    };

    if (input.rows) {
      const marks = [];
      input.rows.forEach((row, i) => marks.push(...feed(row.p, row.type, { i })));
      out({ marks });
    } else {
      const { useLinks } = await import(pathToFileURL(join(src, 'hooks', 'useLinks.js')).href);
      const data = input.data;
      // A row's name: "<key>:<n>", or "<key>.<table>:<n>" one level down
      // (data.registry.<table>, data.amcache.<list>).
      const rowOf = new Map();
      for (const [key, val] of Object.entries(data)) {
        if (Array.isArray(val)) val.forEach((r, n) => rowOf.set(r, `${key}:${n}`));
        else if (val && typeof val === 'object') {
          for (const [sub, rows] of Object.entries(val)) {
            if (Array.isArray(rows)) rows.forEach((r, n) => rowOf.set(r, `${key}.${sub}:${n}`));
          }
        }
      }
      // The lane's own 5.1 dedupe: its `const sig = ...` as written.
      const at = view.indexOf('const sig =', view.indexOf('const processedSignatures', view.indexOf('const addPoint = (')));
      if (at < 0) throw new Error('control: the artifacts lane\'s `const sig =` not found');
      const sigOf = new Function(...names, 'src', 'tsInfo', 'p',
        `${view.slice(at, view.indexOf(';', at) + 1)}\nreturn sig;`);
      const seen = new Set();
      const marks = [];
      lane.laneVisibleSources(data, input.active).forEach((s) => {
        (Array.isArray(s.items) ? s.items : []).forEach((p) => {
          formatters.getForensicTimestamps(p).forEach((tsInfo) => {
            if (lane.laneSkipsTimestamp(s.type, tsInfo.field)) return;
            const sig = sigOf(...names.map((n) => scope[n]), s, tsInfo, p);
            if (seen.has(sig)) return;
            seen.add(sig);
            const before = pts.length;
            addPoint(p, tsInfo.time, s.type, tsInfo.field);
            for (const m of pts.slice(before)) {
              marks.push({ row: rowOf.get(p), type: s.type, field: tsInfo.field, ts: tsInfo.time, id: m.id });
            }
          });
        });
      });
      const [lo, hi] = input.range || [];
      const { links } = useLinks(data, input.active, lo, hi);
      const end = (ev) => ({ row: rowOf.get(ev.source) ?? null, type: ev.type, field: ev.field, id: ev.id });
      out({ marks, links: links.map((lk) => [end(lk.source), end(lk.target)]) });
    }
  }
} catch (e) {
  out({ error: String((e && e.stack) || e) });
}
