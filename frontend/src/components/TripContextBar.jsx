import React from 'react';
import { Layers } from 'lucide-react';
import { inferTripContext } from '../utils/tripUtils';
import { fmtDateRange } from '../utils/format';

export default function TripContextBar({ tripDetail, itineraries = [], tripsCount = 0, viewMode = 'active', onViewModeChange, dark = false }) {
  const trip = tripDetail?.trip || {};
  const { city } = inferTripContext(tripDetail, itineraries);
  const members = tripDetail?.members?.length || 0;
  const muted = dark ? 'text-white/75' : 'text-ink/65';
  const tab = (active) =>
    `px-3 py-1 rounded-pill inline-flex items-center gap-1 ${
      active ? (dark ? 'bg-white text-black font-semibold' : 'bg-black text-white font-semibold') : dark ? 'text-white/80 hover:bg-white/10' : 'text-ink/70 hover:bg-surface-soft'
    }`;

  return (
    <div
      className={`rounded-xl border px-4 py-2.5 flex flex-wrap items-center justify-between gap-3 text-xs ${
        dark ? 'bg-white/10 border-white/20 text-white' : 'bg-white/85 border-hairline text-ink'
      }`}
    >
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <strong className="text-sm">{trip.title}</strong>
        <span className={muted}>
          {[fmtDateRange(trip.start_date, trip.end_date), city, `${members} ${members === 1 ? 'member' : 'members'}`].filter(Boolean).join(' · ')}
        </span>
      </div>
      {onViewModeChange && tripsCount > 1 && (
        <div className={`inline-flex items-center gap-1 p-1 rounded-pill border ${dark ? 'border-white/20 bg-white/5' : 'border-hairline bg-surface-soft'}`}>
          <button type="button" aria-pressed={viewMode === 'active'} onClick={() => onViewModeChange('active')} className={tab(viewMode === 'active')}>
            This trip
          </button>
          <button type="button" aria-pressed={viewMode === 'grouped'} onClick={() => onViewModeChange('grouped')} className={tab(viewMode === 'grouped')}>
            <Layers className="w-3 h-3" /> All trips ({tripsCount})
          </button>
        </div>
      )}
    </div>
  );
}
