import React, { useState } from 'react';
import { ArrowRight, CreditCard, Pencil, Trash2 } from 'lucide-react';
import { apiRequest } from '../api/client';
import { openRazorpayCheckout } from '../api/payment';
import AllTrips from './AllTrips';
import ConfirmButton from './ConfirmButton';
import TripContextBar from './TripContextBar';
import { groupBudget } from '../utils/tripUtils';
import { fmtDay, inr, signedInr } from '../utils/format';

const RULES = {
  EQUAL: { label: 'Equally', hint: 'Everyone pays the same.' },
  EXACT: { label: 'By amount', hint: 'Enter what each person owes, in rupees.', unit: '₹' },
  PERCENTAGE: { label: 'By percentage', hint: 'Enter each share. They must add up to 100.', unit: '%' },
  SHARES: { label: 'By shares', hint: 'For example 2 for a couple and 1 for a single traveller.', unit: 'shares' },
};
const CURRENCIES = ['INR', 'USD', 'EUR', 'GBP', 'AED', 'SGD', 'THB', 'JPY'];
const BLANK = { expenseId: null, description: '', amount: '', currency: 'INR', rate: '1', payerId: '', rule: 'EQUAL', shares: {} };

// Ledger entries written by payments are undone with a refund, not edited by hand.
const isPaymentEntry = (e) => /^(Group booking|Own share|Settlement) payment \(/.test(e.description);

// Money passed between members to settle up is not trip spending.
const isSettling = (e) => /^(Settlement payment \(|Paid back )/.test(e.description);

export default function ExpensesSection({ activeTripId, tripDetail, trips = [], groupedOverview = [], finances, holds = [], currentUser, onSelectTrip, onRefresh, notify, itineraries = [] }) {
  const members = tripDetail?.members || [];
  const cancelled = tripDetail?.trip?.status === 'CANCELLED';
  const [viewMode, setViewMode] = useState('active');
  const [form, setForm] = useState(BLANK);
  const [busy, setBusy] = useState(false);
  const isOrganizer = tripDetail?.trip?.organizer_id === currentUser?.user_id;
  const canEdit = (e) => !cancelled && !isPaymentEntry(e) && (isOrganizer || e.payer_id === currentUser?.user_id);
  const expenses = finances?.expenses || [];
  const settlements = finances?.settlements || [];

  // Reserved but unpaid: shown here, kept out of the ledger until money moves.
  const pendingHolds = holds.filter((h) => h.state === 'HELD');
  const pendingTotal = pendingHolds.reduce((sum, h) => sum + Number(h.price_inr || 0) * h.seats, 0);

  const payerId = Number(form.payerId || currentUser?.user_id);
  const amount = Number(form.amount || 0);
  const entered = members.reduce((sum, m) => sum + Number(form.shares[m.user_id] || 0), 0);
  const foreign = form.currency !== 'INR';
  const totalInr = Math.round(amount * Number(foreign ? form.rate || 0 : 1) * 100) / 100;
  const target = form.rule === 'EXACT' ? totalInr : 100;
  const splitOk = form.rule === 'EQUAL' || (form.rule === 'SHARES' ? entered > 0 : Math.abs(entered - target) < 0.005);

  async function chooseCurrency(currency) {
    setForm((f) => ({ ...f, currency, rate: currency === 'INR' ? '1' : '' }));
    if (currency === 'INR') return;
    const res = await apiRequest(`/api/radar/fx?currency=${currency}`).catch(() => null);
    if (!res?.available) {
      notify('error', `Today's ${currency} rate isn't available. Type the rate yourself.`);
      return;
    }
    // Ignore a late answer if another currency was picked or a rate was typed meanwhile.
    setForm((f) => (f.currency === currency && !f.rate ? { ...f, rate: String(res.fx_to_inr) } : f));
  }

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

  async function handleSave(e) {
    e.preventDefault();
    const body = {
      trip_id: activeTripId,
      payer_id: payerId,
      description: form.description.trim(),
      amount,
      currency: form.currency,
      fx_to_inr: foreign ? Number(form.rate) : 1,
      rule: form.rule,
      ...(form.rule === 'EQUAL' ? {} : { exact_shares: Object.fromEntries(members.map((m) => [m.user_id, Number(form.shares[m.user_id] || 0)])) }),
    };
    const ok = await run(
      () => apiRequest(form.expenseId ? `/api/expenses/${form.expenseId}` : '/api/expenses', { method: form.expenseId ? 'PUT' : 'POST', body: JSON.stringify(body) }),
      form.expenseId ? 'Expense updated.' : 'Expense added and split.'
    );
    if (ok) setForm(BLANK);
  }

  /** What each person owes for one expense, read back from the ledger. */
  const sharesOf = (exp) =>
    Object.fromEntries(exp.ledger_entries.map((le) => [le.user_id, Number(((le.user_id === exp.payer_id ? Number(exp.amount) * Number(exp.fx_to_inr) : 0) - Number(le.amount_inr)).toFixed(2))]));

  function editExpense(exp) {
    // Uneven splits come back as amounts, which is what the ledger stores.
    const rule = exp.rule === 'EQUAL' ? 'EQUAL' : 'EXACT';
    setForm({ expenseId: exp.expense_id, description: exp.description, amount: String(Number(exp.amount)), currency: exp.currency, rate: String(Number(exp.fx_to_inr)), payerId: String(exp.payer_id), rule, shares: rule === 'EXACT' ? sharesOf(exp) : {} });
  }

  const spending = expenses.filter((e) => !isSettling(e));
  const spent = spending.reduce((sum, e) => sum + Number(e.amount) * Number(e.fx_to_inr), 0);
  const myShare = spending.reduce((sum, e) => sum + (sharesOf(e)[currentUser?.user_id] || 0), 0);
  const budget = groupBudget(tripDetail);

  /** Settled in cash or by UPI, outside the app. */
  function markPaid(s) {
    return run(
      () => apiRequest('/api/expenses', {
        method: 'POST',
        body: JSON.stringify({ trip_id: activeTripId, payer_id: s.from_user_id, description: `Paid back ${s.to_name}`, amount: Number(s.amount_inr), rule: 'EXACT', exact_shares: { [s.to_user_id]: Number(s.amount_inr) } }),
      }),
      `Recorded: ${s.from_name.split(' ')[0]} paid ${s.to_name.split(' ')[0]} ${inr(s.amount_inr)}.`
    );
  }

  function settle(s) {
    openRazorpayCheckout({
      amountInr: Number(s.amount_inr),
      title: `Pay ${s.to_name}`,
      description: `Settling up with ${s.to_name}`,
      customerName: currentUser?.full_name,
      customerEmail: currentUser?.email,
      tripId: activeTripId,
      purpose: 'EXPENSE_SETTLEMENT',
      payeeUserId: s.to_user_id,
      onSuccess: () => {
        notify('success', `You settled ${inr(s.amount_inr)} with ${s.to_name}.`);
        onRefresh(activeTripId);
      },
      onFailure: (err) => notify('error', err.description, err.pgDetail),
    });
  }

  return (
    <div className="color-block bg-block-mint space-y-6">
      <div>
        <h2 className="display-lg">Expenses</h2>
        <p className="text-sm text-ink/70 mt-1">Record what people paid, see who owes whom, and settle up.</p>
      </div>

      <TripContextBar tripDetail={tripDetail} itineraries={itineraries} tripsCount={trips.length} viewMode={viewMode} onViewModeChange={setViewMode} />

      {viewMode === 'grouped' ? (
        <AllTrips groups={groupedOverview} activeTripId={activeTripId} onOpen={(id) => { onSelectTrip(id); setViewMode('active'); }}>
          {(g) => (
            <p className="flex justify-between text-sm">
              <span className="text-ink/70">{g.expense_count} {g.expense_count === 1 ? 'expense' : 'expenses'}</span>
              <strong>{inr(g.expense_total_inr)}</strong>
            </p>
          )}
        </AllTrips>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
          <div className="lg:col-span-2 space-y-6 min-w-0">
            <section className="editorial-card space-y-3">
              <h3 className="font-bold">Spending</h3>
              <dl className="grid grid-cols-1 sm:grid-cols-3 gap-3 text-sm">
                {[
                  ['Group total', inr(spent)],
                  ['Your share', inr(myShare)],
                  budget > 0 && [spent > budget ? 'Over budget by' : 'Budget left', inr(Math.abs(budget - spent)), `of ${inr(budget)}`],
                ].filter(Boolean).map(([label, value, note]) => (
                  <div key={label}>
                    <dt className="text-xs text-ink/65">{label}</dt>
                    <dd className={`text-lg font-bold ${label === 'Over budget by' ? 'text-rose-700' : ''}`}>{value} {note && <span className="text-xs font-normal text-ink/65">{note}</span>}</dd>
                  </div>
                ))}
              </dl>
              {budget > 0 && (
                <div role="progressbar" aria-label="Budget used" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.min(100, Math.round((spent / budget) * 100))} className="h-2 rounded-full bg-surface-soft overflow-hidden">
                  <div className={`h-full ${spent > budget ? 'bg-rose-600' : 'bg-emerald-600'}`} style={{ width: `${Math.min(100, (spent / budget) * 100)}%` }} />
                </div>
              )}
            </section>

            <section className="editorial-card space-y-4">
              <h3 className="font-bold">Balances</h3>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                {(finances?.balances || []).map((b) => {
                  const net = Number(b.net_balance_inr);
                  return (
                    <div key={b.user_id} className="rounded-md bg-surface-soft p-3.5">
                      <div className="text-sm">{b.full_name}</div>
                      <div className={`text-lg font-bold mt-0.5 ${net > 0.004 ? 'text-emerald-700' : net < -0.004 ? 'text-rose-700' : ''}`}>{signedInr(net)}</div>
                      <div className="text-xs text-ink/60">{net > 0.004 ? 'gets back' : net < -0.004 ? 'owes' : 'settled'}</div>
                    </div>
                  );
                })}
              </div>
              {settlements.length === 0 ? (
                <p className="text-sm text-ink/65">Everyone is settled up.</p>
              ) : (
                <ul className="space-y-2">
                  {settlements.map((s) => (
                    <li key={`${s.from_user_id}-${s.to_user_id}`} className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-hairline px-4 py-2.5 text-sm">
                      <span className="flex items-center gap-2">{s.from_name} <ArrowRight className="w-4 h-4" aria-label="pays" /> {s.to_name}</span>
                      <span className="flex items-center gap-3">
                        <strong>{inr(s.amount_inr)}</strong>
                        {!cancelled && [s.from_user_id, s.to_user_id].includes(currentUser?.user_id) && (
                          <ConfirmButton
                            question={`Record ${inr(s.amount_inr)} as paid in cash or UPI?`}
                            confirmLabel="Yes, paid"
                            onConfirm={() => markPaid(s)}
                            className="btn-secondary text-xs py-1.5 px-3"
                          >
                            Mark as paid
                          </ConfirmButton>
                        )}
                        {s.from_user_id === currentUser?.user_id ? (
                          <button type="button" onClick={() => settle(s)} className="btn-success text-xs py-1.5 px-3">
                            <CreditCard className="w-3.5 h-3.5" /> Pay
                          </button>
                        ) : (
                          <span className="text-xs text-ink/60">{s.from_name.split(' ')[0]} pays this</span>
                        )}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </section>

            {pendingHolds.length > 0 && (
              <section className="editorial-card space-y-2 text-sm">
                <div className="flex justify-between gap-2">
                  <h3 className="font-bold">Held tickets, not paid yet</h3>
                  <strong>{inr(pendingTotal)}</strong>
                </div>
                {pendingHolds.map((h) => (
                  <div key={h.hold_id} className="flex justify-between gap-3 text-xs border-t border-hairline-soft pt-2">
                    <span>{h.poi_name}, {h.seats} × {inr(h.price_inr)}</span>
                    <span>{inr(Number(h.price_inr || 0) * h.seats)}</span>
                  </div>
                ))}
                <p className="text-xs text-ink/60">These count as an expense once the plan is paid for in Bookings &amp; Pay.</p>
              </section>
            )}

            <section className="editorial-card space-y-3">
              <h3 className="font-bold">History</h3>
              {expenses.length === 0 && <p className="text-sm text-ink/65">No expenses yet.</p>}
              <ul>
                {expenses.map((exp) => {
                  const shares = sharesOf(exp);
                  return (
                    <li key={exp.expense_id} className="py-3 border-t border-hairline-soft first:border-t-0 text-sm">
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <div className="min-w-0 flex-1">
                          <div className="font-medium break-words">{exp.description}</div>
                          <div className="text-xs text-ink/60">Paid by {exp.payer_name} on {fmtDay(exp.created_at)}{exp.currency !== 'INR' && ` · ${exp.currency} ${Number(exp.amount)} at ₹${Number(exp.fx_to_inr)}`}</div>
                        </div>
                        <strong>{inr(Number(exp.amount) * Number(exp.fx_to_inr))}</strong>
                        {canEdit(exp) && (
                          <span className="flex items-center gap-1">
                            <button type="button" aria-label={`Edit ${exp.description}`} onClick={() => editExpense(exp)} className="p-1 text-black/50 hover:text-black"><Pencil className="w-3.5 h-3.5" /></button>
                            <ConfirmButton
                              aria-label={`Delete ${exp.description}`}
                              question="Delete this expense?"
                              confirmLabel="Delete"
                              onConfirm={() => run(() => apiRequest(`/api/expenses/${exp.expense_id}`, { method: 'DELETE' }), 'Expense deleted.')}
                              className="p-1 text-black/50 hover:text-rose-600"
                            >
                              <Trash2 className="w-3.5 h-3.5" />
                            </ConfirmButton>
                          </span>
                        )}
                      </div>
                      <div className="text-xs text-ink/65 mt-1">
                        {exp.ledger_entries.filter((le) => shares[le.user_id] > 0).map((le) => `${le.full_name.split(' ')[0]} ${inr(shares[le.user_id])}`).join(' · ')}
                      </div>
                    </li>
                  );
                })}
              </ul>
            </section>
          </div>

          <form onSubmit={handleSave} className="editorial-card h-fit">
            <h3 className="font-bold mb-3">{form.expenseId ? 'Edit expense' : 'Add an expense'}</h3>
            <fieldset disabled={busy || cancelled} className="space-y-3">
              <label className="block text-xs font-semibold">What for
                <input className="field-input mt-1" placeholder="e.g. Dinner" value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} minLength={2} required />
              </label>
              <div className="flex gap-2">
                <label className="block text-xs font-semibold flex-1 min-w-0">Amount
                  <input className="field-input mt-1" type="number" min="0.01" step="0.01" placeholder="e.g. 1500" value={form.amount} onChange={(e) => setForm({ ...form, amount: e.target.value })} required />
                </label>
                <label className="block text-xs font-semibold w-24">Currency
                  <select className="field-input mt-1" value={form.currency} onChange={(e) => chooseCurrency(e.target.value)}>
                    {CURRENCIES.map((c) => <option key={c} value={c}>{c}</option>)}
                  </select>
                </label>
              </div>
              {foreign && (
                <label className="block text-xs font-semibold">Rupees for 1 {form.currency}
                  <input className="field-input mt-1" type="number" min="0.0001" step="any" placeholder="Looking up today's rate…" value={form.rate} onChange={(e) => setForm({ ...form, rate: e.target.value })} required />
                  {totalInr > 0 && <span className="block mt-1 font-normal text-ink/65">Comes to {inr(totalInr)}.</span>}
                </label>
              )}
              <label className="block text-xs font-semibold">Paid by
                <select className="field-input mt-1" value={payerId} onChange={(e) => setForm({ ...form, payerId: e.target.value })}>
                  {members.map((m) => <option key={m.user_id} value={m.user_id}>{m.full_name}</option>)}
                </select>
              </label>
              <label className="block text-xs font-semibold">Split
                <select className="field-input mt-1" value={form.rule} onChange={(e) => setForm({ ...form, rule: e.target.value, shares: {} })}>
                  {Object.entries(RULES).map(([key, r]) => <option key={key} value={key}>{r.label}</option>)}
                </select>
              </label>
              <p className="text-xs text-ink/65">{RULES[form.rule].hint}</p>
              {form.rule !== 'EQUAL' && (
                <div className="space-y-2">
                  {members.map((m) => (
                    <label key={m.user_id} className="flex items-center justify-between gap-2 text-xs">
                      <span className="truncate">{m.full_name}</span>
                      <span className="flex items-center gap-1.5">
                        <input
                          type="number"
                          min="0"
                          step={form.rule === 'SHARES' ? '1' : '0.01'}
                          placeholder="0"
                          className="field-input w-24 py-1.5"
                          value={form.shares[m.user_id] ?? ''}
                          onChange={(e) => setForm({ ...form, shares: { ...form.shares, [m.user_id]: e.target.value } })}
                        />
                        <span className="w-10 text-ink/60">{RULES[form.rule].unit}</span>
                      </span>
                    </label>
                  ))}
                  {form.rule !== 'SHARES' && !splitOk && (
                    <p className="text-xs text-rose-700">
                      {form.rule === 'EXACT' ? `${inr(entered)} of ${inr(totalInr)} split so far.` : `${entered}% of 100% split so far.`}
                    </p>
                  )}
                </div>
              )}
              <button type="submit" disabled={!splitOk} className="btn-primary w-full">{form.expenseId ? 'Save changes' : 'Add expense'}</button>
              {form.expenseId && <button type="button" onClick={() => setForm(BLANK)} className="btn-secondary w-full">Cancel</button>}
            </fieldset>
          </form>
        </div>
      )}
    </div>
  );
}
