import React, { useCallback, useEffect, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { apiRequest } from '../api/client';
import { pickActiveItinerary } from '../utils/tripUtils';
import { fmtWhen } from '../utils/format';

const OP_STYLES = {
  INSERT: 'bg-emerald-50 text-emerald-800 border-emerald-300',
  UPDATE: 'bg-amber-50 text-amber-800 border-amber-300',
  DELETE: 'bg-rose-50 text-rose-800 border-rose-300',
};
const OP_LABELS = { INSERT: 'Added', UPDATE: 'Changed', DELETE: 'Removed' };

/** Only the columns that differ between the two row images. */
function changedFields(row) {
  const before = row.before_img || {};
  const after = row.after_img || {};
  if (row.operation !== 'UPDATE') return Object.entries(row.after_img || before).filter(([, v]) => v !== null).slice(0, 6).map(([k, v]) => [k, null, v]);
  return Object.keys(after).filter((k) => k !== 'updated_at' && JSON.stringify(before[k]) !== JSON.stringify(after[k])).map((k) => [k, before[k], after[k]]);
}
const show = (v) => (v === null || v === undefined ? 'empty' : typeof v === 'object' ? JSON.stringify(v) : String(v));

/** Each attempt breaks a rule on purpose. The database refuses it, so nothing is saved. */
function ruleDemos({ tripId, userId, plan, slots, members, vote }) {
  const open = plan && ['DRAFT', 'PROPOSED', 'APPROVED'].includes(plan.status);
  const leg = plan?.legs?.[0];
  const slot = slots[0];
  return [
    {
      id: 'quorum',
      title: 'Approve a plan without enough votes',
      rule: 'A deferred trigger counts the approvals when the transaction commits.',
      ready: plan?.status === 'PROPOSED' && vote && !vote.quorum_met,
      why: 'Needs a plan that is still being voted on and does not have enough approvals.',
      go: () => apiRequest(`/api/voting/itineraries/${plan.itinerary_id}/approve`, { method: 'POST' }),
    },
    {
      id: 'overlap',
      title: 'Put someone in two places at once',
      rule: 'A GiST exclusion constraint refuses overlapping times for the same person.',
      ready: open && plan.status !== 'APPROVED' && leg,
      why: 'Needs a plan with at least one stop that is not approved or booked.',
      go: () =>
        apiRequest(`/api/itineraries/${plan.itinerary_id}/legs`, {
          method: 'POST',
          body: JSON.stringify({ kind: 'ACTIVITY', title: 'Rule demo: clashing stop', span_start: leg.span_start, span_end: leg.span_end, participant_ids: (leg.participants || []).map((p) => p.user_id) }),
        }),
    },
    {
      id: 'ledger',
      title: 'Save an expense that does not add up',
      rule: 'A deferred trigger checks that every expense sums to zero.',
      ready: members.length > 0,
      go: () => apiRequest('/api/expenses', { method: 'POST', body: JSON.stringify({ trip_id: tripId, payer_id: userId, description: 'Rule demo: unbalanced expense', amount: 100, test_unbalanced_ledger: true }) }),
    },
    {
      id: 'capacity',
      title: 'Hold more seats than exist',
      rule: 'A CHECK constraint keeps seats taken between zero and the capacity, under a row lock.',
      ready: Boolean(slot) && plan?.status !== 'CONFIRMED',
      why: 'Needs an entry ticket in the plan.',
      go: () => apiRequest('/api/inventory/holds', { method: 'POST', body: JSON.stringify({ slot_id: slot.slot_id, leg_id: slot.leg_id, seats: Number(slot.capacity_total) + 1 }) }),
    },
  ];
}

export default function AuditSection({ activeTripId, tripDetail, itineraries = [], proposals = [], slots = [], currentUser, onRefresh, notify }) {
  const [tab, setTab] = useState('changes');
  const [rows, setRows] = useState(null);
  const [docs, setDocs] = useState(null);
  const [filter, setFilter] = useState('');
  const [results, setResults] = useState({});
  const [running, setRunning] = useState('');

  const load = useCallback(async () => {
    try {
      const [log, nosql] = await Promise.all([
        apiRequest(`/api/audit/postgres-log?trip_id=${activeTripId}&limit=100`),
        apiRequest(`/api/audit/nosql-documents?trip_id=${activeTripId}`),
      ]);
      setRows(log);
      setDocs(nosql);
    } catch (err) {
      setRows([]);
      notify('error', err.message, err.pgDetail);
    }
  }, [activeTripId, notify]);
  useEffect(() => { load(); }, [load]);

  const plan = pickActiveItinerary(itineraries);
  const demos = ruleDemos({
    tripId: activeTripId,
    userId: currentUser?.user_id,
    plan,
    slots,
    members: tripDetail?.members || [],
    vote: proposals.find((p) => p.itinerary_id === plan?.itinerary_id),
  });

  async function attempt(demo) {
    setRunning(demo.id);
    try {
      await demo.go();
      setResults((r) => ({ ...r, [demo.id]: { accepted: true } }));
      onRefresh(activeTripId);
    } catch (err) {
      setResults((r) => ({ ...r, [demo.id]: { message: err.message, db: err.pgDetail?.db_message, code: err.pgDetail?.error_code, rule: err.pgDetail?.constraint || err.pgDetail?.enforced_by } }));
    } finally {
      setRunning('');
    }
  }

  const q = filter.trim().toLowerCase();
  const shown = (rows || []).filter((r) => !q || [r.table_name, OP_LABELS[r.operation], r.operation, r.row_pk].some((v) => String(v || '').toLowerCase().includes(q)));
  const mongo = [
    ['llm_conversations', 'AI requests and answers'],
    ['itinerary_drafts', 'Plan drafts'],
    ['supplier_snapshots', 'Booking partner replies'],
  ];

  return (
    <div className="color-block bg-surface-soft border border-hairline space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="display-lg">Activity log</h2>
          <p className="text-sm text-ink/70 mt-1">Every change to this trip, recorded by the database itself, and the rules that protect it.</p>
        </div>
        <button type="button" onClick={load} className="btn-secondary text-sm py-2"><RefreshCw className="w-4 h-4" /> Refresh</button>
      </div>

      <div className="inline-flex flex-wrap gap-1 p-1 rounded-2xl bg-white border border-hairline text-sm">
        {[['changes', 'Changes (PostgreSQL)'], ['rules', 'Test the rules'], ['documents', 'Documents (MongoDB)']].map(([id, label]) => (
          <button key={id} type="button" aria-pressed={tab === id} onClick={() => setTab(id)} className={`px-4 py-1.5 rounded-xl ${tab === id ? 'bg-black text-white font-semibold' : 'text-ink/70 hover:text-ink'}`}>{label}</button>
        ))}
      </div>

      {tab === 'changes' && (
        <section className="editorial-card space-y-3">
          <input aria-label="Filter changes" placeholder="Filter by table, action or row number" className="field-input max-w-sm py-2 text-sm" value={filter} onChange={(e) => setFilter(e.target.value)} />
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="text-xs text-ink/60">
                <tr>{['When', 'Table', 'Action', 'What changed', 'Stored in'].map((h) => <th key={h} className="py-2 pr-4 font-normal">{h}</th>)}</tr>
              </thead>
              <tbody>
                {shown.map((r) => (
                  <tr key={`${r.partition_name}-${r.audit_id}`} className="border-t border-hairline-soft align-top">
                    <td className="py-2 pr-4 whitespace-nowrap">{fmtWhen(r.changed_at)}</td>
                    <td className="py-2 pr-4">{r.table_name} <span className="text-ink/55">#{r.row_pk}</span></td>
                    <td className="py-2 pr-4"><span className={`px-2 py-0.5 rounded border text-xs ${OP_STYLES[r.operation]}`}>{OP_LABELS[r.operation] || r.operation}</span></td>
                    <td className="py-2 pr-4 text-xs min-w-[16rem]">
                      {changedFields(r).map(([k, before, after]) => (
                        <div key={k} className="break-words"><span className="text-ink/60">{k}:</span> {r.operation === 'UPDATE' && <><s className="text-ink/50">{show(before)}</s> → </>}{show(after)}</div>
                      ))}
                    </td>
                    <td className="py-2 text-xs text-ink/60">{r.partition_name}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {rows === null && <p className="text-sm text-ink/60">Loading…</p>}
          {rows && !shown.length && <p className="text-sm text-ink/60">{q ? 'Nothing matches that filter.' : 'No changes yet. Vote, edit the plan or hold seats and it will show up here.'}</p>}
        </section>
      )}

      {tab === 'rules' && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {demos.map((d) => {
            const res = results[d.id];
            return (
              <section key={d.id} className="editorial-card space-y-3 text-sm">
                <h3 className="font-bold">{d.title}</h3>
                <p className="text-ink/70">{d.rule}</p>
                <button type="button" disabled={!d.ready || Boolean(running)} onClick={() => attempt(d)} className="btn-primary text-sm py-2">{running === d.id ? 'Trying…' : 'Try it'}</button>
                {!d.ready && <p className="text-xs text-ink/60">{d.why}</p>}
                {res && (res.accepted ? (
                  <p role="status" className="rounded-md border border-amber-300 bg-amber-50 p-3">The change was accepted, which was not expected.</p>
                ) : (
                  <p role="status" className="rounded-md border border-emerald-300 bg-emerald-50 p-3">
                    <strong>Refused, nothing was saved.</strong> {res.message}
                    {res.db && <span className="block text-xs mt-1">Database said: {res.db}</span>}
                    {res.rule && <span className="block text-xs mt-1">Rule: <code>{res.rule}</code>{res.code ? ` (${res.code})` : ''}</span>}
                  </p>
                ))}
              </section>
            );
          })}
        </div>
      )}

      {tab === 'documents' && (
        <div className="space-y-4">
          {docs && !docs.available && <p className="editorial-card text-sm">MongoDB is not reachable, so documents are not being saved. Everything else still works.</p>}
          {docs?.available && mongo.map(([name, label]) => (
            <section key={name} className="editorial-card space-y-2">
              <h3 className="font-bold">{label} <span className="font-normal text-ink/60">({docs[name].length})</span></h3>
              {!docs[name].length && <p className="text-sm text-ink/60">None for this trip yet.</p>}
              {docs[name].map((d) => (
                <details key={d._id} className="rounded-md bg-surface-soft p-3 text-sm">
                  <summary className="cursor-pointer">{fmtWhen(d.created_at || d.captured_at)} · {d.engine || [d.provider, d.action].filter(Boolean).join(', ') || name}</summary>
                  <pre className="mt-2 text-xs overflow-x-auto max-h-80">{JSON.stringify(d, null, 2)}</pre>
                </details>
              ))}
            </section>
          ))}
        </div>
      )}
    </div>
  );
}
