import React, { useEffect, useMemo, useState } from 'react';
import {
  Play,
  RotateCcw,
  CheckCircle2,
  XCircle,
  CreditCard,
  RefreshCw,
} from 'lucide-react';
import { apiRequest } from '../api/client';
import { openRazorpayCheckout } from '../api/payment';
import TripContextBar from './TripContextBar';
import { formatTripWindow } from '../utils/tripUtils';

const PAY_STATUS_STYLES = {
  CAPTURED: 'bg-emerald-500/20 text-emerald-200 border-emerald-400/30',
  REFUNDED: 'bg-amber-500/20 text-amber-200 border-amber-400/30',
  FAILED: 'bg-rose-500/20 text-rose-200 border-rose-400/30',
  CREATED: 'bg-white/15 text-white/80 border-white/25',
};

export default function SagaSection({
  activeTripId,
  tripDetail = null,
  trips = [],
  groupedOverview = [],
  itineraries = [],
  sagas = [],
  paymentSummary = null,
  currentUser = null,
  onSelectTrip,
  onRefresh,
  notify,
}) {
  const [viewMode, setViewMode] = useState('active');
  const [selectedItinId, setSelectedItinId] = useState('');
  const [failurePoint, setFailurePoint] = useState('');
  const [running, setRunning] = useState(false);
  const [refundingId, setRefundingId] = useState(null);

  useEffect(() => {
    setSelectedItinId('');
  }, [activeTripId]);

  const selectedItin = useMemo(() => {
    const idNum = Number(selectedItinId || itineraries[0]?.itinerary_id || 0);
    return itineraries.find((i) => Number(i.itinerary_id) === idNum) || itineraries[0] || null;
  }, [selectedItinId, itineraries]);

  const dynamicTotalInr = useMemo(() => {
    if (selectedItin?.legs?.length) {
      return Math.round(selectedItin.legs.reduce((acc, l) => acc + Number(l.est_cost_inr || 0), 0));
    }
    return Number(paymentSummary?.itinerary_total_inr || 0);
  }, [selectedItin, paymentSummary]);

  const memberCount = Math.max(1, Number(paymentSummary?.member_breakdown?.length || 1));
  const shareInr = dynamicTotalInr > 0 ? Math.round(dynamicTotalInr / memberCount) : 0;
  const payments = paymentSummary?.payments || [];
  const breakdown = paymentSummary?.member_breakdown || [];

  async function runSagaWithBackend(itinId, failPoint, paymentDetails = null) {
    setRunning(true);
    try {
      const res = await apiRequest('/api/saga/execute', {
        method: 'POST',
        body: JSON.stringify({ itinerary_id: itinId, simulate_failure_at: failPoint || null }),
      });
      if (res.rolled_back) {
        notify('error', `Booking #${res.saga.saga_id} rolled back cleanly (${res.failure_reason}).`);
      } else {
        const payMsg = paymentDetails ? ` (Payment: ${paymentDetails.payment_id})` : '';
        notify('success', `Booking #${res.saga.saga_id} CONFIRMED across slots, suppliers, and payment${payMsg}.`);
      }
      if (onRefresh) onRefresh(activeTripId);
    } catch (err) {
      notify('error', err.message, err.pgDetail);
    } finally {
      setRunning(false);
    }
  }

  function handleOpenPayment(purpose = 'ITINERARY_BOOKING') {
    if (!selectedItin) {
      notify('error', 'No itinerary found to pay for.');
      return;
    }
    const itinId = Number(selectedItin.itinerary_id);
    const amountInr = purpose === 'PER_MEMBER_SHARE' ? shareInr : dynamicTotalInr;
    if (!amountInr || amountInr <= 0) {
      notify('error', 'Itinerary total must be greater than ₹0.');
      return;
    }

    openRazorpayCheckout({
      amountInr,
      title: `Yatra Plan #${itinId} (${purpose === 'PER_MEMBER_SHARE' ? 'My Share' : 'Full Group'})`,
      description: selectedItin.summary || 'Approved trip itinerary booking',
      customerName: currentUser?.full_name || 'Traveler',
      customerEmail: currentUser?.email || 'traveler@yatra.local',
      tripId: activeTripId,
      itineraryId: itinId,
      purpose,
      executeBooking: purpose === 'ITINERARY_BOOKING',
      onSuccess: (paymentDetails) => {
        if (paymentDetails.verified_by_backend) {
          const sagaInfo = paymentDetails.backend_result?.saga;
          if (sagaInfo?.rolled_back) {
            const outcome = paymentDetails.backend_result?.payment?.status === 'REFUNDED' ? 'Payment refunded.' : 'Refund not confirmed.';
            notify('error', `Booking rolled back. ${outcome} ${sagaInfo.failure_reason || ''}`);
          } else {
            notify('success', `Payment captured (${paymentDetails.payment_id}) & booking synced.`);
          }
          if (onRefresh) onRefresh(activeTripId);
        } else {
          runSagaWithBackend(itinId, null, paymentDetails);
        }
      },
      onFailure: (err) => {
        notify('error', err.description || 'Payment failed or blocked.');
        if (onRefresh) onRefresh(activeTripId);
      },
    });
  }

  async function handleRefund(paymentId) {
    setRefundingId(paymentId);
    try {
      await apiRequest(`/api/payments/${paymentId}/refund`, {
        method: 'POST',
        body: JSON.stringify({ reason: 'Refund requested from Bookings & Pay' }),
      });
      notify('success', `Payment #${paymentId} refunded.`);
      if (onRefresh) onRefresh(activeTripId);
    } catch (err) {
      notify('error', err.message, err.pgDetail);
    } finally {
      setRefundingId(null);
    }
  }

  async function handleRun(e) {
    e.preventDefault();
    const itinId = Number(selectedItin?.itinerary_id || 0);
    if (!itinId) return;

    if (failurePoint === 'PAYMENT') {
      handleOpenPayment('ITINERARY_BOOKING');
      return;
    }
    await runSagaWithBackend(itinId, failurePoint);
  }

  return (
    <div className="color-block bg-block-navy text-white space-y-6">
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <span className="eyebrow-mono text-white/80">PAYMENTS &amp; BOOKING ENGINE</span>
          <h2 className="display-lg text-white mt-1">Checkout, payment ledger &amp; multi-supplier booking.</h2>
        </div>
        <div className="flex flex-wrap items-center gap-2 shrink-0">
          {shareInr > 0 && memberCount > 1 && (
            <button
              type="button"
              onClick={() => handleOpenPayment('PER_MEMBER_SHARE')}
              className="px-4 py-2.5 rounded-pill bg-white/15 hover:bg-white/25 border border-white/25 text-white text-xs font-semibold flex items-center gap-1.5 cursor-pointer"
            >
              <CreditCard className="w-3.5 h-3.5" />
              <span>Pay My Share (₹{shareInr.toLocaleString()})</span>
            </button>
          )}
          <button
            type="button"
            onClick={() => handleOpenPayment('ITINERARY_BOOKING')}
            className="btn-success text-xs py-2.5 px-4 flex items-center gap-1.5 cursor-pointer shadow-sm"
          >
            <CreditCard className="w-4 h-4" />
            <span>Pay &amp; Book (₹{dynamicTotalInr.toLocaleString()})</span>
          </button>
        </div>
      </div>

      <TripContextBar
        tripDetail={tripDetail}
        itineraries={itineraries}
        tripsCount={trips.length}
        viewMode={viewMode}
        onViewModeChange={setViewMode}
        dark
      />

      {viewMode === 'grouped' ? (
        <div className="space-y-4">
          {(groupedOverview.length > 0 ? groupedOverview : trips).map((g) => {
            const gPayments = g.payments || [];
            const gSagas = g.sagas || [];
            const isCurrent = Number(g.trip_id) === Number(activeTripId);
            return (
              <div key={g.trip_id} className="rounded-xl bg-white/10 border border-white/20 p-5 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-white/15">
                  <div>
                    <h3 className="font-bold text-base text-white">{g.title}</h3>
                    <div className="text-xs font-mono text-white/70">
                      {formatTripWindow(g.start_date, g.end_date)} · Captured: ₹{Number(g.total_captured_inr || 0).toLocaleString()} · Bookings: {gSagas.length}
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => {
                      onSelectTrip?.(Number(g.trip_id));
                      setViewMode('active');
                    }}
                    className={`text-xs py-1.5 px-3 rounded-pill font-semibold cursor-pointer ${
                      isCurrent ? 'bg-white text-black' : 'bg-white/15 hover:bg-white/25 text-white border border-white/25'
                    }`}
                  >
                    {isCurrent ? 'Active Trip' : 'Switch & Pay'}
                  </button>
                </div>

                {!g.can_view_payments ? (
                  <p className="text-xs text-white/65">Sign in as a trip member to inspect payment records for this trip.</p>
                ) : gPayments.length === 0 && gSagas.length === 0 ? (
                  <p className="text-xs text-white/65">No payments or bookings recorded for this trip yet.</p>
                ) : (
                  <div className="space-y-2">
                    {gPayments.map((p) => (
                      <div key={p.payment_id} className="rounded-lg bg-white/10 px-3.5 py-2 flex justify-between items-center text-xs">
                        <span>{p.payer_name || `Member #${p.user_id}`} · {p.purpose} · {p.status}</span>
                        <span className="font-mono font-bold">₹{Number(p.amount_inr).toLocaleString()}</span>
                      </div>
                    ))}
                    {gSagas.map((s) => (
                      <div key={s.saga_id} className="rounded-lg bg-white/5 px-3.5 py-2 flex justify-between items-center text-xs font-mono text-white/80">
                        <span>Booking #{s.saga_id} · Itinerary v{s.itinerary_version}</span>
                        <span>{s.state}</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      ) : (
        <>

      {/* Payment Summary & Per-Member Shares */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div className="rounded-xl bg-white/10 border border-white/15 p-4">
          <span className="caption-mono text-white/70">PLAN TOTAL</span>
          <div className="text-2xl font-bold font-mono mt-1">₹{dynamicTotalInr.toLocaleString()}</div>
          <p className="text-xs text-white/70 mt-0.5">
            {selectedItin ? `Plan v${selectedItin.version} · ${selectedItin.status}` : 'No plan selected'}
          </p>
        </div>
        <div className="rounded-xl bg-white/10 border border-white/15 p-4">
          <span className="caption-mono text-white/70">CAPTURED PAYMENTS</span>
          <div className="text-2xl font-bold font-mono mt-1 text-emerald-300">
            ₹{Number(paymentSummary?.total_captured_inr || 0).toLocaleString()}
          </div>
          <p className="text-xs text-white/70 mt-0.5">
            Outstanding: ₹{Number(paymentSummary?.outstanding_inr || 0).toLocaleString()}
          </p>
        </div>
        <div className="rounded-xl bg-white/10 border border-white/15 p-4">
          <span className="caption-mono text-white/70">PER-MEMBER SHARE ({memberCount})</span>
          <div className="text-2xl font-bold font-mono mt-1">₹{shareInr.toLocaleString()}</div>
          <div className="flex flex-wrap gap-1.5 mt-2">
            {breakdown.map((mb) => (
              <span
                key={mb.user_id}
                className="px-2 py-0.5 rounded-pill bg-white/15 text-[10px] font-medium"
              >
                {mb.full_name?.split(' ')[0]}: ₹{Number(mb.paid_inr || 0).toLocaleString()}
              </span>
            ))}
          </div>
        </div>
      </div>

      {/* Saga Booking Runner */}
      <form onSubmit={handleRun} className="rounded-lg bg-white text-ink p-5 grid grid-cols-1 md:grid-cols-3 gap-4 items-end">
        <div>
          <label className="caption-mono block mb-1">ITINERARY</label>
          <select
            className="field-input"
            value={selectedItinId || itineraries[0]?.itinerary_id || ''}
            onChange={(e) => setSelectedItinId(e.target.value)}
          >
            {itineraries.map((it) => (
              <option key={it.itinerary_id} value={it.itinerary_id}>
                Itinerary #{it.itinerary_id} (v{it.version} · {it.status})
              </option>
            ))}
          </select>
        </div>
        <div>
          <label className="caption-mono block mb-1">EXECUTION MODE</label>
          <select className="field-input" value={failurePoint} onChange={(e) => setFailurePoint(e.target.value)}>
            <option value="">Normal (Confirm All)</option>
            <option value="FLIGHT">Simulate Flight Booking Issue (Test Rollback)</option>
            <option value="HOTEL">Simulate Hotel Sold-out (Test Rollback)</option>
            <option value="PAYMENT">Simulate Payment Failure (Full Refund Rollback)</option>
          </select>
        </div>
        <button type="submit" disabled={running} className="btn-primary w-full">
          {failurePoint ? <RotateCcw className="w-4 h-4" /> : <Play className="w-4 h-4" />}
          {running ? 'Processing...' : 'Confirm Group Booking'}
        </button>
      </form>

      {/* Payment Ledger & Receipts */}
      <div className="rounded-xl bg-white/10 border border-white/20 p-5 space-y-3">
        <div className="flex items-center justify-between">
          <span className="caption-mono text-white">PAYMENT TRANSACTIONS ({payments.length})</span>
          <button
            type="button"
            onClick={() => onRefresh?.(activeTripId)}
            className="text-xs text-white/80 hover:text-white flex items-center gap-1"
          >
            <RefreshCw className="w-3.5 h-3.5" /> Refresh
          </button>
        </div>
        {payments.length === 0 ? (
          <p className="text-xs text-white/65 py-2">No payments recorded for this trip yet.</p>
        ) : (
          <div className="space-y-2">
            {payments.map((p) => (
              <div
                key={p.payment_id}
                className="rounded-lg bg-white/10 border border-white/15 px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs"
              >
                <div className="space-y-0.5">
                  <div className="font-semibold text-white">
                    {p.payer_name || `Member #${p.user_id}`} · {p.payment_method || 'RAZORPAY'} ({p.purpose || 'BOOKING'})
                  </div>
                  <div className="font-mono text-[11px] text-white/65">
                    Order: {p.razorpay_order_id} {p.razorpay_payment_id ? `| Ref: ${p.razorpay_payment_id}` : ''}
                  </div>
                </div>
                <div className="flex items-center gap-2.5">
                  <span className="font-mono font-bold text-sm text-white">
                    ₹{Number(p.amount_inr).toLocaleString()}
                  </span>
                  <span
                    className={`px-2.5 py-0.5 rounded-pill border text-[10px] font-bold ${
                      PAY_STATUS_STYLES[p.status] || PAY_STATUS_STYLES.CREATED
                    }`}
                  >
                    {p.status}
                  </span>
                  {p.status === 'CAPTURED' && (
                    <button
                      type="button"
                      disabled={refundingId === p.payment_id}
                      onClick={() => handleRefund(p.payment_id)}
                      className="px-2.5 py-1 rounded-pill bg-white text-black text-[10px] font-bold hover:bg-white/90 disabled:opacity-50"
                    >
                      {refundingId === p.payment_id ? 'Refunding...' : 'Refund'}
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Booking Sagas */}
      <div className="space-y-4">
        {sagas.map((s) => (
          <div key={s.saga_id} className="rounded-lg bg-white/10 border border-white/20 p-5 space-y-3">
            <div className="flex justify-between items-center">
              <span className="caption-mono text-white">BOOKING #{s.saga_id} · ITINERARY v{s.itinerary_version}</span>
              <span className="caption-mono px-3 py-1 rounded-pill bg-white text-ink">{s.state}</span>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
              {(s.steps || []).map((st) => (
                <div key={st.step_id} className="rounded-md bg-white text-ink p-3.5 space-y-1">
                  <div className="flex justify-between items-center">
                    <span className="caption-mono">STEP {st.seq}</span>
                    {st.state === 'COMPLETED' ? (
                      <CheckCircle2 className="w-4 h-4 text-semantic-success" />
                    ) : (
                      <XCircle className="w-4 h-4" />
                    )}
                  </div>
                  <div className="font-bold text-sm">{st.step_type}</div>
                  <div className="caption-mono">{st.state}</div>
                  {st.supplier_ref && <div className="font-mono text-[11px] truncate">{st.supplier_ref}</div>}
                </div>
              ))}
            </div>
          </div>
        ))}
      </div>
        </>
      )}
    </div>
  );
}
