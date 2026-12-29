import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { apiRequest } from '../api/client';
import { dayKey, fmtDay, fmtTime, inr, istDateTime } from '../utils/format';

/** The ticket desk: everything a site operator needs. Operators do not join trips. */
export default function SlotManager({ notify }) {
  const [slots, setSlots] = useState(null);
  const [pois, setPois] = useState([]);
  const [poiFilter, setPoiFilter] = useState('');
  const [busy, setBusy] = useState(false);
  const tomorrow = dayKey(new Date(Date.now() + 86400000));
  const [form, setForm] = useState({ poi_id: '', circuit: 'General entry', date: tomorrow, from: '09:00', to: '11:00', capacity: '', price: '' });
  const setField = (field) => (e) => setForm((f) => ({ ...f, [field]: e.target.value }));

  const load = useCallback(async () => {
    try {
      const [slotRows, poiRows] = await Promise.all([apiRequest('/api/inventory/slots'), apiRequest('/api/inventory/pois')]);
      setSlots(slotRows);
      setPois(poiRows.filter((p) => !['FLIGHT_API', 'HOTEL_API'].includes(p.supplier_kind)));
    } catch (err) {
      setSlots([]);
      notify('error', err.message, err.pgDetail);
    }
  }, [notify]);
  useEffect(() => { load(); }, [load]);

  const shown = useMemo(() => (slots || []).filter((s) => !poiFilter || s.poi_id === Number(poiFilter)), [slots, poiFilter]);

  async function handleAdd(e) {
    e.preventDefault();
    setBusy(true);
    try {
      await apiRequest('/api/inventory/slots', {
        method: 'POST',
        body: JSON.stringify({
          poi_id: Number(form.poi_id),
          circuit: form.circuit.trim(),
          window_start: istDateTime(`${form.date}T${form.from}`),
          window_end: istDateTime(`${form.date}T${form.to}`),
          capacity_total: Number(form.capacity),
          price_inr: Number(form.price),
        }),
      });
      notify('success', 'Entry slot added. Travellers can book it now.');
      setPoiFilter(form.poi_id);
      await load();
    } catch (err) {
      notify('error', err.message, err.pgDetail);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="color-block bg-block-coral space-y-6 mt-4">
      <div>
        <h1 className="display-lg">Ticket desk</h1>
        <p className="text-sm text-ink/70 mt-1">See how full each entry time is, and open new ones.</p>
      </div>
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <section className="editorial-card lg:col-span-2 space-y-3 min-w-0">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="font-bold">Upcoming entry slots</h2>
            <select aria-label="Show slots for" className="field-input w-auto py-1.5 text-sm" value={poiFilter} onChange={(e) => setPoiFilter(e.target.value)}>
              <option value="">All sites</option>
              {pois.map((p) => <option key={p.poi_id} value={p.poi_id}>{p.name}</option>)}
            </select>
          </div>
          <div className="overflow-x-auto max-h-[60vh]">
            <table className="w-full text-sm">
              <thead className="text-xs text-left text-ink/60 sticky top-0 bg-white">
                <tr><th className="py-2 pr-3 font-normal">Site</th><th className="py-2 pr-3 font-normal">When</th><th className="py-2 pr-3 font-normal">Price</th><th className="py-2 font-normal">Sold</th></tr>
              </thead>
              <tbody>
                {shown.map((s) => {
                  const taken = s.capacity_total ? s.seats_taken / s.capacity_total : 0;
                  return (
                    <tr key={s.slot_id} className="border-t border-hairline-soft align-top">
                      <td className="py-2 pr-3"><strong className="font-semibold">{s.poi_name}</strong><div className="text-xs text-ink/60">{s.circuit}</div></td>
                      <td className="py-2 pr-3 whitespace-nowrap">{fmtDay(s.window_start)}<div className="text-xs text-ink/60">{fmtTime(s.window_start)} – {fmtTime(s.window_end)}</div></td>
                      <td className="py-2 pr-3">{inr(s.price_inr)}</td>
                      <td className="py-2 min-w-[6rem]">
                        {s.seats_taken} of {s.capacity_total}
                        <div className="h-1.5 mt-1 rounded-full bg-surface-soft overflow-hidden"><div className={`h-full ${taken >= 0.9 ? 'bg-rose-500' : 'bg-emerald-600'}`} style={{ width: `${taken * 100}%` }} /></div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {slots === null && <p className="py-6 text-center text-sm text-ink/60">Loading slots…</p>}
            {slots && !shown.length && <p className="py-6 text-center text-sm text-ink/60">No upcoming slots here. Add one on the right.</p>}
          </div>
        </section>

        <form onSubmit={handleAdd} className="editorial-card h-fit">
          <h2 className="font-bold mb-3">Add an entry slot</h2>
          <fieldset disabled={busy} className="space-y-3 text-xs font-semibold">
            <label className="block">Site
              <select className="field-input mt-1" value={form.poi_id} onChange={setField('poi_id')} required>
                <option value="">Choose a site</option>
                {pois.map((p) => <option key={p.poi_id} value={p.poi_id}>{p.name}, {p.city}</option>)}
              </select>
            </label>
            <label className="block">Ticket type<input className="field-input mt-1" value={form.circuit} onChange={setField('circuit')} minLength={2} required /></label>
            <label className="block">Date<input type="date" min={dayKey()} className="field-input mt-1" value={form.date} onChange={setField('date')} required /></label>
            <div className="grid grid-cols-2 gap-2">
              <label>From<input type="time" className="field-input mt-1" value={form.from} onChange={setField('from')} required /></label>
              <label>To<input type="time" className="field-input mt-1" value={form.to} onChange={setField('to')} required /></label>
              <label>Seats<input type="number" min="1" placeholder="50" className="field-input mt-1" value={form.capacity} onChange={setField('capacity')} required /></label>
              <label>Price (₹)<input type="number" min="0" step="0.01" placeholder="250" className="field-input mt-1" value={form.price} onChange={setField('price')} required /></label>
            </div>
            <button type="submit" className="btn-primary w-full">Add slot</button>
          </fieldset>
        </form>
      </div>
    </div>
  );
}
