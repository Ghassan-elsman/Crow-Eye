import { describe, it, expect } from 'vitest';
import { POWER_BANDS, powerBandStyle } from './powerBands';

describe('power bands: each kind of power cycle has its own look', () => {
  const kinds = ['sleep', 'hibernate', 'modern_standby', 'fast_startup', 'shutdown'];

  it('draws every kind the bridge sends, each with its own fill and words', () => {
    const fills = kinds.map((k) => powerBandStyle(k).fill);
    const labels = kinds.map((k) => powerBandStyle(k).label);
    expect(new Set(fills).size).toBe(kinds.length);
    expect(new Set(labels).size).toBe(kinds.length);
    expect(labels).toEqual(['SLEEP', 'HIBERNATION', 'MODERN STANDBY', 'FAST STARTUP', 'SHUT DOWN']);
  });

  it('keeps asleep kinds half height and off kinds full height', () => {
    expect(['sleep', 'hibernate', 'modern_standby'].every((k) => powerBandStyle(k).half)).toBe(true);
    expect(['fast_startup', 'shutdown', 'power'].some((k) => powerBandStyle(k).half)).toBe(false);
  });

  it('uses no red: a power cycle is never urgent', () => {
    for (const b of Object.values(POWER_BANDS)) expect(b.fill).not.toMatch(/red|#f00|#ef4444|255,\s*0,\s*0/i);
  });

  it('still draws a band type it does not know, by its name', () => {
    expect(powerBandStyle('something_new').label).toBe('SOMETHING NEW');
  });
});
