import React, { useEffect, useState } from 'react';
import { ArrowRight, Plus, Trash2 } from 'lucide-react';
import { apiRequest } from '../api/client';
import ConfirmButton from './ConfirmButton';
import { dayKey, fmtDateRange, inr, statusLabel } from '../utils/format';

// Each kind of preference is stored in the shape the planner reads.
const PREFERENCES = {
  DIET: { label: 'Food', placeholder: 'e.g. vegetarian, no nuts', toValue: (v) => ({ preference: v }) },
  MOBILITY: { label: 'Getting around', placeholder: 'e.g. avoid long stairs', toValue: (v) => ({ note: v }) },
  DEPARTURE_TIME: { label: 'Do not leave before', type: 'time', toValue: (v) => ({ earliest_departure: v }) },
  PACE: { label: 'Most activities in a day', type: 'number', placeholder: '3', toValue: (v) => ({ max_activities_per_day: Number(v) }) },
  OTHER: { label: 'Anything else', placeholder: 'e.g. loves museums', toValue: (v) => ({ note: v }) },
  BUDGET: { label: 'Budget', toValue: (v) => ({ note: v }) },
};
const preferenceText = (c) => (c.value && typeof c.value === 'object' ? Object.values(c.value).join(', ') : String(c.value));

const Field = ({ label, children }) => (
  <label className="block text-xs font-semibold">{label}{children}</label>
);

function TripForm({ initial, submitLabel, onSubmit, onCancel, creating = false }) {
  const [form, setForm] = useState(initial);
  const [busy, setBusy] = useState(false);
  const set = (field) => (e) => setForm((f) => ({ ...f, [field]: e.target.value }));
  return (
    <form
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        await onSubmit(form);
        setBusy(false);
      }}
      className="grid grid-cols-1 sm:grid-cols-2 gap-4"
    >
      <div className="sm:col-span-2">
        <Field label="Trip name"><input className="field-input mt-1" placeholder="e.g. Rajasthan in winter" value={form.title} onChange={set('title')} minLength={3} required /></Field>
      </div>
      <Field label="First day"><input type="date" min={creating ? dayKey() : undefined} className="field-input mt-1" value={form.start_date} onChange={set('start_date')} required /></Field>
      <Field label="Last day"><input type="date" min={form.start_date || dayKey()} className="field-input mt-1" value={form.end_date} onChange={set('end_date')} required /></Field>
      <Field label="Approvals needed (% of members)"><input type="number" min="1" max="100" className="field-input mt-1" value={form.quorum_pct} onChange={set('quorum_pct')} required /></Field>
      {creating ? (
        <>
          <Field label="Your budget (₹)"><input type="number" min="0" placeholder="20000" className="field-input mt-1" value={form.budget} onChange={set('budget')} required /></Field>
          <Field label="You travel from"><input className="field-input mt-1" placeholder="e.g. Bengaluru" value={form.city} onChange={set('city')} minLength={2} required /></Field>
        </>
      ) : (
        <Field label="Group budget (₹)"><input type="number" min="1" placeholder="Not set" className="field-input mt-1" value={form.group_budget_inr} onChange={set('group_budget_inr')} /></Field>
      )}
      <div className="sm:col-span-2 flex justify-end gap-2">
        {onCancel && <button type="button" onClick={onCancel} className="btn-secondary text-sm py-2">Cancel</button>}
        <button type="submit" disabled={busy} className="btn-primary text-sm py-2">{busy ? 'Saving…' : submitLabel}</button>
      </div>
    </form>
  );
}

