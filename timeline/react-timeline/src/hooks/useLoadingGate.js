/**
 * useLoadingGate(busy, opts) -> visible
 *
 * Whether the loading screen should be on screen, given whether something is
 * busy. The timing rules (show late, stay a minimum, leave a frame after the
 * work ends) are in utils/loadingGate.js.
 */
import { useEffect, useRef, useState } from 'react';
import { createLoadingGate } from '../utils/loadingGate';

export function useLoadingGate(busy, opts) {
  const [visible, setVisible] = useState(() => !!(opts && opts.initiallyVisible));
  const gate = useRef(null);
  if (!gate.current) gate.current = createLoadingGate(setVisible, opts);

  useEffect(() => {
    gate.current.update(busy);
  }, [busy]);

  useEffect(() => {
    const g = gate.current;
    return () => g.dispose();
  }, []);

  return visible;
}
