import React, { useMemo, useState } from 'react';
import { Sparkles, CalendarClock, Trash2, Pencil } from 'lucide-react';
import { apiRequest } from '../api/client';
import AllTrips from './AllTrips';
import ConfirmButton from './ConfirmButton';
import TripContextBar from './TripContextBar';
import { groupBudget, inferTripContext, pickEditableItinerary } from '../utils/tripUtils';
import { dayKey, fmtTime, inr, istDateTime, legLabel, legWhen, statusLabel } from '../utils/format';

const PRICE_NOTES = {
  distance_estimate: 'estimated from distance',
  typical_rate: 'typical rate',
  ai_estimate: 'AI estimate',
  ticket_price: 'ticket price',
  live_fare: 'live fare',
  live_rate: 'live rate',
};

const inputTime = (value) => `${dayKey(value)}T${fmtTime(value)}`;

function DraftReport({ report, onClose }) {
  const steps = (report.self_correction_trace || []).filter((t) => t.self_correction || t.status === 'rejected_by_postgres');
  const byAi = report.engine && report.engine !== 'rules';
  return (
    <div className="editorial-card space-y-2 text-sm" role="status">
      <div className="flex items-start justify-between gap-3">
        <strong>
          Plan v{report.itinerary.version} is ready{byAi ? ' (written by AI, checked by the database)' : ' (made without AI: no AI service answered)'}
        </strong>
        <button type="button" onClick={onClose} className="text-xs underline">Close</button>
      </div>
      {(report.notes || []).map((note) => <p key={note} className="text-ink/75">{note}</p>)}
      {steps.length > 0 && (
        <details open={steps.some((s) => s.status === 'rejected_by_postgres')}>
          <summary className="cursor-pointer text-xs font-semibold">{steps.length} {steps.length === 1 ? 'fix' : 'fixes'} made while planning</summary>
          <ol className="mt-2 space-y-1.5 text-xs">
            {steps.map((s, i) => (
              <li key={i} className={`rounded-md border p-2 ${s.status === 'rejected_by_postgres' ? 'bg-rose-50 border-rose-200' : 'bg-surface-soft border-hairline-soft'}`}>
                {s.title && <strong>{s.title}: </strong>}
                {s.status === 'rejected_by_postgres' && <span>the database refused {s.when} (<code>{s.constraint || s.sqlstate}</code>). </span>}
                {s.self_correction}
              </li>
            ))}
          </ol>
        </details>
      )}
    </div>
  );
}

