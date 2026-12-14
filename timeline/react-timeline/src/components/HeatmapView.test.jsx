/**
 * D152-FLICKER: the heatmap's own loading state.
 *
 * - "Aggregating forensic data..." stops when the counts failed: the view
 *   says so in plain words and offers Retry.
 * - A day click no longer turns the loading screen on itself (App's
 *   loadDetailData does, and only for a real fetch), so a cached day cannot
 *   flash it.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import HeatmapView from './HeatmapView';

const BOUNDS = { start: '2026-03-01T00:00:00Z', end: '2026-03-03T23:59:59Z' };

function state() {
  return { setTimeRange: vi.fn(), setViewModeOverride: vi.fn() };
}

describe('HeatmapView loading and failure', () => {
  it('spins while the counts are on their way', () => {
    render(<HeatmapView globalBounds={BOUNDS} data={{ aggregated: null }} state={state()} />);
    expect(screen.getByText('Aggregating forensic data...')).toBeInTheDocument();
  });

  it('stops spinning on a failure and offers Retry', () => {
    const onRetry = vi.fn();
    render(<HeatmapView globalBounds={BOUNDS} data={{ aggregated: null }} state={state()}
      loadError="This view didn't load." onRetry={onRetry} />);
    expect(screen.queryByText('Aggregating forensic data...')).toBeNull();
    expect(screen.getByText("This view didn't load.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it('an empty answer is an empty calendar, not a spinner for good', () => {
    render(<HeatmapView globalBounds={BOUNDS} data={{ aggregated: {} }} state={state()} />);
    expect(screen.queryByText('Aggregating forensic data...')).toBeNull();
    expect(screen.getByText('Global Case Overview')).toBeInTheDocument();
  });

  it('goes from failed to the calendar on Retry without breaking its hooks', () => {
    const st = state();
    const { rerender } = render(<HeatmapView globalBounds={BOUNDS} data={{ aggregated: null }}
      state={st} loadError="This view didn't load." onRetry={() => {}} />);
    rerender(<HeatmapView globalBounds={BOUNDS} state={st}
      data={{ aggregated: { prefetch: [{ day: '2026-03-02', count: 3 }] } }} />);
    expect(screen.getByText('Global Case Overview')).toBeInTheDocument();
  });

  it('a day double-click only sets the range; it does not touch the loading screen', () => {
    const st = state();
    render(<HeatmapView globalBounds={BOUNDS} state={st}
      data={{ aggregated: { prefetch: [{ day: '2026-03-02', count: 3 }] } }} />);
    fireEvent.doubleClick(screen.getByTitle('Mar 2, 2026: 3 artifacts'));
    // At once - no 10 ms timer that existed only to let a loading screen paint.
    expect(st.setTimeRange).toHaveBeenCalledWith({
      start: '2026-03-02T00:00:00.000Z', end: '2026-03-02T23:59:59.999Z' });
    expect(st.setViewModeOverride).toHaveBeenCalledWith('24h');
  });

  it('App gives HeatmapView no way to set the loading screen', () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const app = readFileSync(resolve(here, '..', 'App.jsx'), 'utf8');
    const tag = app.slice(app.indexOf('<HeatmapView'), app.indexOf('/>', app.indexOf('<HeatmapView')));
    expect(tag).not.toMatch(/setLoading/);
    const view = readFileSync(resolve(here, 'HeatmapView.jsx'), 'utf8');
    expect(view).not.toMatch(/setLoading\(/);
  });
});
