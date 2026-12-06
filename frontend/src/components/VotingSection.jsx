import React, { useEffect, useState } from 'react';
import { Check, Vote, X } from 'lucide-react';
import { apiRequest } from '../api/client';
import TripContextBar from './TripContextBar';
import { formatTripWindow } from '../utils/tripUtils';

export default function VotingSection({
  activeTripId,
  tripDetail,
  trips = [],
  groupedOverview = [],
  proposals = [],
  itineraries = [],
  currentUser,
  onSelectTrip,
  onRefresh,
  notify,
}) {
  const [viewMode, setViewMode] = useState('active');
  const [voterOverride, setVoterOverride] = useState('');

  useEffect(() => {
    setVoterOverride('');
  }, [activeTripId]);

  async function handleVote(proposalId, choice) {
    try {
      await apiRequest(`/api/voting/proposals/${proposalId}/vote`, {
        method: 'POST',
        body: JSON.stringify({ choice, user_id: voterOverride ? Number(voterOverride) : null }),
      });
      notify('success', `Recorded "${choice}" vote.`);
      if (onRefresh) onRefresh(activeTripId);
    } catch (err) {
      notify('error', err.message, err.pgDetail);
    }
  }

  async function handleCommitApproval(itineraryId) {
    try {
      await apiRequest(`/api/voting/itineraries/${itineraryId}/approve`, { method: 'POST' });
      notify('success', `Itinerary #${itineraryId} APPROVED! Deferred quorum trigger satisfied.`);
      if (onRefresh) onRefresh(activeTripId);
    } catch (err) {
      notify('error', err.message, err.pgDetail);
    }
  }

  return (
    <div className="color-block bg-block-cream space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h2 className="display-lg">Group Approvals</h2>
          <p className="text-xs text-ink/70 mt-1">Vote together before confirming a trip plan.</p>
        </div>
        {tripDetail?.members?.length > 0 && (
          <div className="bg-canvas border border-hairline rounded-md p-2.5 min-w-[220px]">
            <label className="caption-mono block mb-1">VOTE AS</label>
            <select
              aria-label="Vote as"
              className="field-input py-1.5 text-sm"
              value={voterOverride}
              onChange={(e) => setVoterOverride(e.target.value)}
            >
              <option value="">You (Signed-in User)</option>
              {tripDetail.members.map((m) => (
                <option key={m.user_id} value={m.user_id}>
                  {m.full_name}
                </option>
              ))}
            </select>
          </div>
        )}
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
            const gProps = g.proposals || [];
            return (
              <div key={g.trip_id} className="editorial-card space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-hairline-soft">
                  <div>
                    <span className="font-bold text-sm">{g.title}</span>
                    <span className="text-xs font-mono text-ink/55 ml-2">{formatTripWindow(g.start_date, g.end_date)}</span>
                  </div>
                  <button
                    type="button"
                    onClick={() => {
                      onSelectTrip?.(Number(g.trip_id));
                      setViewMode('active');
                    }}
                    className="btn-secondary text-xs py-1 px-3 cursor-pointer"
                  >
                    Open Trip Votes
                  </button>
                </div>
                {gProps.length === 0 ? (
                  <p className="text-xs text-ink/55">No approval proposals for this trip yet.</p>
                ) : (
                  gProps.map((p) => (
                    <div key={p.proposal_id} className="rounded-md bg-surface-soft px-3.5 py-2 flex justify-between items-center text-xs">
                      <span>Plan v{p.itinerary_version}: {p.itinerary_summary}</span>
                      <span className="font-mono font-bold">{p.approve_count} approve · {p.reject_count} reject ({p.itinerary_status})</span>
                    </div>
                  ))
                )}
              </div>
            );
          })}
        </div>
      ) : (
      <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
        {proposals.map((prop) => (
          <div key={prop.proposal_id} className="editorial-card space-y-4">
            <div className="flex justify-between items-start gap-2">
              <div>
                <span className="caption-mono">
                  Plan v{prop.itinerary_version}
                </span>
                <h3 className="text-lg font-bold mt-0.5">{prop.itinerary_summary}</h3>
              </div>
              <span className="caption-mono px-2.5 py-1 rounded-pill bg-surface-soft border border-hairline">
                {prop.itinerary_status}
              </span>
            </div>

            <div className="rounded-md bg-surface-soft p-3.5 flex items-center justify-between">
              <div className="font-bold text-lg">
                {prop.approve_count} / {prop.member_count || prop.required_votes} members accepted
              </div>
              {prop.approve_count >= (prop.member_count || prop.required_votes) &&
              !(prop.votes || []).some((v) => v.choice === 'REJECT') ? (
                <span className="inline-flex items-center gap-1 text-sm font-medium text-semantic-success">
                  <Check className="w-4 h-4" /> All Accepted
                </span>
              ) : (
                <span className="caption-mono">ALL MEMBERS NEEDED</span>
              )}
            </div>

            <div className="space-y-1">
              {(prop.votes || []).map((v) => (
                <div key={v.user_id} className="flex justify-between text-sm py-1 border-b border-hairline-soft">
                  <span>{v.full_name}</span>
                  <span className="caption-mono">{v.choice}</span>
                </div>
              ))}
            </div>

            <div className="flex flex-wrap gap-2">
              <button
                onClick={() => handleVote(prop.proposal_id, 'APPROVE')}
                className="btn-success text-sm py-2 px-4"
              >
                <Vote className="w-4 h-4" /> Approve
              </button>
              <button
                onClick={() => handleVote(prop.proposal_id, 'REJECT')}
                className="bg-rose-50 hover:bg-rose-100 border border-rose-200 text-rose-700 font-semibold rounded-pill text-sm py-2 px-4 transition-all active:scale-[0.98]"
              >
                Reject
              </button>
              <button
                onClick={() => handleCommitApproval(prop.itinerary_id)}
                className="btn-secondary text-sm py-2 px-4 ml-auto border-primary"
              >
                Confirm Plan
              </button>
            </div>
          </div>
        ))}

        {proposals.length === 0 && (
          <div className="col-span-full editorial-card p-10 text-center text-ink/50 text-sm">
            No plans waiting for approval yet. Share a plan from Itinerary to start voting.
          </div>
        )}
      </div>
      )}
    </div>
  );
}
