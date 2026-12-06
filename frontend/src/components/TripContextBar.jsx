import React from 'react';
import { Calendar, Layers, MapPin } from 'lucide-react';
import { formatTripWindow, inferTripContext } from '../utils/tripUtils';

export default function TripContextBar({
  tripDetail,
  itineraries = [],
  tripsCount = 0,
  viewMode = 'active',
  onViewModeChange,
  dark = false,
}) {
  const tripObj = tripDetail?.trip || tripDetail;
  const ctx = inferTripContext(tripDetail, itineraries);
  const membersCount = tripDetail?.members?.length ?? tripObj?.member_count;

  const containerCls = dark
    ? 'rounded-xl bg-white/10 border border-white/20 px-4 py-2.5 flex flex-wrap items-center justify-between gap-3 text-white'
    : 'rounded-xl bg-white/85 border border-hairline px-4 py-2.5 flex flex-wrap items-center justify-between gap-3 text-ink';

  const mutedCls = dark ? 'text-white/70' : 'text-ink/60';
  const pillActive = dark ? 'bg-white text-black font-semibold' : 'bg-black text-white font-semibold';
  const pillIdle = dark
    ? 'text-white/75 hover:bg-white/10'
    : 'text-ink/70 hover:bg-surface-soft';

  return (
    <div className={containerCls}>
      <div className="flex flex-wrap items-center gap-3 text-xs">
        <span className="inline-flex items-center gap-1.5 font-bold">
          <MapPin className="w-3.5 h-3.5" />
          {tripObj?.title || 'No trip selected'}
        </span>
        {tripObj?.start_date && (
          <span className={`inline-flex items-center gap-1 font-mono ${mutedCls}`}>
            <Calendar className="w-3.5 h-3.5" />
            {formatTripWindow(tripObj.start_date, tripObj.end_date)}
          </span>
        )}
        <span className={`font-mono px-2 py-0.5 rounded-pill text-[11px] border ${dark ? 'border-white/25 bg-white/10' : 'border-hairline bg-surface-soft'}`}>
          {ctx.cityName}
        </span>
        {membersCount != null && (
          <span className={`font-mono text-[11px] ${mutedCls}`}>
            {membersCount} member{Number(membersCount) === 1 ? '' : 's'}
          </span>
        )}
      </div>

      {onViewModeChange && (
        <div className={`inline-flex items-center gap-1 p-1 rounded-pill border text-xs ${dark ? 'border-white/20 bg-white/5' : 'border-hairline bg-surface-soft'}`}>
          <button
            type="button"
            onClick={() => onViewModeChange('active')}
            className={`px-3 py-1 rounded-pill transition-colors cursor-pointer ${viewMode === 'active' ? pillActive : pillIdle}`}
          >
            Current Trip
          </button>
          <button
            type="button"
            onClick={() => onViewModeChange('grouped')}
            className={`px-3 py-1 rounded-pill inline-flex items-center gap-1 transition-colors cursor-pointer ${viewMode === 'grouped' ? pillActive : pillIdle}`}
          >
            <Layers className="w-3 h-3" />
            All Trips ({tripsCount})
          </button>
        </div>
      )}
    </div>
  );
}
