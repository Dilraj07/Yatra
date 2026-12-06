import React, { useEffect, useMemo, useState } from 'react';
import { Sparkles, CalendarClock, Trash2, ArrowRight } from 'lucide-react';
import { apiRequest } from '../api/client';
import TripContextBar from './TripContextBar';
import { formatTripWindow, inferTripContext } from '../utils/tripUtils';

export default function PlannerSection({
  activeTripId,
  tripDetail,
  trips = [],
  groupedOverview = [],
  itineraries = [],
  onSelectTrip,
  onRefresh,
  notify,
}) {
  const tripCtx = useMemo(() => inferTripContext(tripDetail, itineraries), [tripDetail, itineraries]);
  const [viewMode, setViewMode] = useState('active');
  const [prompt, setPrompt] = useState('');
  const [loading, setLoading] = useState(false);

  const [legTitle, setLegTitle] = useState('');
  const [spanStart, setSpanStart] = useState(() => `${tripCtx.startDate}T09:00`);
  const [spanEnd, setSpanEnd] = useState(() => `${tripCtx.startDate}T11:30`);
  const [legCost, setLegCost] = useState('');

  useEffect(() => {
    setPrompt(`Plan an itinerary for ${tripCtx.title} (${tripCtx.cityName})`);
    setLegTitle(`${tripCtx.cityName} Highlight Activity`);
    setSpanStart(`${tripCtx.startDate}T09:00`);
    setSpanEnd(`${tripCtx.startDate}T11:30`);
  }, [activeTripId, tripCtx.title, tripCtx.cityName, tripCtx.startDate]);

  async function handleAiDraft(e) {
    e.preventDefault();
    if (!activeTripId) return;
    setLoading(true);
    try {
      const res = await apiRequest('/api/itineraries/ai-draft', {
        method: 'POST',
        body: JSON.stringify({ trip_id: activeTripId, prompt, inject_overlap_test: false }),
      });
      notify('success', `Created Plan v${res.itinerary.version}.`);
      onRefresh(activeTripId);
    } catch (err) {
      notify('error', err.message, err.pgDetail);
    } finally {
      setLoading(false);
    }
  }

  async function handleQuickLeg(e) {
    e.preventDefault();
    const itinId = itineraries[0]?.itinerary_id;
    if (!itinId) return;
    try {
      await apiRequest(`/api/itineraries/${itinId}/legs`, {
        method: 'POST',
        body: JSON.stringify({
          kind: 'ACTIVITY',
          title: legTitle,
          span_start: new Date(spanStart).toISOString(),
          span_end: new Date(spanEnd).toISOString(),
          est_cost_inr: Number(legCost),
          participant_ids: (tripDetail?.members || []).map((m) => m.user_id),
        }),
      });
      notify('success', 'Activity added.');
      onRefresh(activeTripId);
    } catch (err) {
      notify('error', err.message, err.pgDetail);
    }
  }

  async function handleSendToVote(itineraryId) {
    try {
      await apiRequest('/api/voting/proposals', {
        method: 'POST',
        body: JSON.stringify({ trip_id: activeTripId, itinerary_id: itineraryId }),
      });
      notify('success', 'Shared with the group for approval.');
      onRefresh(activeTripId);
    } catch (err) {
      notify('error', err.message, err.pgDetail);
    }
  }

  async function handleRemoveLeg(legId) {
    try {
      await apiRequest(`/api/itineraries/legs/${legId}`, { method: 'DELETE' });
      notify('success', 'Removed stop from itinerary.');
      onRefresh(activeTripId);
    } catch (err) {
      notify('error', err.message, err.pgDetail);
    }
  }

  return (
    <div className="color-block bg-block-lilac space-y-6">
      <div>
        <h2 className="display-lg">Itinerary</h2>
        <p className="text-xs text-ink/70 mt-1">Generate a trip plan or add activities without schedule conflicts.</p>
      </div>

      <TripContextBar
        tripDetail={tripDetail}
        itineraries={itineraries}
        tripsCount={trips.length}
        viewMode={viewMode}
        onViewModeChange={setViewMode}
      />

      {viewMode === 'grouped' ? (
        <div className="space-y-4">
          {(groupedOverview.length > 0 ? groupedOverview : trips).map((g) => {
            const gItins = g.itineraries || [];
            const isCurrent = Number(g.trip_id) === Number(activeTripId);
            return (
              <div key={g.trip_id} className="editorial-card space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-hairline-soft">
                  <div>
                    <span className="font-bold text-base text-black">{g.title}</span>
                    <div className="text-xs font-mono text-ink/60">
                      {formatTripWindow(g.start_date, g.end_date)} · {g.status} · {gItins.length} plan{gItins.length === 1 ? '' : 's'}
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => {
                      onSelectTrip?.(Number(g.trip_id));
                      setViewMode('active');
                    }}
                    className={`text-xs py-1.5 px-3.5 rounded-pill inline-flex items-center gap-1 cursor-pointer ${
                      isCurrent ? 'bg-black text-white' : 'btn-secondary'
                    }`}
                  >
                    {isCurrent ? 'Viewing Now' : 'Open Trip Plan'}
                    <ArrowRight className="w-3.5 h-3.5" />
                  </button>
                </div>
                {gItins.length === 0 ? (
                  <p className="text-xs text-ink/55">No itineraries created for this trip yet.</p>
                ) : (
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                    {gItins.map((it) => (
                      <div key={it.itinerary_id} className="rounded-md bg-surface-soft p-3 text-xs space-y-1">
                        <div className="flex items-center justify-between">
                          <span className="caption-mono font-bold">Plan v{it.version} · {it.status}</span>
                          <span className="font-mono font-bold">₹{Number(it.total_cost_inr || 0).toLocaleString()}</span>
                        </div>
                        <p className="text-ink/80 truncate">{it.summary || 'Itinerary draft'}</p>
                        <div className="text-[11px] font-mono text-ink/55">{it.leg_count || 0} stops</div>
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
          <div className="editorial-card">
            <form onSubmit={handleAiDraft} className="flex flex-col md:flex-row gap-3">
              <input
                aria-label="Plan request"
                placeholder="Describe the destination, dates, and budget for this trip"
                className="field-input flex-1"
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                required
              />
              <button type="submit" disabled={loading} className="btn-magenta shrink-0">
                <Sparkles className="w-4 h-4" /> {loading ? 'Generating...' : 'Generate Plan'}
              </button>
            </form>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
            <div className="lg:col-span-2 space-y-4">
              {itineraries.length === 0 && (
                <div className="editorial-card p-8 text-center text-sm text-ink/60">
                  This trip (<strong>{tripCtx.title}</strong>) has no itinerary yet.
                </div>
              )}
              {itineraries.map((it) => (
            <div key={it.itinerary_id} className="editorial-card space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2 pb-2.5 border-b border-hairline-soft">
                <div>
                  <span className="caption-mono">Plan v{it.version} · {it.status}</span>
                  <p className="text-sm font-medium">{it.summary}</p>
                </div>
                {it.status === 'DRAFT' && (
                  <button onClick={() => handleSendToVote(it.itinerary_id)} className="btn-primary text-xs py-1.5 px-4">
                    Request Approval
                  </button>
                )}
              </div>
              <div className="space-y-2">
                {it.legs.map((leg) => (
                  <div key={leg.leg_id} className="rounded-md bg-surface-soft p-3 flex justify-between items-center gap-3 text-sm">
                    <div>
                      <span className="caption-mono bg-primary text-white px-1.5 py-0.5 rounded-xs mr-2">{leg.kind}</span>
                      <span className="font-medium">{leg.title}</span>
                      <div className="text-xs font-mono mt-0.5 flex items-center gap-1">
                        <CalendarClock className="w-3.5 h-3.5" />
                        {new Date(leg.span_start).toLocaleString()} → {new Date(leg.span_end).toLocaleTimeString()}
                      </div>
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                      <span className="font-mono font-medium">₹{Number(leg.est_cost_inr).toLocaleString()}</span>
                      {it.status !== 'CONFIRMED' && (
                        <button
                          type="button"
                          onClick={() => handleRemoveLeg(leg.leg_id)}
                          title="Remove from itinerary"
                          className="p-1 text-black/40 hover:text-rose-600"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          ))}
        </div>

        <div className="editorial-card space-y-3 h-fit">
          <span className="caption-mono">ADD ACTIVITY</span>
          <p className="text-xs text-ink/70">Overlapping times are automatically blocked.</p>
          <form onSubmit={handleQuickLeg} className="space-y-2.5">
            <input className="field-input" value={legTitle} onChange={(e) => setLegTitle(e.target.value)} required />
            <input className="field-input" type="datetime-local" value={spanStart} onChange={(e) => setSpanStart(e.target.value)} required />
            <input className="field-input" type="datetime-local" value={spanEnd} onChange={(e) => setSpanEnd(e.target.value)} required />
            <input className="field-input" type="number" value={legCost} onChange={(e) => setLegCost(e.target.value)} />
            <button type="submit" className="btn-primary w-full">Add Activity</button>
          </form>
        </div>
      </div>
        </>
      )}
    </div>
  );
}