export default function TripsSection({ trips = [], activeTripId, setActiveTripId, tripDetail, allUsers = [], currentUser, onNavigateTab, onRefresh, notify }) {
  const [view, setView] = useState('all'); // 'all' | 'current' | 'new'
  const [editing, setEditing] = useState(false);
  const [invite, setInvite] = useState({ user_id: '', budget: '', city: '' });
  const [me, setMe] = useState(null); // my own budget and city while editing
  const [pref, setPref] = useState({ kind: 'DIET', value: '', must: true });

  // The header can switch trips while this screen is open.
  useEffect(() => { setEditing(false); setMe(null); }, [activeTripId]);

  const trip = tripDetail?.trip;
  const members = tripDetail?.members || [];
  const constraints = tripDetail?.constraints || [];
  const isOrganizer = trip?.organizer_id === currentUser?.user_id;
  const cancelled = trip?.status === 'CANCELLED';
  const candidates = allUsers.filter((u) => !members.some((m) => m.user_id === u.user_id));

  async function run(path, method, body, message) {
    try {
      const res = await apiRequest(path, { method, ...(body ? { body: JSON.stringify(body) } : {}) });
      notify('success', message);
      return res ?? true;
    } catch (err) {
      notify('error', err.message, err.pgDetail);
      return null;
    }
  }

  async function createTrip(form) {
    const created = await run('/api/trips', 'POST', {
      title: form.title.trim(),
      start_date: form.start_date,
      end_date: form.end_date,
      quorum_pct: Number(form.quorum_pct),
      organizer_budget_ceiling: Number(form.budget),
      organizer_joining_city: form.city.trim(),
    }, `"${form.title.trim()}" is ready. Add your group next.`);
    if (!created) return;
    await onRefresh(created.trip_id);
    setActiveTripId(created.trip_id);
    setView('current');
  }

  async function saveTrip(form) {
    const ok = await run(`/api/trips/${activeTripId}`, 'PATCH', {
      title: form.title.trim(),
      start_date: form.start_date,
      end_date: form.end_date,
      quorum_pct: Number(form.quorum_pct),
      group_budget_inr: form.group_budget_inr ? Number(form.group_budget_inr) : null,
    }, 'Trip updated.');
    if (!ok) return;
    setEditing(false);
    onRefresh(activeTripId);
  }

  async function act(path, method, body, message, after) {
    if (await run(path, method, body, message)) {
      after?.();
      onRefresh(activeTripId);
    }
  }

  const tabs = [['all', `All trips (${trips.length})`], ...(trip ? [['current', 'This trip']] : []), ['new', 'New trip']];

  return (
    <div className="color-block bg-block-lime space-y-6">
      <div>
        <h2 className="display-lg">Trips</h2>
        <p className="text-sm text-ink/70 mt-1">Start a trip, choose who is coming, and set what matters to each person.</p>
      </div>

      <div className="inline-flex flex-wrap gap-1 p-1 rounded-2xl bg-white/70 border border-hairline text-sm">
        {tabs.map(([id, label]) => (
          <button key={id} type="button" aria-pressed={view === id} onClick={() => setView(id)} className={`px-4 py-1.5 rounded-xl ${view === id ? 'bg-black text-white font-semibold' : 'text-ink/70 hover:text-ink'}`}>
            {label}
          </button>
        ))}
      </div>

      {view === 'all' && (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5">
          {trips.map((t) => {
            const isActive = t.trip_id === activeTripId;
            return (
              <article key={t.trip_id} className={`editorial-card flex flex-col gap-3 ${isActive ? 'ring-2 ring-black' : ''}`}>
                <div className="flex-1">
                  <h3 className="font-bold text-lg leading-snug">{t.title}</h3>
                  <p className="text-sm text-ink/70 mt-1">{fmtDateRange(t.start_date, t.end_date)}</p>
                  <p className="text-sm text-ink/70 mt-2">
                    {statusLabel(t.status, 'trip')} · {t.member_count} {Number(t.member_count) === 1 ? 'member' : 'members'} · organised by {t.organizer_name}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => { setActiveTripId(t.trip_id); setView('current'); }}
                  className={`${isActive ? 'btn-primary' : 'btn-secondary'} text-sm py-2`}
                >
                  {isActive ? 'Trip details' : 'Switch to this trip'} <ArrowRight className="w-3.5 h-3.5" />
                </button>
              </article>
            );
          })}
          {trips.length === 0 && (
            <div className="col-span-full editorial-card p-10 text-center space-y-3">
              <h3 className="font-bold">No trips yet</h3>
              <p className="text-sm text-ink/65">Create one and add the people you are travelling with.</p>
              <button type="button" onClick={() => setView('new')} className="btn-primary text-sm py-2"><Plus className="w-4 h-4" /> New trip</button>
            </div>
          )}
        </div>
      )}

      {view === 'new' && (
        <div className="editorial-card max-w-2xl">
          <TripForm
            creating
            initial={{ title: '', start_date: '', end_date: '', quorum_pct: 60, budget: '', city: currentUser?.home_city || '' }}
            submitLabel="Create trip"
            onSubmit={createTrip}
            onCancel={() => setView('all')}
          />
        </div>
      )}

      {view === 'current' && !trip && <p className="editorial-card text-sm">Loading the trip…</p>}
      {view === 'current' && trip && (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
          <div className="lg:col-span-2 space-y-6 min-w-0">
            <section className="editorial-card space-y-4">
              {editing ? (
                <TripForm
                  initial={{ title: trip.title, start_date: trip.start_date, end_date: trip.end_date, quorum_pct: trip.quorum_pct, group_budget_inr: trip.group_budget_inr ? Number(trip.group_budget_inr) : '' }}
                  submitLabel="Save changes"
                  onSubmit={saveTrip}
                  onCancel={() => setEditing(false)}
                />
              ) : (
                <>
                  <div>
                    <h3 className="text-xl font-bold">{trip.title}</h3>
                    <p className="text-sm text-ink/70 mt-1">{fmtDateRange(trip.start_date, trip.end_date)} · {statusLabel(trip.status, 'trip')}</p>
                    <p className="text-sm text-ink/70">
                      {trip.quorum_pct}% of members must approve a plan · {trip.group_budget_inr ? `group budget ${inr(trip.group_budget_inr)}` : 'no group budget set'}
                    </p>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <button type="button" onClick={() => onNavigateTab('itinerary')} className="btn-primary text-sm py-2">Open itinerary</button>
                    {isOrganizer && !cancelled && (
                      <>
                        <button type="button" onClick={() => setEditing(true)} className="btn-secondary text-sm py-2">Edit trip</button>
                        <ConfirmButton
                          question="Cancel this trip for everyone? This cannot be undone."
                          confirmLabel="Cancel trip"
                          onConfirm={() => act(`/api/trips/${activeTripId}/cancel`, 'POST', null, 'Trip cancelled.')}
                          className="btn-secondary text-sm py-2 text-rose-700"
                        >
                          Cancel trip
                        </ConfirmButton>
                      </>
                    )}
                  </div>
                </>
              )}
            </section>

            <section className="editorial-card space-y-3">
              <h3 className="font-bold">Members ({members.length})</h3>
              <ul>
                {members.map((m) => {
                  const isMe = m.user_id === currentUser?.user_id;
                  return (
                    <li key={m.user_id} className="py-3 border-t border-hairline-soft first:border-t-0 text-sm">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div>
                          <strong className="font-semibold">{m.full_name}{isMe ? ' (you)' : ''}</strong>
                          {m.role === 'ORGANIZER' && <span className="text-ink/60"> · organiser</span>}
                          <div className="text-xs text-ink/65">From {m.joining_city} · budget {inr(m.budget_ceiling)}</div>
                        </div>
                        {!cancelled && (
                          <div className="flex items-center gap-2">
                            {isMe && !me && (
                              <button type="button" onClick={() => setMe({ joining_city: m.joining_city, budget_ceiling: Number(m.budget_ceiling) })} className="btn-secondary text-xs py-1.5 px-3">Edit</button>
                            )}
                            {m.role !== 'ORGANIZER' && (isOrganizer || isMe) && (
                              <ConfirmButton
                                question={isMe ? 'Leave this trip?' : `Remove ${m.full_name.split(' ')[0]}?`}
                                confirmLabel={isMe ? 'Leave' : 'Remove'}
                                onConfirm={() => act(`/api/trips/${activeTripId}/members/${m.user_id}`, 'DELETE', null, isMe ? 'You left the trip.' : `${m.full_name} was removed.`)}
                                className="btn-secondary text-xs py-1.5 px-3"
                              >
                                {isMe ? 'Leave trip' : 'Remove'}
                              </ConfirmButton>
                            )}
                          </div>
                        )}
                      </div>
                      {isMe && me && (
                        <form
                          className="mt-3 flex flex-wrap items-end gap-3"
                          onSubmit={(e) => {
                            e.preventDefault();
                            act(`/api/trips/${activeTripId}/members/me`, 'PATCH', { joining_city: me.joining_city.trim(), budget_ceiling: Number(me.budget_ceiling) }, 'Your details are updated.', () => setMe(null));
                          }}
                        >
                          <Field label="You travel from"><input className="field-input mt-1 py-1.5" value={me.joining_city} onChange={(e) => setMe({ ...me, joining_city: e.target.value })} minLength={2} required /></Field>
                          <Field label="Your budget (₹)"><input type="number" min="0" className="field-input mt-1 py-1.5" value={me.budget_ceiling} onChange={(e) => setMe({ ...me, budget_ceiling: e.target.value })} required /></Field>
                          <button type="submit" className="btn-primary text-xs py-2">Save</button>
                          <button type="button" onClick={() => setMe(null)} className="btn-secondary text-xs py-2">Cancel</button>
                        </form>
                      )}
                    </li>
                  );
                })}
              </ul>
            </section>

            <section className="editorial-card space-y-3">
              <div>
                <h3 className="font-bold">Preferences</h3>
                <p className="text-xs text-ink/65">The planner follows these when it makes a plan.</p>
              </div>
              <ul>
                {constraints.map((c) => (
                  <li key={c.constraint_id} className="flex items-center justify-between gap-2 py-2 border-t border-hairline-soft first:border-t-0 text-sm">
                    <span>
                      <strong className="font-semibold">{c.full_name}</strong> · {PREFERENCES[c.kind]?.label || c.kind}: {preferenceText(c)}
                      <span className="text-ink/60">{c.is_hard ? ' (must have)' : ' (nice to have)'}</span>
                    </span>
                    {!cancelled && (isOrganizer || c.user_id === currentUser?.user_id) && (
                      <ConfirmButton
                        aria-label={`Remove ${c.full_name}'s preference`}
                        question="Remove it?"
                        confirmLabel="Remove"
                        onConfirm={() => act(`/api/trips/${activeTripId}/constraints/${c.constraint_id}`, 'DELETE', null, 'Preference removed.')}
                        className="p-1 text-black/50 hover:text-rose-600"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </ConfirmButton>
                    )}
                  </li>
                ))}
                {!constraints.length && <li className="text-sm text-ink/60">None yet.</li>}
              </ul>
              {!cancelled && (
                <form
                  className="flex flex-wrap items-end gap-3 pt-3 border-t border-hairline-soft"
                  onSubmit={(e) => {
                    e.preventDefault();
                    act(`/api/trips/${activeTripId}/constraints`, 'POST', { user_id: currentUser.user_id, kind: pref.kind, value: PREFERENCES[pref.kind].toValue(pref.value.trim()), is_hard: pref.must }, 'Preference saved.', () => setPref({ ...pref, value: '' }));
                  }}
                >
                  <Field label="Add yours">
                    <select className="field-input mt-1 py-1.5" value={pref.kind} onChange={(e) => setPref({ ...pref, kind: e.target.value, value: '' })}>
                      {Object.entries(PREFERENCES).filter(([k]) => k !== 'BUDGET').map(([k, p]) => <option key={k} value={k}>{p.label}</option>)}
                    </select>
                  </Field>
                  <input
                    aria-label={PREFERENCES[pref.kind].label}
                    type={PREFERENCES[pref.kind].type || 'text'}
                    min={pref.kind === 'PACE' ? 1 : undefined}
                    max={pref.kind === 'PACE' ? 8 : undefined}
                    placeholder={PREFERENCES[pref.kind].placeholder}
                    className="field-input py-1.5 flex-1 min-w-[10rem] w-auto"
                    value={pref.value}
                    onChange={(e) => setPref({ ...pref, value: e.target.value })}
                    maxLength={120}
                    required
                  />
                  <label className="inline-flex items-center gap-1.5 text-xs py-2"><input type="checkbox" checked={pref.must} onChange={(e) => setPref({ ...pref, must: e.target.checked })} /> Must have</label>
                  <button type="submit" className="btn-primary text-xs py-2">Add</button>
                </form>
              )}
            </section>
          </div>

          {isOrganizer && !cancelled && (
            <form
              className="editorial-card h-fit space-y-3"
              onSubmit={(e) => {
                e.preventDefault();
                act(`/api/trips/${activeTripId}/members`, 'POST', { user_id: Number(invite.user_id), role: 'MEMBER', budget_ceiling: Number(invite.budget), joining_city: invite.city.trim() }, 'Member added.', () => setInvite({ user_id: '', budget: '', city: '' }));
              }}
            >
              <h3 className="font-bold">Add a member</h3>
              <Field label="Person">
                <select
                  className="field-input mt-1"
                  value={invite.user_id}
                  onChange={(e) => setInvite({ ...invite, user_id: e.target.value, city: candidates.find((u) => u.user_id === Number(e.target.value))?.home_city || '' })}
                  required
                >
                  <option value="">Choose a person</option>
                  {candidates.map((u) => <option key={u.user_id} value={u.user_id}>{u.full_name}{u.home_city ? ` (${u.home_city})` : ''}</option>)}
                </select>
              </Field>
              <Field label="Travels from"><input className="field-input mt-1" placeholder="e.g. Mumbai" value={invite.city} onChange={(e) => setInvite({ ...invite, city: e.target.value })} minLength={2} required /></Field>
              <Field label="Budget (₹)"><input type="number" min="0" placeholder="20000" className="field-input mt-1" value={invite.budget} onChange={(e) => setInvite({ ...invite, budget: e.target.value })} required /></Field>
              <button type="submit" disabled={!invite.user_id} className="btn-primary w-full">Add member</button>
              {!candidates.length && <p className="text-xs text-ink/60">Everyone with an account is already in this trip.</p>}
            </form>
          )}
        </div>
      )}
    </div>
  );
}
