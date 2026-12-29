import React, { useState } from 'react';
import { CheckCircle2, CreditCard, RotateCcw, XCircle } from 'lucide-react';
import { apiRequest } from '../api/client';
import { openRazorpayCheckout } from '../api/payment';
import AllTrips from './AllTrips';
import ConfirmButton from './ConfirmButton';
import TripContextBar from './TripContextBar';
import { fmtWhen, inr, legLabel, statusLabel } from '../utils/format';

const PAY_STATUS_STYLES = {
  CAPTURED: 'bg-emerald-500/25 text-emerald-100 border-emerald-300/40',
  REFUNDED: 'bg-amber-500/25 text-amber-100 border-amber-300/40',
  FAILED: 'bg-rose-500/25 text-rose-100 border-rose-300/40',
};
const PURPOSES = { ITINERARY_BOOKING: 'Rest of the plan', PER_MEMBER_SHARE: 'Own share', EXPENSE_SETTLEMENT: 'Settling up' };
const STEPS = { HOLD_SLOT: 'Reserve entry tickets', BOOK_FLIGHT: 'Book flight', BOOK_HOTEL: 'Book stay', COLLECT_PAYMENT: 'Collect payment' };
const NEXT_STEP = {
  NONE: 'Make a plan first, under Itinerary.',
  DRAFT: 'This plan has not been voted on. Start the vote under Itinerary.',
  PROPOSED: 'The group is still voting. Payment opens once the plan is approved.',
};

