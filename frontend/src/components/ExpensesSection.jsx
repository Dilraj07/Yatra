import React, { useEffect, useState } from 'react';
import { ArrowRight, CreditCard } from 'lucide-react';
import { apiRequest, settleSplitTransfer } from '../api/client';
import { openRazorpayCheckout } from '../api/payment';
import TripContextBar from './TripContextBar';
import { formatTripWindow } from '../utils/tripUtils';

export default function ExpensesSection({
  activeTripId,
  tripDetail,
  trips = [],
  groupedOverview = [],
  finances,
  onSelectTrip,
  onRefresh,
  notify,
}) {
  const [viewMode, setViewMode] = useState('active');
  const [description, setDescription] = useState('');
  const [amount, setAmount] = useState('');
  const [payerId, setPayerId] = useState('');

  useEffect(() => {
    setPayerId('');
  }, [activeTripId]);

  async function handleAdd(e) {
    e.preventDefault();
    const pid = Number(payerId || tripDetail?.members?.[0]?.user_id);
    if (!activeTripId || !pid) return;
    try {
      await apiRequest('/api/expenses', {
        method: 'POST',
        body: JSON.stringify({
          trip_id: activeTripId,
          payer_id: pid,
          description,
          amount: Number(amount),
          currency: 'INR',
          fx_to_inr: 1.0,
          rule: 'EQUAL',
        }),
      });
      setDescription('');
      notify('success', 'Balanced double-entry expense posted.');
      onRefresh(activeTripId);
    } catch (err) {
      notify('error', err.message, err.pgDetail);
    }
  }

  return (
    <div className="color-block bg-block-mint space-y-6">
      <div>
        <h2 className="display-lg">Expenses & Split</h2>
        <p className="text-xs text-ink/70 mt-1">Track group spending and settle what you owe.</p>
      </div>

      <TripContextBar
        tripDetail={tripDetail}
        tripsCount={trips.length}
        viewMode={viewMode}
        onViewModeChange={setViewMode}
      />

      {viewMode === 'grouped' ? (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {(groupedOverview.length > 0 ? groupedOverview : trips).map((g) => (
            <div key={g.trip_id} className="editorial-card space-y-2.5">
              <div className="flex items-start justify-between gap-2 pb-2 border-b border-hairline-soft">
                <div>
                  <span className="font-bold text-sm text-black block">{g.title}</span>
                  <span className="text-xs font-mono text-ink/55">{formatTripWindow(g.start_date, g.end_date)}</span>
                </div>
                <button
                  type="button"
                  onClick={() => {
                    onSelectTrip?.(Number(g.trip_id));
                    setViewMode('active');
                  }}
                  className="btn-secondary text-xs py-1 px-3 cursor-pointer"
                >
                  Open Ledger
                </button>
              </div>
              <div className="flex justify-between items-center text-sm font-mono">
                <span className="text-ink/70">{g.expense_count || 0} expenses logged</span>
                <span className="font-bold text-black">₹{Number(g.expense_total_inr || 0).toLocaleString()}</span>
              </div>
            </div>
          ))}
        </div>
      ) : (
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <div className="editorial-card lg:col-span-2 space-y-5">
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            {(finances?.balances || []).map((b) => (
              <div key={b.user_id} className="rounded-md bg-surface-soft p-3.5 border border-hairline-soft">
                <div className="text-sm font-medium">{b.full_name}</div>
                <div className="text-lg font-bold font-mono mt-0.5">
                  {Number(b.net_balance_inr) >= 0 ? '+' : ''}₹{Number(b.net_balance_inr).toLocaleString()}
                </div>
              </div>
            ))}
          </div>

          <div className="space-y-2 pt-3 border-t border-hairline-soft">
            <span className="caption-mono block">SETTLE UP</span>
            {(finances?.settlements || []).map((s, idx) => (
              <div key={idx} className="flex items-center justify-between rounded-md bg-surface-soft px-4 py-2.5 text-sm">
                <span className="flex items-center gap-2 font-medium">{s.from_name} <ArrowRight className="w-4 h-4" /> {s.to_name}</span>
                <div className="flex items-center gap-3">
                  <span className="font-mono font-bold">₹{Number(s.amount_inr).toLocaleString()}</span>
                  <button
                    onClick={() => {
                      openRazorpayCheckout({
                        amountInr: Number(s.amount_inr),
                        title: `Settle: ${s.from_name} to ${s.to_name}`,
                        description: 'Group expense settlement',
                        customerName: s.from_name,
                        tripId: activeTripId,
                        purpose: 'EXPENSE_SETTLEMENT',
                        payeeUserId: s.to_user_id,
                        executeBooking: false,
                        onSuccess: async (paymentDetails) => {
                          try {
                            if (!paymentDetails.verified_by_backend) {
                              await settleSplitTransfer(activeTripId, s, paymentDetails);
                            }
                            notify('success', `Settled ₹${Number(s.amount_inr).toLocaleString()} (${paymentDetails.payment_id}).`);
                          } catch (err) {
                            notify('error', err.message, err.pgDetail);
                          }
                          if (onRefresh) onRefresh(activeTripId);
                        },
                        onFailure: (err) => {
                          notify('error', `Payment declined: ${err.description || 'Failed'}`);
                        },
                      });
                    }}
                    className="bg-emerald-600 hover:bg-emerald-700 text-white font-medium text-xs py-1 px-2.5 rounded flex items-center gap-1 transition-all shadow-xs active:scale-95 cursor-pointer"
                  >
                    <CreditCard className="w-3.5 h-3.5" /> Settle
                  </button>
                </div>
              </div>
            ))}
          </div>
        </div>

        <div className="editorial-card space-y-3 h-fit">
          <span className="caption-mono">ADD EXPENSE</span>
          <form onSubmit={handleAdd} className="space-y-3">
            <input className="field-input" placeholder="Description" value={description} onChange={(e) => setDescription(e.target.value)} required />
            <input className="field-input" type="number" step="0.01" value={amount} onChange={(e) => setAmount(e.target.value)} required />
            <select className="field-input" value={payerId || tripDetail?.members?.[0]?.user_id || ''} onChange={(e) => setPayerId(e.target.value)}>
              {(tripDetail?.members || []).map((m) => <option key={m.user_id} value={m.user_id}>Paid by {m.full_name}</option>)}
            </select>
            <div className="text-[11px] text-black/50 bg-surface-soft p-2.5 rounded-md font-mono">
              Split equally among all trip members.
            </div>
            <button type="submit" className="btn-primary w-full">Add Expense</button>
          </form>
        </div>
      </div>
      )}
    </div>
  );
}
