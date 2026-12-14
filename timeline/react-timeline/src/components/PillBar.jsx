/**
 * PillBar — Artifact type toggle filter pills.
 */
import { memo, useMemo } from 'react';
import { ARTIFACT_CONFIG, formatCount, getForensicTimestamps } from '../utils/formatters';
import { heuristicFlatten } from '../utils/dataUtils';
import { laneMarkCounts } from '../utils/laneSources';
import { LaneIcon } from './Icons';

function PillBar({ state, data }) {
  const { activeArtifacts, toggleArtifact } = state;

  // Compute event counts per artifact type
  const counts = useMemo(() => {
    const c = {
      sessions: 0, srum_app: 0, srum_net: 0, mft_usn: 0,
      prefetch: 0, lnk: 0, bam: 0, registry: 0, amcache: 0,
      shimcache: 0, recyclebin: 0, imported: 0, key_times: 0, event_logs: 0,
      all_event_ids: 0, browser: 0, ai_agents: 0, processes: 0
    };

    const countDots = (arr) => {
      let dots = 0;
      heuristicFlatten(arr).forEach(item => {
        dots += getForensicTimestamps(item).length;
      });
      return dots;
    };

    // 1. Specialized Lane Counts
    c.sessions = countDots(data.sessions?.events) + heuristicFlatten(data.sessions?.bands).length;
    c.srum_app = countDots(data.srum_app);
    c.srum_net = countDots(data.srum_net?.connectivity) + countDots(data.srum_net?.data_usage);
    c.mft_usn = countDots(data.mft_usn);
    c.browser = countDots(data.browser);
    c.ai_agents = countDots(data.ai_agents);

    // 2. The artifacts lane: each pill counts exactly the marks the lane
    // draws for it in the window on screen (laneMarkCounts: the lane's own
    // sources, window test and dedupe key). This loop used
    // getArtifactSources, which returns a flat list of rows, and read
    // `src.type`/`src.items` off each row - undefined - so Prefetch, LNK,
    // BAM, Registry, AmCache, ShimCache and Recycle Bin all counted 0. The
    // lane's list also leaves out the registry copy of each BAM row, so BAM
    // counts once; Key times, the event log and Live Processes come from the
    // same list and count as they did.
    const lane = laneMarkCounts(data, state.timeRange);
    for (const pill of Object.keys(lane)) {
      if (pill in c) c[pill] += lane[pill];
    }

    // The pill that widens the event log shows the same count - turning it
    // on changes which rows the bridge returns, so both pills describe the
    // one lane.
    c.all_event_ids = c.event_logs;

    return c;
  }, [data, state.timeRange]);

  return (
    <div className="pillbar">
      {Object.entries(ARTIFACT_CONFIG).map(([key, cfg]) => (
        <button
          key={key}
          className={`pill ${activeArtifacts[key] ? 'pill--active' : ''}`}
          style={{ '--pill-color': cfg.color }}
          onClick={() => toggleArtifact(key)}
        >
          <span className="pill__dot" />
          <span className="pill__label" style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
            <LaneIcon name={cfg.icon} size={13} color={cfg.color} />{cfg.label}
          </span>
          {counts[key] > 0 && (
            <span className="pill__count">{formatCount(counts[key])}</span>
          )}
        </button>
      ))}

      {/* SRUM Legend inline */}
      <div className="srum-legend" style={{ marginLeft: 'auto' }}>
        <div className="srum-legend__item">
          <div className="srum-legend__swatch" style={{ background: 'var(--srum-fg)' }} />
          <span>Foreground</span>
        </div>
        <div className="srum-legend__item">
          <div className="srum-legend__swatch" style={{ background: 'var(--srum-bg)' }} />
          <span>Background</span>
        </div>
        <div className="srum-legend__item">
          <div className="srum-legend__swatch" style={{ background: 'var(--srum-face)' }} />
          <span>Face Time</span>
        </div>
      </div>
    </div>
  );
}

export default memo(PillBar);