export default function PlannerSection({ activeTripId, tripDetail, trips = [], groupedOverview = [], itineraries = [], onSelectTrip, onRefresh, notify }) {
  const ctx = useMemo(() => inferTripContext(tripDetail, itineraries), [tripDetail, itineraries]);
  const members = tripDetail?.members || [];
  const cancelled = tripDetail?.trip?.status === 'CANCELLED';
  const editable = pickEditableItinerary(itineraries);

  const [viewMode, setViewMode] = useState('active');
  const [prompt, setPrompt] = useState('');
  const [forceClash, setForceClash] = useState(false);
  const [drafting, setDrafting] = useState(false);
  const [report, setReport] = useState(null);
  const [busy, setBusy] = useState(false);

  const blankLeg = { legId: null, title: '', start: `${ctx.startDate}T09:00`, end: `${ctx.startDate}T11:00`, cost: '', people: members.map((m) => m.user_id) };
  const [form, setForm] = useState(blankLeg);
  const setField = (field) => (e) => setForm((f) => ({ ...f, [field]: e.target.value }));

  async function run(action, message) {
    setBusy(true);
    try {
      await action();
      notify('success', message);
      await onRefresh(activeTripId);
      return true;
    } catch (err) {
      notify('error', err.message, err.pgDetail);
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function handleDraft(e) {
    e.preventDefault();
    setDrafting(true);
    setReport(null);
    try {
      const res = await apiRequest('/api/itineraries/ai-draft', {
        method: 'POST',
        body: JSON.stringify({ trip_id: activeTripId, prompt, inject_overlap_test: forceClash }),
      });
      setReport(res);
      setPrompt('');
      onRefresh(activeTripId);
    } catch (err) {
      notify('error', err.message, err.pgDetail);
    } finally {
      setDrafting(false);
    }
  }

  async function handleSaveLeg(e) {
    e.preventDefault();
    const body = {
      title: form.title.trim(),
      span_start: istDateTime(form.start),
      span_end: istDateTime(form.end),
      est_cost_inr: Number(form.cost || 0),
    };
    const saved = form.legId
      ? await run(() => apiRequest(`/api/itineraries/legs/${form.legId}`, { method: 'PATCH', body: JSON.stringify(body) }), 'Stop updated.')
      : await run(
          () =>
            apiRequest(`/api/itineraries/${editable.itinerary_id}/legs`, {
              method: 'POST',
              body: JSON.stringify({ ...body, kind: 'ACTIVITY', participant_ids: form.people }),
            }),
          `Added to Plan v${editable.version}.`
        );
    if (saved) setForm(blankLeg);
  }

  const togglePerson = (id) =>
    setForm((f) => ({ ...f, people: f.people.includes(id) ? f.people.filter((p) => p !== id) : [...f.people, id] }));

  return (
    <div className="color-block bg-block-lilac space-y-6">
      <div>
        <h2 className="display-lg">Itinerary</h2>
        <p className="text-sm text-ink/70 mt-1">Ask for a plan in your own words, or add stops yourself. Nobody can be booked in two places at once.</p>
      </div>

      <TripContextBar tripDetail={tripDetail} itineraries={itineraries} tripsCount={trips.length} viewMode={viewMode} onViewModeChange={setViewMode} />

      {viewMode === 'grouped' ? (
        <AllTrips groups={groupedOverview} activeTripId={activeTripId} onOpen={(id) => { onSelectTrip(id); setViewMode('active'); }}>
          {(g) =>
            g.itineraries.length === 0 ? (
              <p className="text-xs text-ink/60">No plan yet.</p>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                {g.itineraries.map((it) => (
                  <div key={it.itinerary_id} className="rounded-md bg-surface-soft p-3 text-xs space-y-1">
                    <div className="flex justify-between gap-2 font-semibold">
                      <span>Plan v{it.version} · {statusLabel(it.status)}</span>
                      <span>{inr(it.total_cost_inr)}</span>
                    </div>
                    <p className="text-ink/75 line-clamp-2">{it.summary}</p>
                    <p className="text-ink/60">{it.leg_count} stops</p>
                  </div>
                ))}
              </div>
            )
          }
        </AllTrips>
      ) : (
        <>
          <form onSubmit={handleDraft} className="editorial-card space-y-3">
            <div className="flex flex-col md:flex-row gap-3">
              <input
                aria-label="What kind of trip do you want?"
                placeholder={`e.g. Relaxed trip to ${ctx.city || 'Jaipur'} by train, forts and local food, under ₹60,000`}
                className="field-input flex-1"
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                minLength={5}
                required
                disabled={cancelled}
              />
              <button type="submit" disabled={drafting || cancelled} className="btn-magenta shrink-0">
                <Sparkles className="w-4 h-4" /> {drafting ? 'Planning…' : 'Make a plan'}
              </button>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-ink/65">
              <span>{drafting ? 'Checking dates, tickets, travel times and budget. This takes about 10 to 20 seconds.' : 'Uses the trip dates, home cities, budget and preferences you saved.'}</span>
              <label className="inline-flex items-center gap-1.5">
                <input type="checkbox" checked={forceClash} onChange={(e) => setForceClash(e.target.checked)} />
                Demo: force a time clash
              </label>
            </div>
          </form>

          {report && <DraftReport report={report} onClose={() => setReport(null)} />}

          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
            <div className="lg:col-span-2 space-y-4">
              {itineraries.length === 0 && (
                <div className="editorial-card p-8 text-center text-sm text-ink/65">No plan yet. Describe the trip you want above and press Make a plan.</div>
              )}
              {itineraries.map((it) => {
                const locked = it.status === 'CONFIRMED' || cancelled;
                const voted = ['PROPOSED', 'APPROVED'].includes(it.status);
                const total = it.legs.reduce((sum, l) => sum + Number(l.est_cost_inr), 0);
                return (
                  <article key={it.itinerary_id} className="editorial-card space-y-3">
                    <div className="flex flex-wrap items-start justify-between gap-2 pb-2.5 border-b border-hairline-soft">
                      <div className="min-w-0 flex-1">
                        <h3 className="font-bold">Plan v{it.version} <span className="font-normal text-ink/60">· {statusLabel(it.status)} · {inr(total)}</span></h3>
                        {groupBudget(tripDetail) > 0 && (
                          <p className={`text-xs mt-0.5 ${total > groupBudget(tripDetail) ? 'text-rose-700 font-semibold' : 'text-ink/65'}`}>
                            {total > groupBudget(tripDetail)
                              ? `${inr(total - groupBudget(tripDetail))} over the ${inr(groupBudget(tripDetail))} budget`
                              : `Within the ${inr(groupBudget(tripDetail))} budget`}
                          </p>
                        )}
                        <p className="text-sm text-ink/75 mt-0.5">{it.summary}</p>
                        {voted && !cancelled && <p className="text-xs text-ink/60 mt-1">Changing this plan clears the votes, so the group votes again.</p>}
                      </div>
                      {it.status === 'DRAFT' && !cancelled && (
                        <button
                          type="button"
                          disabled={busy || !it.legs.length}
                          onClick={() =>
                            run(
                              () => apiRequest('/api/voting/proposals', { method: 'POST', body: JSON.stringify({ trip_id: activeTripId, itinerary_id: it.itinerary_id }) }),
                              'Voting is open. Everyone in the trip can vote under Approvals.'
                            )
                          }
                          className="btn-primary text-xs py-1.5 px-4"
                        >
                          Start vote
                        </button>
                      )}
                    </div>
                    <ul className="space-y-2">
                      {it.legs.map((leg) => (
                        <li key={leg.leg_id} className="rounded-md bg-surface-soft p-3 flex flex-wrap sm:flex-nowrap justify-between items-start gap-x-3 gap-y-2 text-sm">
                          <div className="min-w-0">
                            <span className="text-[11px] font-semibold bg-white border border-hairline px-1.5 py-0.5 rounded mr-2">{legLabel(leg)}</span>
                            <span className="font-medium">{leg.title}</span>
                            <div className="text-xs mt-1 flex items-center gap-1 text-ink/70">
                              <CalendarClock className="w-3.5 h-3.5 shrink-0" /> {legWhen(leg)}
                            </div>
                            {leg.participants?.length > 0 && leg.participants.length < members.length && (
                              <div className="text-xs text-ink/60 mt-0.5">For {leg.participants.map((p) => p.full_name.split(' ')[0]).join(', ')}</div>
                            )}
                          </div>
                          <div className="flex items-center gap-2 shrink-0 ml-auto">
                            <div className="text-right">
                              <div className="font-semibold">{inr(leg.est_cost_inr)}</div>
                              {PRICE_NOTES[leg.supplier_meta?.price_source] && <div className="text-[11px] text-ink/55">{PRICE_NOTES[leg.supplier_meta.price_source]}</div>}
                            </div>
                            {!locked && (
                              <>
                                {!leg.slot_id && (
                                  <button
                                    type="button"
                                    aria-label={`Edit ${leg.title}`}
                                    onClick={() => setForm({ legId: leg.leg_id, title: leg.title, start: inputTime(leg.span_start), end: inputTime(leg.span_end), cost: leg.est_cost_inr, people: [] })}
                                    className="p-1 text-black/50 hover:text-black"
                                  >
                                    <Pencil className="w-3.5 h-3.5" />
                                  </button>
                                )}
                                <ConfirmButton
                                  aria-label={`Remove ${leg.title}`}
                                  question={voted ? 'Remove it and vote again?' : 'Remove this stop?'}
                                  confirmLabel="Remove"
                                  onConfirm={() => run(() => apiRequest(`/api/itineraries/legs/${leg.leg_id}`, { method: 'DELETE' }), 'Stop removed.')}
                                  className="p-1 text-black/50 hover:text-rose-600"
                                >
                                  <Trash2 className="w-3.5 h-3.5" />
                                </ConfirmButton>
                              </>
                            )}
                          </div>
                        </li>
                      ))}
                      {!it.legs.length && <li className="text-sm text-ink/60">No stops yet.</li>}
                    </ul>
                  </article>
                );
              })}
            </div>

            <form onSubmit={handleSaveLeg} className="editorial-card space-y-3 h-fit">
              <h3 className="font-bold">{form.legId ? 'Edit stop' : 'Add a stop'}</h3>
              {!editable && !form.legId ? (
                <p className="text-sm text-ink/65">{itineraries.length ? 'The booked plan can no longer be changed.' : 'Make a plan first, then add your own stops to it.'}</p>
              ) : (
                <fieldset disabled={busy || cancelled} className="space-y-3">
                  {!form.legId && <p className="text-xs text-ink/65">Goes into Plan v{editable.version}.</p>}
                  <label className="block text-xs font-semibold">What
                    <input className="field-input mt-1" placeholder="e.g. Dinner at Pinch of Spice" value={form.title} onChange={setField('title')} minLength={2} required />
                  </label>
                  <label className="block text-xs font-semibold">Starts
                    <input className="field-input mt-1" type="datetime-local" value={form.start} onChange={setField('start')} required />
                  </label>
                  <label className="block text-xs font-semibold">Ends
                    <input className="field-input mt-1" type="datetime-local" value={form.end} min={form.start} onChange={setField('end')} required />
                  </label>
                  <label className="block text-xs font-semibold">Cost for the group (₹)
                    <input className="field-input mt-1" type="number" min="0" step="0.01" placeholder="0" value={form.cost} onChange={setField('cost')} />
                  </label>
                  {!form.legId && members.length > 1 && (
                    <fieldset className="text-xs">
                      <legend className="font-semibold mb-1">Who is going</legend>
                      <div className="flex flex-wrap gap-x-3 gap-y-1">
                        {members.map((m) => (
                          <label key={m.user_id} className="inline-flex items-center gap-1.5">
                            <input type="checkbox" checked={form.people.includes(m.user_id)} onChange={() => togglePerson(m.user_id)} /> {m.full_name.split(' ')[0]}
                          </label>
                        ))}
                      </div>
                    </fieldset>
                  )}
                  <button type="submit" disabled={!form.legId && !form.people.length} className="btn-primary w-full">{form.legId ? 'Save changes' : 'Add stop'}</button>
                  {form.legId && <button type="button" onClick={() => setForm(blankLeg)} className="btn-secondary w-full">Cancel</button>}
                </fieldset>
              )}
            </form>
          </div>
        </>
      )}
    </div>
  );
}
