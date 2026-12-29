import React, { useState } from 'react';

/** A button that asks once, in place, before doing something that is hard to undo. */
export default function ConfirmButton({ children, question, confirmLabel = 'Yes', onConfirm, className = '', ...rest }) {
  const [asking, setAsking] = useState(false);
  if (!asking) {
    return (
      <button type="button" className={className} onClick={() => setAsking(true)} {...rest}>
        {children}
      </button>
    );
  }
  return (
    <span role="group" aria-label={question} className="inline-flex flex-wrap items-center gap-2 text-xs text-black bg-amber-50 border border-amber-300 rounded-lg px-2.5 py-1.5">
      <span>{question}</span>
      <button
        type="button"
        autoFocus
        className="font-bold underline"
        onClick={() => {
          setAsking(false);
          onConfirm();
        }}
      >
        {confirmLabel}
      </button>
      <button type="button" className="underline" onClick={() => setAsking(false)}>
        No
      </button>
    </span>
  );
}
