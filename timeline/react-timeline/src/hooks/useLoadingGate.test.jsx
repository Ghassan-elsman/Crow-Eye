/**
 * D152-FLICKER: the Timeline's full-screen loading overlay through the hook,
 * as App renders it.
 */
import { act, render, renderHook } from '@testing-library/react';
import { useLoadingGate } from './useLoadingGate';

describe('useLoadingGate', () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  it('a quick load never shows the overlay', () => {
    const { result, rerender } = renderHook(({ busy }) => useLoadingGate(busy), {
      initialProps: { busy: false },
    });
    rerender({ busy: true });
    act(() => { vi.advanceTimersByTime(200); });
    rerender({ busy: false });
    act(() => { vi.advanceTimersByTime(2000); });
    expect(result.current).toBe(false);
  });

  it('a slow load shows it after 250 ms and keeps it 400 ms', () => {
    const { result, rerender } = renderHook(({ busy }) => useLoadingGate(busy), {
      initialProps: { busy: false },
    });
    rerender({ busy: true });
    act(() => { vi.advanceTimersByTime(249); });
    expect(result.current).toBe(false);
    act(() => { vi.advanceTimersByTime(1); });
    expect(result.current).toBe(true);
    rerender({ busy: false });
    act(() => { vi.advanceTimersByTime(399); });
    expect(result.current).toBe(true);
    act(() => { vi.advanceTimersByTime(1); });
    expect(result.current).toBe(false);
  });

  it('the first load is up from the first render', () => {
    const { result, rerender } = renderHook(
      ({ busy }) => useLoadingGate(busy, { initiallyVisible: true }),
      { initialProps: { busy: true } });
    expect(result.current).toBe(true);
    rerender({ busy: false });
    act(() => { vi.advanceTimersByTime(400); });
    expect(result.current).toBe(false);
  });

  it('the overlay element stays in the page and only its class changes', () => {
    function Overlay({ busy }) {
      const on = useLoadingGate(busy);
      return <div data-testid="o" className={'tl-loading' + (on ? ' is-visible' : '')} />;
    }
    const { getByTestId, rerender } = render(<Overlay busy={false} />);
    const el = getByTestId('o');
    rerender(<Overlay busy />);
    act(() => { vi.advanceTimersByTime(300); });
    expect(getByTestId('o')).toBe(el);                 // same node: no remount
    expect(el.className).toContain('is-visible');
    rerender(<Overlay busy={false} />);
    act(() => { vi.advanceTimersByTime(1000); });
    expect(getByTestId('o')).toBe(el);
    expect(el.className).not.toContain('is-visible');
  });
});