export default function SagaSection({
  activeTripId, tripDetail = null, trips = [], groupedOverview = [], itineraries = [], sagas = [], paymentSummary = null, currentUser = null, onSelectTrip, onRefresh, notify,
}) {
  const [viewMode, setViewMode] = useState('active');
  const [failurePoint, setFailurePoint] = useState('PAYMENT');
  const [busy, setBusy] = useState(false);
  const summary = paymentSummary || {};
  const plan = itineraries.find((i) => i.itinerary_id === summary.itinerary_id);
  const status = summary.itinerary_status || 'NONE';
  const cancelled = tripDetail?.trip?.status === 'CANCELLED';
  const isOrganizer = tripDetail?.trip?.organizer_id === currentUser?.user_id;
  const people = summary.member_breakdown || [];
  const myDue = Number(people.find((m) => m.user_id === currentUser?.user_id)?.due_inr || 0);
  const remaining = Number(summary.outstanding_inr || 0);
  const payable = status === 'APPROVED' && remaining > 0 && !cancelled;
  const payments = summary.payments || [];

  function pay(purpose) {
    setBusy(true);
    openRazorpayCheckout({
      title: purpose === 'PER_MEMBER_SHARE' ? 'My share of the trip' : 'Rest of the trip',
      description: `Plan v${plan.version}`,
      customerName: currentUser?.full_name,
      customerEmail: currentUser?.email,
      tripId: activeTripId,
      itineraryId: plan.itinerary_id,
      purpose,
      onSuccess: ({ backend_result: result, amount_inr: amount }) => {
        setBusy(false);
        const saga = result?.saga;
        if (saga?.rolled_back) {
          const refunded = result.payment?.status === 'REFUNDED';
          notify('error', `The booking did not go through and was undone. ${refunded ? 'Your payment was refunded.' : 'The refund is not confirmed yet.'} ${saga.failure_reason || ''}`);
        } else if (saga?.saga?.state === 'CONFIRMED') {
          notify('success', `${inr(amount)} paid. The whole trip is booked.`);
        } else {
          notify('success', `${inr(amount)} paid.`);
        }
        onRefresh(activeTripId);
      },
      onFailure: (err) => {
        setBusy(false);
        notify('error', err.description, err.pgDetail);
        onRefresh(activeTripId);
      },
      onDismiss: () => setBusy(false),
    });
  }

  async function run(action) {
    setBusy(true);
    try {
      await action();
    } catch (err) {
      notify('error', err.message, err.pgDetail);
    } finally {
      setBusy(false);
      await onRefresh(activeTripId);
    }
  }

  const refund = (payment) =>
    run(async () => {
      await apiRequest(`/api/payments/${payment.payment_id}/refund`, { method: 'POST', body: JSON.stringify({ reason: 'Refund asked for in Bookings & Pay' }) });
      notify('success', status === 'CONFIRMED' && payment.purpose !== 'EXPENSE_SETTLEMENT' ? 'Booking cancelled and payments refunded.' : `${inr(payment.amount_inr)} refunded.`);
    });

  const rehearseFailure = () =>
    run(async () => {
      const res = await apiRequest('/api/saga/execute', { method: 'POST', body: JSON.stringify({ itinerary_id: plan.itinerary_id, simulate_failure_at: failurePoint }) });
      notify('success', `As expected, booking #${res.saga.saga_id} failed and every finished step was undone. See Booking attempts below.`);
    });

  return (
    <div className="color-block bg-block-navy text-white space-y-6">
      <div>
        <h2 className="display-lg text-white">Bookings &amp; Pay</h2>
        <p className="text-sm text-white/75 mt-1">Pay your share, or pay what is left for everyone. The trip is booked once it is fully paid. Flight and hotel bookings are simulated.</p>
      </div>

      <TripContextBar tripDetail={tripDetail} itineraries={itineraries} tripsCount={trips.length} viewMode={viewMode} onViewModeChange={setViewMode} dark />

      {viewMode === 'grouped' ? (
        <AllTrips dark groups={groupedOverview} activeTripId={activeTripId} onOpen={(id) => { onSelectTrip(id); setViewMode('active'); }}>
          {(g) => (
            <div className="text-xs space-y-1.5">
              <p><strong>{inr(g.total_captured_inr)}</strong> paid · {g.payments.length} {g.payments.length === 1 ? 'payment' : 'payments'} · {g.sagas.length} booking {g.sagas.length === 1 ? 'attempt' : 'attempts'}</p>
              {g.payments.slice(0, 5).map((p) => (
                <div key={p.payment_id} className="rounded-lg bg-white/10 px-3 py-2 flex justify-between gap-2">
                  <span>{p.payer_name} · {PURPOSES[p.purpose]} · {statusLabel(p.status)}</span>
                  <span>{inr(p.amount_inr)}</span>
                </div>
              ))}
            </div>
          )}
        </AllTrips>
      ) : (
        <>
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <section className="rounded-xl bg-white/10 border border-white/20 p-5 space-y-4">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <h3 className="font-bold">{plan ? `Plan v${plan.version} · ${statusLabel(status)}` : 'No plan yet'}</h3>
                <span className="text-2xl font-bold">{inr(summary.itinerary_total_inr)}</span>
              </div>
              <div>
                <div className="flex justify-between text-sm">
                  <span>{inr(summary.paid_towards_plan_inr)} paid</span>
                  <span className="text-white/75">{inr(remaining)} left</span>
                </div>
                <div className="h-2 mt-1.5 rounded-full bg-white/15 overflow-hidden" aria-hidden="true">
                  <div className="h-full bg-emerald-400" style={{ width: `${summary.itinerary_total_inr ? Math.min(100, (summary.paid_towards_plan_inr / summary.itinerary_total_inr) * 100) : 0}%` }} />
                </div>
              </div>
              {payable && (
                <div className="flex flex-wrap gap-2">
                  {myDue > 0 && people.length > 1 && (
                    <button type="button" disabled={busy} onClick={() => pay('PER_MEMBER_SHARE')} className="btn-secondary text-sm py-2">
                      <CreditCard className="w-4 h-4" /> Pay my share ({inr(myDue)})
                    </button>
                  )}
                  <button type="button" disabled={busy} onClick={() => pay('ITINERARY_BOOKING')} className="btn-success text-sm py-2">
                    <CreditCard className="w-4 h-4" /> Pay {Number(summary.paid_towards_plan_inr) > 0 ? 'the rest' : 'for everyone'} and book ({inr(remaining)})
                  </button>
                </div>
              )}
              {status === 'CONFIRMED' && <p className="text-sm text-emerald-200 flex items-center gap-1.5"><CheckCircle2 className="w-4 h-4" /> Paid and booked.</p>}
              {cancelled ? <p className="text-sm text-white/80">This trip was cancelled.</p> : NEXT_STEP[status] && <p className="text-sm text-white/80">{NEXT_STEP[status]}</p>}
            </section>

            <section className="rounded-xl bg-white/10 border border-white/20 p-5 space-y-2">
              <h3 className="font-bold">Who has paid</h3>
              <ul className="text-sm">
                {people.map((m) => (
                  <li key={m.user_id} className="flex justify-between gap-3 py-1.5 border-b border-white/10 last:border-b-0">
                    <span>{m.full_name}</span>
                    <span className="text-white/80">{inr(m.paid_inr)} paid, share {inr(m.share_inr)}</span>
                  </li>
                ))}
              </ul>
              <p className="text-xs text-white/65">If one person pays for everyone, the others owe them in Expenses.</p>
            </section>
          </div>

          {plan?.legs?.length > 0 && (
            <section className="rounded-xl bg-white/10 border border-white/20 p-5 overflow-x-auto">
              <h3 className="font-bold">What it covers</h3>
              <table className="w-full mt-2 text-sm">
                <thead>
                  <tr className="text-xs text-white/70 border-b border-white/20">
                    <th className="text-left font-normal py-2">Item</th>
                    <th className="text-right font-normal py-2 pl-4 whitespace-nowrap">Per person</th>
                    <th className="text-right font-normal py-2 pl-4">Group</th>
                  </tr>
                </thead>
                <tbody>
                  {plan.legs.map((leg) => (
                    <tr key={leg.leg_id} className="border-b border-white/10">
                      <td className="py-2"><span className="text-white/60 mr-1.5">{legLabel(leg)}</span>{leg.title}</td>
                      <td className="py-2 pl-4 text-right">{inr(Number(leg.est_cost_inr) / Math.max(1, leg.participants?.length || people.length))}</td>
                      <td className="py-2 pl-4 text-right">{inr(leg.est_cost_inr)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>
          )}

          <section className="rounded-xl bg-white/10 border border-white/20 p-5 space-y-3">
            <h3 className="font-bold">Payments</h3>
            {payments.length === 0 && <p className="text-sm text-white/70">No payments yet.</p>}
            {payments.map((p) => {
              const cancelsBooking = status === 'CONFIRMED' && p.purpose !== 'EXPENSE_SETTLEMENT';
              return (
                <div key={p.payment_id} className="rounded-lg bg-white/10 px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-sm">
                  <div className="min-w-0">
                    <div className="font-semibold">{p.payer_name} · {PURPOSES[p.purpose] || p.purpose}</div>
                    <div className="text-xs text-white/65 break-all">{p.payment_method === 'RAZORPAY' ? '' : `${p.payment_method} · `}{p.razorpay_payment_id || p.razorpay_order_id}</div>
                  </div>
                  <div className="flex flex-wrap items-center gap-2.5">
                    <strong>{inr(p.amount_inr)}</strong>
                    <span className={`px-2.5 py-0.5 rounded-pill border text-xs ${PAY_STATUS_STYLES[p.status] || 'bg-white/15 border-white/25'}`}>{statusLabel(p.status)}</span>
                    {p.status === 'CAPTURED' && (isOrganizer || p.user_id === currentUser?.user_id) && (
                      <ConfirmButton
                        disabled={busy}
                        question={cancelsBooking ? 'This cancels the booking and refunds everyone. Continue?' : `Refund ${inr(p.amount_inr)}?`}
                        confirmLabel="Refund"
                        onConfirm={() => refund(p)}
                        className="px-3 py-1 rounded-pill bg-white text-black text-xs font-semibold disabled:opacity-50"
                      >
                        Refund
                      </ConfirmButton>
                    )}
                  </div>
                </div>
              );
            })}
          </section>

          {status === 'APPROVED' && !cancelled && (
            <section className="rounded-xl border border-dashed border-white/35 p-5 flex flex-wrap items-end gap-3 text-sm">
              <div className="flex-1 min-w-[240px]">
                <h3 className="font-bold">Rehearse a failed booking</h3>
                <p className="text-white/75 mt-1">Shows how finished steps are undone when a later one fails. No money is involved.</p>
              </div>
              <label className="text-xs">Fail at
                <select className="field-input mt-1 py-2" value={failurePoint} onChange={(e) => setFailurePoint(e.target.value)}>
                  <option value="PAYMENT">Payment</option>
                  {plan?.legs.some((l) => l.kind === 'HOTEL') && <option value="HOTEL">Stay sold out</option>}
                  {plan?.legs.some((l) => l.kind === 'FLIGHT') && <option value="FLIGHT">Flight sold out</option>}
                </select>
              </label>
              <button type="button" disabled={busy} onClick={rehearseFailure} className="btn-secondary text-sm"><RotateCcw className="w-4 h-4" /> Run it</button>
            </section>
          )}

          {sagas.length > 0 && (
            <section className="space-y-3">
              <h3 className="font-bold">Booking attempts</h3>
              {sagas.map((s) => (
                <div key={s.saga_id} className="rounded-lg bg-white/10 border border-white/20 p-4 space-y-3">
                  <div className="flex flex-wrap justify-between gap-2 text-sm">
                    <span><strong>Booking #{s.saga_id}</strong> · Plan v{s.itinerary_version} · {fmtWhen(s.created_at || s.started_at)}</span>
                    <span className="px-2.5 py-0.5 rounded-pill bg-white text-black text-xs font-semibold">{s.state === 'ROLLED_BACK' ? 'Undone' : statusLabel(s.state)}</span>
                  </div>
                  <ol className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2">
                    {(s.steps || []).map((st) => (
                      <li key={st.step_id} className="rounded-md bg-white text-black p-3 text-xs space-y-1">
                        <div className="flex justify-between items-center gap-2">
                          <strong>{STEPS[st.step_type] || statusLabel(st.step_type)}</strong>
                          {st.state === 'COMPLETED' ? <CheckCircle2 className="w-4 h-4 text-emerald-700 shrink-0" /> : st.state === 'COMPENSATED' ? <RotateCcw className="w-4 h-4 text-amber-700 shrink-0" /> : <XCircle className="w-4 h-4 text-rose-700 shrink-0" />}
                        </div>
                        {st.leg_title && <div>{st.leg_title}</div>}
                        <div className="font-semibold">{statusLabel(st.state)}</div>
                        {(st.error_message || st.supplier_ref) && <div className="text-black/60 break-all">{st.error_message || st.supplier_ref}</div>}
                      </li>
                    ))}
                  </ol>
                </div>
              ))}
            </section>
          )}
        </>
      )}
    </div>
  );
}
