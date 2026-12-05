import React, { useState } from 'react';
import { apiRequest } from '../api/client';

export default function OperatorSection({ slots, holds, activeTripId, memberCount, onRefresh, onOpenBookings, notify }) {
  const [seatsByLeg, setSeatsByLeg] = useState({});
  const [pending, setPending] = useState(null);

  async function reserve(slot, seats) {
    setPending(`leg-${slot.leg_id}`);
    try {
      await apiRequest('/api/inventory/holds', {
        method: 'POST',
        body: JSON.stringify({ slot_id: slot.slot_id, leg_id: slot.leg_id, seats }),
      });
      notify('success', `Reserved ${seats} ${seats === 1 ? 'seat' : 'seats'} for this trip.`);
      await onRefresh(activeTripId);
    } catch (err) {
      notify('error', err.message, err.pgDetail);
    } finally {
      setPending(null);
    }
  }

  async function release(holdId) {
    setPending(`hold-${holdId}`);
    try {
      await apiRequest(`/api/inventory/holds/${holdId}/release`, { method: 'POST' });
      notify('success', 'Reservation released.');
      await onRefresh(activeTripId);
    } catch (err) {
      notify('error', err.message, err.pgDetail);
    } finally {
      setPending(null);
    }
  }

  return (
    <div className="color-block bg-block-coral space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="display-lg">Entry Tickets</h2>
        <button type="button" className="btn-secondary" onClick={onOpenBookings}>Open Bookings & Pay</button>
      </div>
      <section className="editorial-card space-y-3">
        <h3 className="font-bold">Timed entry on the current itinerary</h3>
        {!slots.length && <p className="text-sm text-black/60">Add a timed-entry attraction to this trip’s itinerary to reserve seats.</p>}
        {slots.map((slot) => {
          const seats = Number(seatsByLeg[slot.leg_id] ?? memberCount);
          const existing = holds.find((hold) => hold.leg_id === slot.leg_id && ['HELD', 'CONFIRMED'].includes(hold.state));
          const remaining = Number(slot.seats_remaining ?? slot.capacity_total - slot.seats_taken);
          const departure = slot.window_start && new Date(slot.window_start).toLocaleString('en-IN');
          return (
            <form key={slot.leg_id} onSubmit={(event) => { event.preventDefault(); reserve(slot, seats); }} className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-hairline bg-surface-soft p-3">
              <div>
                <div className="text-sm font-semibold">{slot.leg_title || slot.poi_name}</div>
                <p className="text-xs text-black/65">{departure} · ₹{Number(slot.price_inr).toLocaleString('en-IN')} per seat · {remaining} available</p>
              </div>
              {existing ? <span className="text-xs font-semibold">{existing.seats} {existing.state === 'CONFIRMED' ? 'confirmed' : 'held'}</span> : <div className="flex items-center gap-2">
                <input aria-label={`Seats for ${slot.poi_name}`} type="number" min="1" max={Math.max(remaining, 1)} value={seatsByLeg[slot.leg_id] ?? memberCount} onChange={(event) => setSeatsByLeg((previous) => ({ ...previous, [slot.leg_id]: event.target.value }))} className="field-input w-16 text-center" />
                <button type="submit" className="btn-primary" disabled={Boolean(pending) || !Number.isInteger(seats) || seats < 1 || seats > remaining}>
                  {pending === `leg-${slot.leg_id}` ? 'Reserving…' : 'Reserve seats'}
                </button>
              </div>}
            </form>
          );
        })}
      </section>
      <section className="editorial-card space-y-3">
        <h3 className="font-bold">Trip reservations</h3>
        {!holds.length && <p className="text-sm text-black/60">This trip has no reservations yet.</p>}
        {holds.map((hold) => (
          <div key={hold.hold_id} className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline py-2 text-sm">
            <div><span className="font-semibold">{hold.poi_name}</span> · {hold.circuit} · {hold.seats} seats</div>
            <div className="flex items-center gap-3">
              <span className="text-xs font-semibold">{hold.state}</span>
              {hold.state === 'HELD' && <button type="button" onClick={() => release(hold.hold_id)} className="btn-secondary" disabled={Boolean(pending)}>Release</button>}
            </div>
          </div>
        ))}
      </section>
    </div>
  );
}
