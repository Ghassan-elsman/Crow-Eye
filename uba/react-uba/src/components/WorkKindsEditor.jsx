import { useEffect, useState } from 'react'
import { word } from '../editionParts.js'

// THE WORK KINDS (round WD): which kind of work a program's time counts under
// in the Workday. The shipped list is uba/config/work_kinds.json (data, the
// same list as Crow-Eye Sentinel's); an administrator's changes are saved in
// Crow-Eye's global settings (uba_work_kinds, getWorkKinds / setWorkKinds)
// and are merged over it in every case. A change takes its programs out of
// wherever the shipped list had them. No flex `gap` (Chromium 83).

const SPECIAL = [
  { id: 'helpers', label: word('windows_never_work', 'Windows programs (never work)') },
  { id: 'pauses', label: 'The sign-in or lock screen (a pause)' },
]

export default function WorkKindsEditor({ callBridge }) {
  const [data, setData] = useState(null)
  const [rows, setRows] = useState([])
  const [problems, setProblems] = useState([])
  const [saved, setSaved] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    callBridge('getWorkKinds').then((d) => {
      if (!d) return
      setData(d)
      setRows(((d.overrides && d.overrides.apps) || []).map((a) => ({ ...a, programs: (a.programs || []).join(', ') })))
    })
  }, [callBridge])

  if (!data) return null
  const kinds = (data.shipped.kinds || []).map((k) => ({ id: k.id, label: k.label }))
  const set = (i, patch) => setRows((r) => r.map((x, j) => (j === i ? { ...x, ...patch } : x)))
  const save = async () => {
    setBusy(true)
    setSaved('')
    const overrides = { apps: rows.map((r) => ({ name: r.name, kind: r.kind,
      programs: String(r.programs || '').split(',').map((p) => p.trim()).filter(Boolean) })) }
    try {
      const d = await callBridge('setWorkKinds', JSON.stringify({ overrides }))
      if (!d) { setProblems(['The change could not be saved here.']); return }
      setProblems(d.problems || [])
      if (d.saved) {
        setData({ ...data, overrides: d.overrides, merged: d.merged })
        setSaved('Saved. The Workday uses it the next time a day is read.')
      } else if (!(d.problems || []).length) {
        setProblems(['The setting could not be saved - see the application log.'])
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <details className="wk">
      <summary>Kinds of work in the Workday ({kinds.length} kinds{rows.length ? `, ${rows.length} change${rows.length === 1 ? '' : 's'} of yours` : ''})</summary>
      <p className="wk-intro">
        The Workday counts each program's time under a kind of work. A program in no list shows
        under Other programs by its own name; a Windows helper is never counted as work. Your
        changes are saved in Crow-Eye's settings and apply to every case.
      </p>
      <div className="wk-shipped">
        {(data.merged.kinds || []).filter((k) => (k.apps || []).length).map((k) => (
          <div key={k.id} className="wk-kind">
            <span className="wk-kindname">{k.label}</span>
            <span className="wk-apps">
              {k.apps.map((a) => (
                <span key={a.name} className={'wk-app' + (a.override ? ' mine' : '')}
                  title={(a.programs || []).join(', ')}>{a.name}</span>
              ))}
            </span>
          </div>
        ))}
      </div>
      <div className="wk-h">Your changes</div>
      {rows.length === 0 && <p className="wk-dim">None: the shipped list is used as it is.</p>}
      {rows.map((r, i) => (
        <div key={i} className="wk-row">
          <input className="wk-in wk-name" placeholder="Name shown (e.g. Our CRM)" value={r.name || ''}
            onChange={(e) => set(i, { name: e.target.value })} aria-label="Name shown" />
          <select className="wk-in" value={r.kind || ''} onChange={(e) => set(i, { kind: e.target.value })}
            aria-label="Kind of work">
            <option value="">Choose a kind…</option>
            {kinds.map((k) => <option key={k.id} value={k.id}>{k.label}</option>)}
            {SPECIAL.map((k) => <option key={k.id} value={k.id}>{k.label}</option>)}
          </select>
          <input className="wk-in wk-progs" placeholder="Program file names, comma separated (crm.exe)"
            value={r.programs || ''} onChange={(e) => set(i, { programs: e.target.value })} aria-label="Programs" />
          <button className="rules-btn edit" onClick={() => setRows((x) => x.filter((_y, j) => j !== i))}>Remove</button>
        </div>
      ))}
      <div className="wk-actions">
        <button className="rules-btn edit" onClick={() => setRows((x) => [...x, { name: '', kind: '', programs: '' }])}>
          Add a program
        </button>
        <button className="rules-btn edit" disabled={busy} onClick={save}>Save</button>
        {saved && <span className="wk-ok">{saved}</span>}
      </div>
      {problems.length > 0 && (
        <ul className="wk-problems">{problems.map((p, i) => <li key={i}>{p}</li>)}</ul>
      )}
    </details>
  )
}
