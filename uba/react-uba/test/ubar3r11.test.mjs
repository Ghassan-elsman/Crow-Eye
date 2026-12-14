/* Round UBA-R3, revision 11 (the server edition's 0.2.47 and this open-source desktop UBA): L-B, the desktop window's
   half. Written by the revision's test author (2026-12-01) before any fix; locked by uba/tests/UBAR3-LOCK.sha256; the
   terms are the round's contract, "Revision 11".

   L-B  the Coverage panel shows the drive disagreement note the engine puts on its coverage report
        (BehaviorEngine.coverage_report["drive_note"], revision 10's LOW-2): CoveragePanel.jsx reads and shows it.
        The source-level pattern of uareview7.test.mjs. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const src = (p) => readFileSync(join(here, '..', 'src', p), 'utf8');

test('L-B: the Coverage panel shows the coverage report\'s drive note', () => {
  const panel = src('components/CoveragePanel.jsx');
  assert.ok(panel.includes('drive_note'), 'CoveragePanel.jsx reads the coverage report\'s drive_note');
});
