/**
 * The session lane's power bands, one look per kind of power cycle.
 *
 * The bridge (getSessionData) sends each cycle the System log records as a
 * band of its own kind, classified by timeline/data/power_cycles.py from the
 * events' own fields: sleep (S1-S3), hibernation (S4), Modern Standby (S0 low
 * power idle), a Fast Startup shut-down and a shut-down. Before, every one of
 * them was a 'sleep' band of a few seconds, or no band at all.
 *
 * Asleep kinds sit in the lane's middle, half height, in the violet family:
 * sleep the lane's violet, hibernation a deeper one with a solid edge,
 * Modern Standby a pale one with a dashed edge. Off kinds fill the lane in
 * slate: a shut-down solid, Fast Startup hatched (it hibernated the kernel).
 * Each also says its name inside the band. No red: nothing here is urgent.
 */

export const POWER_BANDS = {
  power: { label: 'ON', fill: 'var(--band-power-on)', half: false, ink: '#000' },
  login: { label: 'LOGIN', fill: 'var(--band-login)', half: false, ink: '#000' },
  lock: { label: 'LOCK', fill: 'var(--band-lock)', half: true },
  sleep: { label: 'SLEEP', fill: 'var(--band-sleep)', half: true, dash: '4 2' },
  hibernate: { label: 'HIBERNATION', fill: 'var(--band-hibernate)', half: true, edge: 'var(--band-hibernate-edge)' },
  modern_standby: { label: 'MODERN STANDBY', fill: 'var(--band-modern-standby)', half: true, dash: '2 2', edge: 'var(--band-modern-standby-edge)' },
  fast_startup: { label: 'FAST STARTUP', fill: 'url(#band-hatch-fast-startup)', half: false, edge: 'var(--band-off-edge)' },
  shutdown: { label: 'SHUT DOWN', fill: 'var(--band-shutdown)', half: false, edge: 'var(--band-off-edge)' },
};

/** How one band is drawn: its fill, height, edge and the words in it. */
export function powerBandStyle(type) {
  const known = POWER_BANDS[type];
  if (known) return known;
  return { label: String(type || '').toUpperCase().replace(/_/g, ' '), fill: `var(--band-${type})`, half: false };
}
