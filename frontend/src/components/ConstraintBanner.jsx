import React, { useEffect } from 'react';
import { ShieldAlert, CheckCircle2, X } from 'lucide-react';

export default function ConstraintBanner({ feedback, onClose }) {
  const isError = feedback?.type === 'error';

  useEffect(() => {
    if (!feedback) return undefined;
    const timer = setTimeout(onClose, isError ? 12000 : 5000);
    return () => clearTimeout(timer);
  }, [feedback, isError, onClose]);

  if (!feedback) return null;
  // Set when a database rule, rather than app code, refused the change.
  const rule = feedback.pgDetail?.constraint || feedback.pgDetail?.enforced_by;

  return (
    <div
      role={isError ? 'alert' : 'status'}
      className={`fixed top-20 inset-x-4 sm:left-auto sm:right-5 sm:w-[26rem] z-50 rounded-lg border p-3.5 shadow-lg flex items-start gap-3 ${
        isError ? 'bg-rose-50 border-rose-300 text-rose-950' : 'bg-emerald-50 border-emerald-300 text-emerald-950'
      }`}
    >
      {isError ? <ShieldAlert className="w-5 h-5 shrink-0" /> : <CheckCircle2 className="w-5 h-5 shrink-0" />}
      <div className="flex-1 min-w-0 space-y-1">
        <p className="text-sm leading-snug">{feedback.message}</p>
        {isError && rule && (
          <p className="text-xs opacity-75 break-words">
            Stopped by the database rule <code>{rule}</code>
            {feedback.pgDetail.error_code ? ` (${feedback.pgDetail.error_code})` : ''}
          </p>
        )}
      </div>
      <button type="button" onClick={onClose} aria-label="Close message" className="p-0.5 opacity-60 hover:opacity-100">
        <X className="w-4 h-4" />
      </button>
    </div>
  );
}
