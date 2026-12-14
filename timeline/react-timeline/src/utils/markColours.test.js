// Every artifacts-lane mark wears its pill's colour, and no artifact family is
// red: red means urgent and nothing else. BAM, UserAssist, RunMRU and Recycle
// Bin marks were filled #ef4444 while the BAM pill was orange, and the Recycle
// Bin pill itself was red.
import { describe, expect, it } from 'vitest';
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { cwd } from 'node:process';
import { ARTIFACT_CONFIG } from './formatters';
import { laneArtifactSources, pillOf, pillColourOf } from './laneSources';
// TimelineView.jsx's own text (Vite's ?raw), for forensicMap as written.
import VIEW from '../components/TimelineView.jsx?raw';
// Every stylesheet's text, for its colour tokens. Read from disk: vitest hands
// CSS imports over empty, ?raw included.
const STYLES = join(cwd(), 'src', 'styles');
const CSS = Object.fromEntries(readdirSync(STYLES).filter(f => f.endsWith('.css'))
  .map(f => [f, readFileSync(join(STYLES, f), 'utf8')]));

// Red as the timeline's other colour pins read it: a hue within 15 degrees of
// red, at a saturation above 0.35.
function isRed(hex) {
  const [r, g, b] = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255);
  const hi = Math.max(r, g, b), lo = Math.min(r, g, b);
  if (hi === lo) return false;
  const d = hi - lo;
  const sat = d / hi;
  let hue;
  if (hi === r) hue = ((60 * ((g - b) / d)) % 360 + 360) % 360;
  else if (hi === g) hue = 60 * ((b - r) / d) + 120;
  else hue = 60 * ((r - g) / d) + 240;
  return sat > 0.35 && (hue < 15 || hue > 345);
}

// Every source the artifacts lane draws: the top-level families, and every
// table getRegistryData sends (timeline_bridge.py), as App.jsx keys them.
const REGISTRY_TABLES = ['app_permissions', 'computer_name', 'installed_software', 'key_times',
  'last_save_mru', 'network_list', 'network_profiles', 'open_save_mru', 'recent_docs',
  'registry_changes', 'run_mru', 'scheduled_tasks', 'shellbags', 'shutdown_info', 'usb_devices',
  'usb_storage', 'user_accounts', 'user_assist', 'windows_update', 'wordwheel'];
const ALL = {
  prefetch: [], lnk: [], bam: [], dam: [], shimcache: [], recyclebin: [], imported: [],
  event_logs: [], processes: [], process_connections: [],
  amcache: { application_files: [] },
  registry: Object.fromEntries(REGISTRY_TABLES.map(t => [t, []])),
};
const TYPES = [...new Set(laneArtifactSources(ALL).map(s => s.type))];

// forensicMap, as TimelineView.jsx writes it.
const MAP = VIEW.slice(VIEW.indexOf('const forensicMap = {'), VIEW.indexOf('};', VIEW.indexOf('const forensicMap = {')));
const MARKS = Object.fromEntries([...MAP.matchAll(/'(\w+)':\s*\{\s*color:\s*'([^']+)'/g)].map(m => [m[1], m[2]]));
// Not artifact families: the kinds of time (a fallback), and the browser and
// AI lanes, whose marks are their own lanes' colours.
const NOT_FAMILIES = new Set(['created', 'modified', 'accessed', 'executed', 'installed', 'linked', 'deleted', 'browser']);
const FAMILY_KEYS = Object.keys(MARKS).filter(k => !NOT_FAMILIES.has(k) && !k.startsWith('ai_'));

describe('mark colours', () => {
  it('reads the lane sources and forensicMap (control)', () => {
    expect(TYPES).toContain('bam');
    expect(TYPES).toContain('user_assist');
    expect(FAMILY_KEYS).toContain('bam');
    expect(FAMILY_KEYS).toContain('recyclebin');
  });

  it('makes no pill red', () => {
    for (const [key, cfg] of Object.entries(ARTIFACT_CONFIG)) expect([key, isRed(cfg.color)]).toEqual([key, false]);
  });

  it('draws every lane source in its pill\'s colour, never red', () => {
    for (const type of TYPES) {
      const colour = pillColourOf(type);
      expect([type, colour]).toEqual([type, ARTIFACT_CONFIG[pillOf(type)].color]);
      expect([type, isRed(colour)]).toEqual([type, false]);
    }
  });

  it('writes every artifact family in forensicMap in its pill\'s colour', () => {
    for (const key of FAMILY_KEYS) {
      expect([key, MARKS[key].toLowerCase()]).toEqual([key, pillColourOf(key).toLowerCase()]);
      expect([key, isRed(MARKS[key])]).toEqual([key, false]);
    }
  });

  it('gives every pill a colour of its own', () => {
    const owners = {};
    for (const [key, cfg] of Object.entries(ARTIFACT_CONFIG)) {
      const colour = cfg.color.toLowerCase();
      expect([key, owners[colour]]).toEqual([key, undefined]);
      owners[colour] = key;
    }
  });

  it('keeps the Imported Evidence colour for Imported Evidence alone', () => {
    const colour = ARTIFACT_CONFIG.imported.color.toLowerCase();
    expect(MARKS.imported.toLowerCase()).toBe(colour);
    const sharers = Object.entries(MARKS).filter(([k, c]) => k !== 'imported' && c.toLowerCase() === colour);
    expect(sharers).toEqual([]);
    expect(Object.values(CSS).join('')).toContain('--dot-modify');
    for (const [path, css] of Object.entries(CSS)) expect([path, css.toLowerCase().includes(colour)]).toEqual([path, false]);
    for (const taken of ['#4f8eff', '#22d3ee', '#818cf8', '#fb923c']) expect(colour).not.toBe(taken);
    expect(isRed(colour)).toBe(false);
  });

  it('uses the pill colour for an artifacts-lane mark before anything else', () => {
    expect(VIEW).toMatch(/const pillColour = lane\.key === 'artifacts' \? pillColourOf\(p\.type\) : null;/);
    expect(VIEW).toMatch(/const baseColor = pillColour \|\|/);
  });
});
