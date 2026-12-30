import React, { useState } from 'react';
import { Check, X } from 'lucide-react';
import { apiRequest } from '../api/client';
import AllTrips from './AllTrips';
import TripContextBar from './TripContextBar';
import { fmtWhen, inr, statusLabel } from '../utils/format';

export default function VotingSection({
  activeTripId, tripDetail, trips = [], groupedOverview = [], proposals = [], itineraries = [], currentUser, onSelectTrip, onOpenBookings, onRefresh, notify,
}) {
  const [viewMode, setViewMode] = useState('active');
  const [busy, setBusy] = useState(false);
  const members = tripDetail?.members || [];
  const cancelled = tripDetail?.trip?.status === 'CANCELLED';
  const isOrganizer = Number(currentUser?.user_id) === Number(tripDetail?.trip?.organizer_id);

  async function run(path, body, message) {
    setBusy(true);
    try {
      await apiRequest(path, { method: 'POST', ...(body ? { body: JSON.stringify(body) } : {}) });
      notify('success', message);
      await onRefresh(activeTripId);
    } catch (err) {
      notify('error', err.message, err.pgDetail);
    } finally {
      setBusy(false);
    }
  }

  // Only the newest vote on each plan matters.
  const latest = proposals.filter((p, i) => proposals.findIndex((q) => q.itinerary_id === p.itinerary_id) === i);

  return (
    <div className="color-block bg-block-cream space-y-6">
      <div>
        <h2 className="display-lg">Approvals</h2>
        <p className="text-sm text-ink/70 mt-1">Each person votes from their own account. A plan can be paid for once enough people approve it.</p>
      </div>

      <TripContextBar tripDetail={tripDetail} itineraries={itineraries} tripsCount={trips.length} viewMode={viewMode} onViewModeChange={setViewMode} />

      {viewMode === 'grouped' ? (
        <AllTrips groups={groupedOverview} activeTripId={activeTripId} onOpen={(id) => { onSelectTrip(id); setViewMode('active'); }}>
          {(g) =>
            g.proposals.length === 0 ? (
              <p className="text-xs text-ink/60">Nothing has been put to a vote yet.</p>
            ) : (
              g.proposals.map((p) => (
                <div key={p.proposal_id} className="rounded-md bg-surface-soft px-3.5 py-2 flex flex-wrap justify-between gap-2 text-xs">
                  <span className="min-w-0 flex-1 truncate">Plan v{p.itinerary_version}: {p.itinerary_summary}</span>
                  <span className="font-semibold">{p.approve_count} approved, {p.reject_count} rejected · {statusLabel(p.itinerary_status)}</span>
                </div>
              ))
            )
          }
        </AllTrips>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          {latest.map((prop) => {
            const itin = itineraries.find((i) => i.itinerary_id === prop.itinerary_id);
            const total = (itin?.legs || []).reduce((sum, l) => sum + Number(l.est_cost_inr), 0);
            const ended = new Date(prop.window_end) <= new Date();
            const open = prop.itinerary_status === 'PROPOSED' && prop.status === 'OPEN' && !ended && !cancelled;
            const settled = ['APPROVED', 'CONFIRMED'].includes(prop.itinerary_status);
            const mine = prop.votes.find((v) => v.user_id === currentUser?.user_id)?.choice;
            const missing = Math.max(0, prop.required_votes - prop.approve_count);
            return (
              <article key={prop.proposal_id} className="editorial-card space-y-4">
                <div>
                  <h3 className="font-bold">Plan v{prop.itinerary_version} <span className="font-normal text-ink/60">· {statusLabel(prop.itinerary_status)} · {inr(total)}</span></h3>
                  <p className="text-sm text-ink/75 mt-0.5">{prop.itinerary_summary}</p>
                  <p className="text-xs text-ink/60 mt-1">
                    Started by {prop.raised_by_name}{open ? `. Voting closes ${fmtWhen(prop.window_end)}.` : ''}
                  </p>
                </div>

                <div className="space-y-1.5">
                  <div className="flex justify-between text-sm">
                    <strong>{prop.approve_count} of {prop.required_votes} approvals</strong>
                    <span className="text-ink/65">{prop.quorum_pct}% of {prop.member_count} members</span>
                  </div>
                  <div className="h-2 rounded-full bg-surface-soft overflow-hidden" aria-hidden="true">
                    <div className="h-full bg-emerald-600" style={{ width: `${Math.min(100, (prop.approve_count / prop.required_votes) * 100)}%` }} />
                  </div>
                </div>

                <ul className="text-sm">
                  {members.map((m) => {
                    const choice = prop.votes.find((v) => v.user_id === m.user_id)?.choice;
                    return (
                      <li key={m.user_id} className="flex justify-between py-1.5 border-b border-hairline-soft">
                        <span>{m.full_name}{m.user_id === currentUser?.user_id ? ' (you)' : ''}</span>
                        <span className={choice === 'APPROVE' ? 'text-emerald-700 font-semibold' : choice === 'REJECT' ? 'text-rose-700 font-semibold' : 'text-ink/55'}>
                          {choice ? statusLabel(choice) : 'Not voted'}
                        </span>
                      </li>
                    );
                  })}
                </ul>

                {open && (
                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      disabled={busy || mine === 'APPROVE'}
                      onClick={() => run(`/api/voting/proposals/${prop.proposal_id}/vote`, { choice: 'APPROVE' }, 'You approved this plan.')}
                      className="btn-success text-sm py-2 px-4"
                    >
                      <Check className="w-4 h-4" /> {mine === 'APPROVE' ? 'You approved' : 'Approve'}
                    </button>
                    <button
                      type="button"
                      disabled={busy || mine === 'REJECT'}
                      onClick={() => run(`/api/voting/proposals/${prop.proposal_id}/vote`, { choice: 'REJECT' }, 'You rejected this plan.')}
                      className="btn-secondary text-sm py-2 px-4 text-rose-700"
                    >
                      <X className="w-4 h-4" /> {mine === 'REJECT' ? 'You rejected' : 'Reject'}
                    </button>
                    {isOrganizer && <button
                      type="button"
                      disabled={busy || !prop.quorum_met}
                      onClick={() => run(`/api/voting/itineraries/${prop.itinerary_id}/approve`, null, 'The plan is approved. It can now be paid for.')}
                      className="btn-primary text-sm py-2 px-4 sm:ml-auto"
                    >
                      Finish vote
                    </button>}
                    {!isOrganizer && prop.quorum_met && (
                      <p className="w-full text-xs text-ink/65">The organizer can now finish the vote.</p>
                    )}
                    {!prop.quorum_met && (
                      <p className="w-full text-xs text-ink/65">{missing} more {missing === 1 ? 'approval is' : 'approvals are'} needed before the vote can be finished.</p>
                    )}
                  </div>
                )}
                {prop.itinerary_status === 'PROPOSED' && !open && !cancelled && (
                  <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
                    <span className="text-ink/70">Voting on this plan has closed.</span>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => run('/api/voting/proposals', { trip_id: activeTripId, itinerary_id: prop.itinerary_id }, 'A new vote is open.')}
                      className="btn-primary text-sm py-2 px-4"
                    >
                      Vote again
                    </button>
                  </div>
                )}
                {settled && (
                  <button type="button" onClick={onOpenBookings} className="btn-primary text-sm py-2 px-4">
                    {prop.itinerary_status === 'CONFIRMED' ? 'See booking' : 'Go to payment'}
                  </button>
                )}
              </article>
            );
          })}

          {proposals.length === 0 && (
            <div className="col-span-full editorial-card p-10 text-center text-ink/65 text-sm">Nothing to vote on yet. Open Itinerary and press Start vote on a plan.</div>
          )}
        </div>
      )}
    </div>
  );
}
