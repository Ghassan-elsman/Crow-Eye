/**
 * WeekView — Aggregated daily columns for exactly 7 days.
 */
import { memo, useMemo } from 'react';
import { getForensicName, getPrimaryTimestamp, getForensicTimestamps, cleanForensicDate } from '../utils/formatters';
import { heuristicFlatten } from '../utils/dataUtils';
import { laneRegistryTables } from '../utils/laneSources';
import { IconBarChart } from './Icons';

function WeekView({ data, state }) {
  const { timeRange, setTimeRange, setViewModeOverride } = state;

  // Task 5.5.1: All date bucketing uses UTC methods for forensic accuracy
  const days = useMemo(() => {
    if (!timeRange.start) return [];
    const start = new Date(cleanForensicDate(timeRange.start));
    // Task 5.5.1: setUTCHours ensures UTC-based day boundaries
    start.setUTCHours(0, 0, 0, 0);

    const dayArray = [];
    let curr = new Date(start);

    // We expect a 7 day window, generate 7 buckets
    for (let i = 0; i < 7; i++) {
      // Task 5.5.1: toISOString() returns UTC format for day bucketing
      const dStr = curr.toISOString().split('T')[0];
      dayArray.push({
        date: new Date(curr),
        // Task 5.5.1: toLocaleDateString with timeZone: 'UTC' for display
        label: curr.toLocaleDateString('en-US', { timeZone: 'UTC', weekday: 'short', day: 'numeric' }),
        iso: dStr,
        srum: 0,
        mft: 0,
        exec: 0,
        amcache: 0,
        shimcache: 0,
        recyclebin: 0,
        registry: 0,
        browser: 0,
        ai: 0,
        sessions: 0,
        _artifactNames: {},  // Track artifact name frequencies
        _hasDetailedData: {} // Track which categories have detailed data loaded
      });
      // Task 5.5.1: setUTCDate and getUTCDate for UTC-based day increment
      curr.setUTCDate(curr.getUTCDate() + 1);
    }

    // Task 5.5.3: Initialize with aggregated statistics if available
    if (data.aggregated) {
      Object.entries(data.aggregated).forEach(([source, rows]) => {
        if (!Array.isArray(rows)) return;
        rows.forEach(row => {
          const day = dayArray.find(da => da.iso === row.day);
          if (day) {
            const count = row.count || 0;
            // The keys are getAggregatedCounts' own: SystemLogs, ApplicationLogs,
            // SecurityLogs, srum_app, srum_net, mft_usn, prefetch, lnk, amcache,
            // shimcache, recyclebin, registry_others, browser, ai_agents,
            // processes, process_connections, imported. There is no `bam` key - BAM and DAM
            // are in registry_others - and process_connections is not an
            // execution, so it is not counted here; nor is imported evidence,
            // which has no Week row of its own. The registry key was read as
            // `registry`, which the bridge never sends, so the registry bar got
            // nothing from these counts.
            if (source.includes('Logs')) day.sessions += count;
            else if (source.startsWith('srum')) day.srum += count;
            else if (source.startsWith('mft')) day.mft += count;
            else if (['prefetch', 'lnk', 'processes'].includes(source)) day.exec += count;
            else if (source === 'amcache') day.amcache += count;
            else if (source === 'shimcache') day.shimcache += count;
            else if (source === 'recyclebin') day.recyclebin += count;
            else if (source === 'registry_others') day.registry += count;
            else if (source === 'browser') day.browser += count;
            else if (source === 'ai_agents') day.ai += count;
          }
        });
      });
      
      dayArray.forEach(d => {
        d._srumDetail = 0; d._mftDetail = 0; d._execDetail = 0;
        d._amcacheDetail = 0; d._shimcacheDetail = 0; d._recyclebinDetail = 0;
        d._registryDetail = 0; d._sessionsDetail = 0; d._browserDetail = 0;
        d._aiDetail = 0;
      });
    }

    // Task 5.5.2: Count function uses UTC-based date bucketing with artifact-type-specific timestamp extraction
    const count = (arr, type) => {
      heuristicFlatten(arr).forEach(item => {
        const name = getForensicName(item);
        const times = getForensicTimestamps(item);
        
        times.forEach(tsInfo => {
          try {
            const tsMs = new Date(cleanForensicDate(tsInfo.time)).getTime();
            if (isNaN(tsMs)) return;
            const d = new Date(cleanForensicDate(tsInfo.time)).toISOString().split('T')[0];
            const day = dayArray.find(da => da.iso === d);
            if (day) {
              if (!data.aggregated) {
                day[type]++;
              }
              const detailKey = `_${type}Detail`;
              if (day[detailKey] !== undefined) day[detailKey]++;
              
              if (name && name !== 'Unknown') {
                if (!day._artifactNames[name]) {
                  day._artifactNames[name] = { count: 0, first: tsMs, last: tsMs };
                }
                const entry = day._artifactNames[name];
                entry.count++;
                if (tsMs < entry.first) entry.first = tsMs;
                if (tsMs > entry.last) entry.last = tsMs;
              }
            }
          } catch (e) {}
        });
      });
    };

    count(data.srum_app, 'srum');
    count(data.mft_usn, 'mft');
    count(data.prefetch, 'exec');
    count(data.bam, 'exec');
    count(data.dam, 'exec');
    count(data.lnk, 'exec');
    // The live process snapshot: a process start places a program running.
    // A connection opening is not an execution, and is not counted here.
    count(data.processes, 'exec');
    
    if (data.srum_net) {
      count(data.srum_net.connectivity, 'srum');
      count(data.srum_net.data_usage, 'srum');
    }
    
    if (data.amcache) {
      count(data.amcache.application_files, 'amcache');
      count(data.amcache.applications, 'amcache');
      count(data.amcache.drivers, 'amcache');
    }
    
    count(data.shimcache, 'shimcache');
    count(data.browser, 'browser');
    count(data.ai_agents, 'ai');
    count(data.recyclebin, 'recyclebin');
    
    // The registry tables the lane draws (laneRegistryTables): getRegistryData
    // sends each BAM row again as its `bam` table, and counted here it was one
    // execution above and one more registry entry - one row, two counts.
    if (data.registry) {
      laneRegistryTables(data).forEach(table => count(data.registry[table], 'registry'));
    }
    
    if (data.sessions) {
      count(data.sessions.events, 'sessions');
    }

    // Compute top artifacts for each day with time ranges
    const fmtTime = (ms) => {
      const d = new Date(ms);
      return d.toLocaleTimeString('en-GB', { timeZone: 'UTC', hour: '2-digit', minute: '2-digit' });
    };
    dayArray.forEach(day => {
      const sorted = Object.entries(day._artifactNames)
        .sort((a, b) => b[1].count - a[1].count)
        .slice(0, 5)
        .map(([name, info]) => ({
          name,
          count: info.count,
          firstSeen: fmtTime(info.first),
          lastSeen: fmtTime(info.last),
          sameTime: info.first === info.last,
        }));
      day.topArtifacts = sorted;
      delete day._artifactNames; // Clean up
    });

    return dayArray;
  }, [data, timeRange]);

  const maxOnDay = Math.max(1, ...days.map(d => d.srum + d.mft + d.exec + d.amcache + d.shimcache + d.recyclebin + d.registry + d.browser + d.ai + d.sessions));

  // Task 5.5.1: Day click handler uses UTC methods
  const handleDayClick = (dayDate) => {
    const s = new Date(dayDate);
    // Task 5.5.1: setUTCHours ensures forensic alignment to UTC day boundaries
    s.setUTCHours(0, 0, 0, 0);
    const e = new Date(dayDate);
    e.setUTCHours(23, 59, 59, 999);
    // Task 5.5.1: toISOString() returns UTC format
    setTimeRange({ start: s.toISOString(), end: e.toISOString() });
    setViewModeOverride('24h');
  };

  return (
    <div className="week-view" style={{ flex: 1, padding: '20px', overflowY: 'auto', background: 'var(--bg-app)' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 20 }}>
        <div>
          <h2 style={{ color: 'var(--accent-cyan)', fontSize: 18, margin: 0, display: 'flex', alignItems: 'center', gap: 8 }}><IconBarChart size={18} color="currentColor" /> Weekly Distribution</h2>
          <div style={{ color: 'var(--text-muted)', fontSize: 12 }}>Detailed artifact density per day</div>
        </div>
        <button className="topbar__btn" onClick={() => setViewModeOverride('heatmap')}>
          Back to Heatmap
        </button>
      </div>

      <div style={{ display: 'flex', gap: 12, height: 'calc(100% - 80px)', minHeight: 400 }}>
        {days.map((d) => {
          const total = d.srum + d.mft + d.exec + d.amcache + d.shimcache + d.recyclebin + d.registry + d.browser + d.ai + d.sessions;
          const hSrum = (d.srum / maxOnDay) * 100;
          const hMft = (d.mft / maxOnDay) * 100;
          const hExec = (d.exec / maxOnDay) * 100;
          const hAmcache = (d.amcache / maxOnDay) * 100;
          const hShimcache = (d.shimcache / maxOnDay) * 100;
          const hRecyclebin = (d.recyclebin / maxOnDay) * 100;
          const hRegistry = (d.registry / maxOnDay) * 100;
          const hBrowser = (d.browser / maxOnDay) * 100;
          const hAi = (d.ai / maxOnDay) * 100;
          const hSessions = (d.sessions / maxOnDay) * 100;

          return (
            <div key={d.iso} onClick={() => handleDayClick(d.date)} 
                 style={{ flex: 1, display: 'flex', flexDirection: 'column', cursor: 'pointer', minWidth: 60 }}>
              
              {/* Bars container */}
              <div style={{ flex: 1, display: 'flex', flexDirection: 'column-reverse', background: 'rgba(255,255,255,0.03)', borderRadius: 4, position: 'relative', overflow: 'hidden', border: '1px solid var(--border-subtle)' }}>
                <div style={{ height: `${hSrum}%`, background: 'var(--lane-srum-app)', opacity: 0.7 }} title={`SRUM: ${d.srum}`} />
                <div style={{ height: `${hMft}%`, background: 'var(--lane-mft-usn)', opacity: 0.7 }} title={`MFT: ${d.mft}`} />
                <div style={{ height: `${hExec}%`, background: 'var(--lane-execution)', opacity: 0.7 }} title={`Execution: ${d.exec}`} />
                <div style={{ height: `${hAmcache}%`, background: 'var(--lane-cache)', opacity: 0.7 }} title={`Amcache: ${d.amcache}`} />
                <div style={{ height: `${hShimcache}%`, background: 'var(--lane-cache)', opacity: 0.7 }} title={`Shimcache: ${d.shimcache}`} />
                <div style={{ height: `${hRecyclebin}%`, background: 'var(--lane-cache)', opacity: 0.7 }} title={`RecycleBin: ${d.recyclebin}`} />
                <div style={{ height: `${hRegistry}%`, background: 'var(--lane-execution)', opacity: 0.7 }} title={`Registry: ${d.registry}`} />
                <div style={{ height: `${hBrowser}%`, background: 'var(--lane-browser)', opacity: 0.85 }} title={`Browser: ${d.browser}`} />
                <div style={{ height: `${hAi}%`, background: 'var(--lane-ai-agents)', opacity: 0.85 }} title={`AI agents: ${d.ai}`} />
                <div style={{ height: `${hSessions}%`, background: 'var(--lane-sessions)', opacity: 0.7 }} title={`Sessions: ${d.sessions}`} />
                
                {total > 0 && (
                  <div style={{ position: 'absolute', top: 10, width: '100%', textAlign: 'center', fontSize: 10, fontWeight: 700, color: 'white', textShadow: '0 1px 2px black' }}>
                    {total.toLocaleString()}
                  </div>
                )}
              </div>

              {/* Day Labels */}
              <div style={{ marginTop: 10, textAlign: 'center' }}>
                <div style={{ fontSize: 11, fontWeight: 600, color: 'var(--text-primary)' }}>{d.label.split(' ')[0]}</div>
                <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--accent-cyan)' }}>{d.label.split(' ')[1]}</div>
              </div>

              {/* Breakdown */}
              {total > 0 && (
                <div style={{ marginTop: 10, fontSize: 10, color: 'var(--text-muted)', display: 'flex', flexDirection: 'column', gap: 2, padding: '4px', background: 'rgba(0,0,0,0.2)', borderRadius: 4 }}>
                  {d.srum > 0 && <div style={{display: 'flex', justifyContent: 'space-between'}}><span>SRUM:</span> <span>{d.srum}</span></div>}
                  {d.mft > 0 && <div style={{display: 'flex', justifyContent: 'space-between'}}><span>MFT:</span> <span>{d.mft}</span></div>}
                  {d.exec > 0 && <div style={{display: 'flex', justifyContent: 'space-between'}}><span>Exec:</span> <span>{d.exec}</span></div>}
                  {d.amcache > 0 && <div style={{display: 'flex', justifyContent: 'space-between'}}><span>Amcache:</span> <span>{d.amcache}</span></div>}
                  {d.shimcache > 0 && <div style={{display: 'flex', justifyContent: 'space-between'}}><span>Shimcache:</span> <span>{d.shimcache}</span></div>}
                  {d.recyclebin > 0 && <div style={{display: 'flex', justifyContent: 'space-between'}}><span>Recycle:</span> <span>{d.recyclebin}</span></div>}
                  {d.registry > 0 && <div style={{display: 'flex', justifyContent: 'space-between'}}><span>Registry:</span> <span>{d.registry}</span></div>}
                  {d.browser > 0 && <div style={{display: 'flex', justifyContent: 'space-between'}}><span>Browser:</span> <span>{d.browser}</span></div>}
                  {d.ai > 0 && <div style={{display: 'flex', justifyContent: 'space-between'}}><span>AI agents:</span> <span>{d.ai}</span></div>}
                  {d.sessions > 0 && <div style={{display: 'flex', justifyContent: 'space-between'}}><span>Sessions:</span> <span>{d.sessions}</span></div>}
                </div>
              )}

              {/* Top Artifacts */}
              {d.topArtifacts && d.topArtifacts.length > 0 && (
                <div style={{ marginTop: 6, fontSize: 9, padding: '5px', background: 'rgba(0, 255, 255, 0.05)', borderRadius: 4, border: '1px solid rgba(0, 255, 255, 0.15)' }}>
                  <div style={{ color: 'var(--accent-cyan)', fontWeight: 700, fontSize: 9, textTransform: 'uppercase', letterSpacing: 0.5, marginBottom: 4 }}>Top Artifacts</div>
                  {d.topArtifacts.map((art, idx) => (
                    <div key={idx} style={{ marginBottom: 4, paddingBottom: 3, borderBottom: idx < d.topArtifacts.length - 1 ? '1px solid rgba(255,255,255,0.04)' : 'none' }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 4, color: idx === 0 ? 'var(--accent-cyan)' : 'var(--text-muted)' }}>
                        <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', fontWeight: idx === 0 ? 700 : 400 }} title={art.name}>{art.name}</span>
                        <span style={{ flexShrink: 0, fontWeight: 600 }}>×{art.count}</span>
                      </div>
                      <div style={{ fontSize: 8, color: 'var(--text-muted)', marginTop: 1, fontFamily: 'var(--font-mono)', opacity: 0.8 }}>
                        {art.sameTime ? `@ ${art.firstSeen}` : `${art.firstSeen} – ${art.lastSeen}`}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

export default memo(WeekView);