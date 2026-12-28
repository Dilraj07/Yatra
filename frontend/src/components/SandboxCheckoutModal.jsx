import React, { useEffect, useState } from 'react';
import { CreditCard, Landmark, ShieldCheck, Smartphone, X, AlertTriangle } from 'lucide-react';

const METHODS = [
  { id: 'Google Pay (UPI)', label: 'Google Pay / UPI', icon: Smartphone, prefix: 'pay_gpay_' },
  { id: 'PhonePe UPI', label: 'PhonePe UPI', icon: Smartphone, prefix: 'pay_ppe_' },
  { id: 'HDFC Bank NetBanking', label: 'NetBanking', icon: Landmark, prefix: 'pay_nb_' },
  { id: 'Debit / Credit Card', label: 'Card (Visa / RuPay)', icon: CreditCard, prefix: 'pay_card_' },
];

export default function SandboxCheckoutModal({
  amountInr,
  title,
  description,
  customerName,
  customerEmail,
  onConfirm,
  onFail,
  onDismiss,
}) {
  const [selected, setSelected] = useState(METHODS[0]);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const onKey = (e) => {
      if (e.key === 'Escape' && !busy) onDismiss?.();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [busy, onDismiss]);

  const formattedAmount = Number(amountInr || 0).toLocaleString('en-IN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });

  async function handleConfirm() {
    setBusy(true);
    try {
      await onConfirm?.(selected.id, selected.prefix);
    } finally {
      setBusy(false);
    }
  }

  async function handleFail() {
    setBusy(true);
    try {
      await onFail?.('Payment declined by user simulation');
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-xs p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Yatra Sandbox Checkout"
      onClick={(e) => {
        if (e.target === e.currentTarget && !busy) onDismiss?.();
      }}
    >
      <div className="bg-white rounded-2xl shadow-2xl max-w-md w-full overflow-hidden text-slate-800 border border-slate-200">
        <div className="bg-slate-900 text-white px-5 py-4 flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <ShieldCheck className="w-5 h-5 text-emerald-400 shrink-0" />
            <div>
              <div className="font-bold text-sm flex items-center gap-2">
                <span>Yatra Checkout</span>
                <span className="text-[10px] bg-emerald-500/20 text-emerald-300 border border-emerald-500/30 font-mono px-2 py-0.5 rounded-full">
                  SANDBOX
                </span>
              </div>
              <div className="text-[11px] text-slate-400 font-mono">Simulated local payment (no real charge)</div>
            </div>
          </div>
          <button
            type="button"
            disabled={busy}
            onClick={onDismiss}
            aria-label="Close checkout"
            className="w-8 h-8 rounded-full bg-slate-800 hover:bg-slate-700 text-slate-300 hover:text-white flex items-center justify-center disabled:opacity-50"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="bg-slate-50 border-b border-slate-200 px-5 py-3.5 flex items-center justify-between gap-3">
          <div>
            <div className="text-[10px] text-slate-500 uppercase tracking-wider font-semibold font-mono">Amount Payable</div>
            <div className="text-2xl font-bold font-mono text-slate-900">₹{formattedAmount}</div>
          </div>
          <div className="text-right min-w-0">
            <div className="text-xs font-semibold text-slate-800 truncate">{title || 'Trip Payment'}</div>
            <div className="text-[11px] text-slate-500 truncate">{customerName} ({customerEmail})</div>
          </div>
        </div>

        <div className="p-5 space-y-4">
          {description && (
            <p className="text-xs text-slate-600">{description}</p>
          )}

          <div className="space-y-2">
            <div className="text-[11px] font-mono uppercase tracking-wider text-slate-500">Payment Method</div>
            <div className="grid grid-cols-1 gap-2">
              {METHODS.map((m) => {
                const Icon = m.icon;
                const active = selected.id === m.id;
                return (
                  <button
                    key={m.id}
                    type="button"
                    onClick={() => setSelected(m)}
                    className={`w-full px-3.5 py-2.5 rounded-xl border text-left text-xs font-semibold flex items-center gap-2.5 transition-colors ${
                      active
                        ? 'border-slate-900 bg-slate-900 text-white'
                        : 'border-slate-200 bg-white text-slate-800 hover:bg-slate-50'
                    }`}
                  >
                    <Icon className="w-4 h-4 shrink-0" />
                    <span>{m.label}</span>
                  </button>
                );
              })}
            </div>
          </div>

          <div className="pt-2 space-y-2">
            <button
              type="button"
              disabled={busy}
              onClick={handleConfirm}
              className="w-full py-2.5 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-bold disabled:opacity-50"
            >
              {busy ? 'Verifying signature...' : `Pay ₹${formattedAmount} (Sandbox)`}
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={handleFail}
              className="w-full py-2 rounded-xl border border-rose-200 bg-rose-50 hover:bg-rose-100 text-rose-700 text-xs font-semibold flex items-center justify-center gap-1.5 disabled:opacity-50"
            >
              <AlertTriangle className="w-3.5 h-3.5" />
              <span>Simulate Payment Decline</span>
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
