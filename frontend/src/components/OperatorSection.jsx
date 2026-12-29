import React, { useEffect, useMemo, useState } from 'react';
import { apiRequest } from '../api/client';
import AllTrips from './AllTrips';
import ConfirmButton from './ConfirmButton';
import TripContextBar from './TripContextBar';
import { inferTripContext, pickEditableItinerary } from '../utils/tripUtils';
import { dayKey, fmtSpan, inr, statusLabel } from '../utils/format';

/** Minutes and seconds until a held ticket goes back on sale. */
function Countdown({ until, onEnd }) {
  const [now, setNow] = useState(Date.now());
  const left = Math.max(0, Math.floor((new Date(until) - now) / 1000));
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  useEffect(() => { if (left === 0) onEnd(); }, [left === 0]); // eslint-disable-line react-hooks/exhaustive-deps
  const h = Math.floor(left / 3600);
  const mm = String(Math.floor((left % 3600) / 60)).padStart(2, '0');
  const ss = String(left % 60).padStart(2, '0');
  return <span className="tabular-nums">Held for {h ? `${h}:` : ''}{mm}:{ss}</span>;
}

export default function OperatorSection({
  activeTripId, tripDetail, trips = [], itineraries = [], groupedOverview = [], slots = [], holds = [], onOpenBookings, onSelectTrip, onRefresh, notify,
}) {
  const ctx = useMemo(() => inferTripContext(tripDetail, itineraries), [tripDetail, itineraries]);
  const members = tripDetail?.members || [];
  const cancelled = tripDetail?.trip?.status === 'CANCELLED';
  const editable = cancelled ? null : pickEditableItinerary(itineraries);
  const plannedSlots = new Set((editable?.legs || []).map((l) => l.slot_id).filter(Boolean));

  const [viewMode, setViewMode] = useState('active');
  const [seatsByLeg, setSeatsByLeg] = useState({});
  const [busy, setBusy] = useState(false);
  const [allSlots, setAllSlots] = useState(null);
  const [city, setCity] = useState(ctx.city);
  const [tripDatesOnly, setTripDatesOnly] = useState(true);

  useEffect(() => {
    apiRequest('/api/inventory/slots').then(setAllSlots).catch((err) => { setAllSlots([]); notify('error', err.message); });
  }, [holds, notify]);

  const cities = useMemo(() => [...new Set((allSlots || []).map((s) => s.city).filter(Boolean))].sort(), [allSlots]);
  const shown = (allSlots || []).filter((s) => {
    const day = dayKey(s.window_start);
    return (!city || s.city.toLowerCase() === city.toLowerCase()) && (!tripDatesOnly || (day >= ctx.startDate && day <= ctx.endDate));
  });

  async function run(action, message) {
    setBusy(true);
    try {
      await action();
      notify('success', message);
    } catch (err) {
      notify('error', err.message, err.pgDetail);
    } finally {
      setBusy(false);
      await onRefresh(activeTripId);
    }
  }

  const reserve = (slot, seats) =>
    run(() => apiRequest('/api/inventory/holds', { method: 'POST', body: JSON.stringify({ slot_id: slot.slot_id, leg_id: slot.leg_id, seats }) }), `${seats} ${seats === 1 ? 'seat' : 'seats'} held. Pay for the plan before the hold runs out.`);

  const addToPlan = (slot) =>
    run(
      () =>
        apiRequest(`/api/itineraries/${editable.itinerary_id}/legs`, {
          method: 'POST',
          body: JSON.stringify({
            kind: 'ATTRACTION',
            poi_id: slot.poi_id,
            slot_id: slot.slot_id,
            title: `${slot.poi_name}: ${slot.circuit}`.slice(0, 180),
            span_start: slot.window_start,
            span_end: slot.window_end,
            est_cost_inr: Number(slot.price_inr) * members.length,
            participant_ids: members.map((m) => m.user_id),
            supplier_meta: { seats: members.length, price_source: 'ticket_price', destination: slot.city },
          }),
        }),
      `Added to Plan v${editable.version}.`
    );

  return (
    <div className="color-block bg-block-coral space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="display-lg">Entry tickets</h2>
          <p className="text-sm text-ink/70 mt-1">Timed tickets for monuments. Holding seats keeps them for you while the group pays.</p>
        </div>
        <button type="button" className="btn-secondary" onClick={onOpenBookings}>Open Bookings &amp; Pay</button>
      </div>

      <TripContextBar tripDetail={tripDetail} itineraries={itineraries} tripsCount={trips.length} viewMode={viewMode} onViewModeChange={setViewMode} />

      {viewMode === 'grouped' ? (
        <AllTrips groups={groupedOverview} activeTripId={activeTripId} onOpen={(id) => { onSelectTrip(id); setViewMode('active'); }}>
          {(g) =>
            g.holds.length === 0 ? (
              <p className="text-xs text-ink/60">No tickets held or booked.</p>
            ) : (
              g.holds.map((h) => (
                <div key={h.hold_id} className="flex flex-wrap justify-between gap-2 text-sm border-t border-hairline-soft pt-2">
                  <span>{h.poi_name}, {h.seats} {h.seats === 1 ? 'seat' : 'seats'}</span>
                  <span className="text-ink/70">{statusLabel(h.state)}</span>
                </div>
              ))
            )
          }
        </AllTrips>
      ) : (
        <>
          <section className="editorial-card space-y-3">
            <h3 className="font-bold">Tickets in your plan</h3>
            {!slots.length && <p className="text-sm text-ink/65">No ticketed sights in the plan yet. Add one from the list below.</p>}
            {slots.map((slot) => {
              const seats = Number(seatsByLeg[slot.leg_id] ?? members.length);
              const hold = holds.find((h) => h.leg_id === slot.leg_id && ['HELD', 'CONFIRMED'].includes(h.state));
              const left = Number(slot.seats_remaining ?? slot.capacity_total - slot.seats_taken);
              const past = new Date(slot.window_start) <= new Date();
              return (
                <form
                  key={slot.leg_id}
                  onSubmit={(e) => { e.preventDefault(); reserve(slot, seats); }}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-md bg-surface-soft p-3"
                >
                  <div>
                    <div className="text-sm font-semibold">{slot.leg_title || slot.poi_name}</div>
                    <p className="text-xs text-ink/65">{fmtSpan(slot.window_start, slot.window_end)} · {inr(slot.price_inr)} each · {left} left</p>
                  </div>
                  {hold ? (
                    <div className="flex flex-wrap items-center gap-3 text-sm">
                      <span className="font-semibold">{hold.seats} {hold.seats === 1 ? 'seat' : 'seats'} {hold.state === 'CONFIRMED' ? 'booked' : ''}</span>
                      {hold.state === 'HELD' && (
                        <>
                          <Countdown until={hold.held_until} onEnd={() => onRefresh(activeTripId)} />
                          <ConfirmButton
                            disabled={busy}
                            question="Give these seats back?"
                            confirmLabel="Release"
                            onConfirm={() => run(() => apiRequest(`/api/inventory/holds/${hold.hold_id}/release`, { method: 'POST' }), 'Seats released.')}
                            className="btn-secondary text-xs py-1.5 px-3"
                          >
                            Release
                          </ConfirmButton>
                        </>
                      )}
                    </div>
                  ) : past ? (
                    <span className="text-sm text-ink/60">Already over</span>
                  ) : (
                    <div className="flex items-center gap-2">
                      <input
                        aria-label={`Seats for ${slot.poi_name}`}
                        type="number"
                        min="1"
                        max={Math.max(left, 1)}
                        value={seatsByLeg[slot.leg_id] ?? members.length}
                        onChange={(e) => setSeatsByLeg((prev) => ({ ...prev, [slot.leg_id]: e.target.value }))}
                        className="field-input w-20 text-center"
                      />
                      <button type="submit" className="btn-primary" disabled={busy || cancelled || !Number.isInteger(seats) || seats < 1 || seats > left}>Hold seats</button>
                    </div>
                  )}
                </form>
              );
            })}
          </section>

          <section className="editorial-card space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h3 className="font-bold">Find entry tickets</h3>
              <div className="flex flex-wrap items-center gap-3 text-sm">
                <select aria-label="City" className="field-input w-auto py-1.5" value={cities.find((c) => c.toLowerCase() === city.toLowerCase()) || ''} onChange={(e) => setCity(e.target.value)}>
                  <option value="">All cities</option>
                  {cities.map((c) => <option key={c}>{c}</option>)}
                </select>
                <label className="inline-flex items-center gap-1.5"><input type="checkbox" checked={tripDatesOnly} onChange={(e) => setTripDatesOnly(e.target.checked)} /> Only trip dates</label>
              </div>
            </div>
            {allSlots === null && <p className="text-sm text-ink/60">Loading tickets…</p>}
            {allSlots && !shown.length && <p className="text-sm text-ink/65">No tickets match. Try another city or untick Only trip dates.</p>}
            <ul className="max-h-[28rem] overflow-y-auto">
              {shown.slice(0, 60).map((s) => {
                const outside = dayKey(s.window_start) < ctx.startDate || dayKey(s.window_start) > ctx.endDate;
                const left = Number(s.seats_remaining ?? s.capacity_total - s.seats_taken);
                return (
                  <li key={s.slot_id} className="flex flex-wrap items-center justify-between gap-2 py-2.5 border-t border-hairline-soft text-sm">
                    <div>
                      <div className="font-semibold">{s.poi_name} <span className="font-normal text-ink/65">· {s.circuit}</span></div>
                      <div className="text-xs text-ink/65">{fmtSpan(s.window_start, s.window_end)} · {inr(s.price_inr)} each · {left} left</div>
                    </div>
                    {plannedSlots.has(s.slot_id) ? (
                      <span className="text-xs text-ink/60">In your plan</span>
                    ) : outside ? (
                      <span className="text-xs text-ink/60">Outside trip dates</span>
                    ) : left < members.length ? (
                      <span className="text-xs text-ink/60">Not enough seats</span>
                    ) : editable ? (
                      <button type="button" disabled={busy} onClick={() => addToPlan(s)} className="btn-secondary text-xs py-1.5 px-3">Add to plan</button>
                    ) : null}
                  </li>
                );
              })}
            </ul>
            {!editable && !cancelled && <p className="text-xs text-ink/60">{itineraries.length ? 'The plan is booked, so tickets can no longer be added.' : 'Make a plan under Itinerary first, then add tickets to it.'}</p>}
          </section>

          {holds.some((h) => ['RELEASED', 'EXPIRED'].includes(h.state)) && (
            <details className="editorial-card text-sm">
              <summary className="font-bold cursor-pointer">Earlier holds</summary>
              <ul className="mt-2">
                {holds.filter((h) => ['RELEASED', 'EXPIRED'].includes(h.state)).map((h) => (
                  <li key={h.hold_id} className="flex justify-between gap-2 py-1.5 border-t border-hairline-soft">
                    <span>{h.poi_name}, {h.seats} {h.seats === 1 ? 'seat' : 'seats'}</span>
                    <span className="text-ink/65">{statusLabel(h.state)}</span>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </>
      )}
    </div>
  );
}
