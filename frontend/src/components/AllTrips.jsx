import React from 'react';
import { fmtDateRange, statusLabel } from '../utils/format';

/** The "All trips" view used by several screens: one card per trip, with that screen's own details inside. */
export default function AllTrips({ groups = [], activeTripId, onOpen, dark = false, children }) {
  return (
    <div className="space-y-4">
      {groups.map((g) => {
        const isCurrent = Number(g.trip_id) === Number(activeTripId);
        return (
          <section key={g.trip_id} className={dark ? 'rounded-xl bg-white/10 border border-white/20 p-5 space-y-3' : 'editorial-card space-y-3'}>
            <div className={`flex flex-wrap items-center justify-between gap-2 pb-2 border-b ${dark ? 'border-white/15' : 'border-hairline-soft'}`}>
              <div>
                <h3 className="font-bold text-sm">{g.title}</h3>
                <p className={`text-xs ${dark ? 'text-white/70' : 'text-ink/60'}`}>
                  {fmtDateRange(g.start_date, g.end_date)} · {statusLabel(g.status, 'trip')}
                </p>
              </div>
              <button type="button" onClick={() => onOpen(Number(g.trip_id))} className="btn-secondary text-xs py-1.5 px-3">
                {isCurrent ? 'Back to this trip' : 'Open trip'}
              </button>
            </div>
            {children(g)}
          </section>
        );
      })}
    </div>
  );
}
