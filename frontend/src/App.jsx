import React, { useEffect, useState, useCallback, useRef } from 'react';
import {
  LogOut,
  RefreshCw,
  User,
  Compass,
  ChevronDown,
  MessageSquare,
  MapPin,
  Ticket,
  Wallet,
  Vote,
  Plane,
  CreditCard,
} from 'lucide-react';
import { useAuth, useUser, useClerk, UserButton } from '@clerk/react';
import { apiRequest, clearAuthSession, getAuthSource, getStoredUser, clerkSync } from './api/client';
import AuthModal from './components/AuthModal';
import ConstraintBanner from './components/ConstraintBanner';
import TripChatHub from './components/TripChatHub';
import TripsSection from './components/TripsSection';
import PlannerSection from './components/PlannerSection';
import VotingSection from './components/VotingSection';
import ExpensesSection from './components/ExpensesSection';
import OperatorSection from './components/OperatorSection';
import LiveRadarSection from './components/LiveRadarSection';
import SagaSection from './components/SagaSection';
import NotificationPopover from './components/chat/NotificationPopover';
import { chatApi, getChatAuthToken } from './api/chatApi';

const WORKSPACE_TABS = [
  { id: 'chat', label: 'Workspace', icon: MessageSquare },
  { id: 'itinerary', label: 'Itinerary', icon: MapPin },
  { id: 'radar', label: 'Flights & Stays', icon: Plane },
  { id: 'tickets', label: 'Tickets', icon: Ticket },
  { id: 'voting', label: 'Approvals', icon: Vote },
  { id: 'payments', label: 'Bookings & Pay', icon: CreditCard },
  { id: 'expenses', label: 'Expenses', icon: Wallet },
  { id: 'trips', label: 'Trips', icon: Compass },
];

function YatraLogo({ size = 'md' }) {
  const iconClass = size === 'sm' ? 'w-5 h-5' : 'w-7 h-7';
  return (
    <svg
      viewBox="0 0 24 24"
      className={`${iconClass} shrink-0`}
      fill="none"
      aria-hidden="true"
    >
      {/* Companion traveler pin */}
      <path
        d="M16.5 3.5a4.5 4.5 0 0 0-4.5 4.5c0 3.2 4.5 9.5 4.5 9.5S21 11.2 21 8a4.5 4.5 0 0 0-4.5-4.5z"
        fill="#dceeb1"
        stroke="#000000"
        strokeWidth="1.5"
        strokeLinejoin="round"
      />
      <circle cx="16.5" cy="8" r="1.4" fill="#000000" />
      {/* Primary destination pin */}
      <path
        d="M8.5 5.5a5 5 0 0 0-5 5c0 3.6 5 10 5 10s5-6.4 5-10a5 5 0 0 0-5-5z"
        fill="#000000"
        stroke="#ffffff"
        strokeWidth="1.3"
        strokeLinejoin="round"
      />
      <circle cx="8.5" cy="10.5" r="1.8" fill="#ffffff" />
    </svg>
  );
}

function AppCore({ hasClerk = true, clerkState }) {
  const [user, setUser] = useState(() => getStoredUser());
  const [authOpen, setAuthOpen] = useState(() => {
    try {
      return /^#\/(?:sso-callback|factor-|verify)/.test(window.location.hash || '');
    } catch {
      return false;
    }
  });
  const [profileOpen, setProfileOpen] = useState(false);
  const [feedback, setFeedback] = useState(null);
  const [clerkSyncStatus, setClerkSyncStatus] = useState('idle');
  const [clerkSyncError, setClerkSyncError] = useState('');
  const [activeTab, setActiveTab] = useState('chat');
  const [isScrolled, setIsScrolled] = useState(false);

  const { isLoaded: clerkLoaded, isSignedIn: clerkSignedIn, user: clerkUser, signOut: clerkSignOut, getToken: getClerkToken } = clerkState;

  const [allUsers, setAllUsers] = useState([]);
  const userId = user?.user_id;
  const [tripDirectory, setTripDirectory] = useState(null);
  const [activeTripId, setActiveTripId] = useState(() => {
    try {
      const saved = Number(localStorage.getItem('yatra_active_trip_id'));
      return Number.isFinite(saved) && saved > 0 ? saved : null;
    } catch {
      return null;
    }
  });
  const [tripData, setTripData] = useState(null);
  const [tripLoadError, setTripLoadError] = useState('');
  const tripRequest = useRef(0);
  const tripSelection = useRef(null);
  tripSelection.current = { userId, activeTripId };
  const trips = tripDirectory && tripDirectory.userId === userId ? tripDirectory.trips : [];
  const selectedTrip = trips.find((trip) => trip.trip_id === activeTripId);
  const selectedData = selectedTrip && tripData?.userId === userId && tripData.tripId === activeTripId ? tripData : null;
  const {
    tripDetail = null,
    itineraries = [],
    proposals = [],
    finances = null,
    paymentSummary = null,
    sagas = [],
    slots = [],
    holds = [],
    groupedOverview = [],
  } = selectedData || {};
  const [notifications, setNotifications] = useState([]);
  const [unreadNotifications, setUnreadNotifications] = useState(0);
  const [chatNavTarget, setChatNavTarget] = useState(null);

  // Track window scroll for smooth frosted-glass navbar blur
  useEffect(() => {
    const handleScroll = () => {
      setIsScrolled(window.scrollY > 8);
    };
    window.addEventListener('scroll', handleScroll, { passive: true });
    return () => window.removeEventListener('scroll', handleScroll);
  }, []);

  const notify = useCallback((type, message, pgDetail = null) => {
    setFeedback({ type, message, pgDetail });
  }, []);

  const clerkSyncInFlightRef = useRef(null);
  const lastAttemptedClerkIdRef = useRef(null);

  useEffect(() => {
    const onAuthExpired = (evt) => {
      clearAuthSession();
      lastAttemptedClerkIdRef.current = null;
      setUser(null);
      setTripDirectory(null);
      setTripData(null);
      setTripLoadError('');
      setActiveTripId(null);
      setNotifications([]);
      setUnreadNotifications(0);
      setClerkSyncStatus('idle');
      setClerkSyncError('');
      setAuthOpen(true);
      notify('error', evt?.detail?.message || 'Your session expired. Please sign in again.');
    };
    window.addEventListener('yatra:auth-expired', onAuthExpired);
    return () => window.removeEventListener('yatra:auth-expired', onAuthExpired);
  }, [notify]);

  const syncClerkSession = useCallback(async ({ force = false } = {}) => {
    if (!hasClerk || !clerkLoaded || !clerkSignedIn || !clerkUser || !getClerkToken) return;
    if (clerkSyncInFlightRef.current === clerkUser.id) return;
    if (!force && lastAttemptedClerkIdRef.current === clerkUser.id) return;

    lastAttemptedClerkIdRef.current = clerkUser.id;
    clerkSyncInFlightRef.current = clerkUser.id;
    setClerkSyncStatus('syncing');
    setClerkSyncError('');
    try {
      let token = await getClerkToken();
      if (!token) {
        await new Promise((resolve) => setTimeout(resolve, 250));
        token = await getClerkToken();
      }
      const synced = await clerkSync(clerkUser, token);
      setUser({ ...synced, clerk_id: clerkUser.id });
      setClerkSyncStatus('synced');
      setClerkSyncError('');
      setAuthOpen(false);
      if (window.location.hash.startsWith('#/')) {
        window.history.replaceState(null, '', `${window.location.pathname}${window.location.search}`);
      }
      notify('success', `Signed in as ${synced.full_name} via Clerk`);
    } catch (err) {
      const msg = err?.message || 'Could not verify Clerk session with Yatra.';
      setClerkSyncStatus('error');
      setClerkSyncError(msg);
      notify('error', msg);
    } finally {
      clerkSyncInFlightRef.current = null;
    }
  }, [hasClerk, clerkLoaded, clerkSignedIn, clerkUser, getClerkToken, notify]);

  // Synchronize authenticated Clerk session with Yatra local & backend profile
  useEffect(() => {
    if (!hasClerk || !clerkLoaded) return;
    if (!clerkSignedIn || !clerkUser) {
      lastAttemptedClerkIdRef.current = null;
      setClerkSyncStatus('idle');
      setClerkSyncError('');
      if (user?.clerk_id) {
        clearAuthSession();
        setUser(null);
        setTripDirectory(null);
        setTripData(null);
        setNotifications([]);
        setUnreadNotifications(0);
      }
      return;
    }
    // Preserve explicit local/Quick Account sign-in when chosen in this browser
    const hasChatToken = Boolean(getChatAuthToken());
    if (user && hasChatToken && !user.clerk_id && getAuthSource() === 'local') {
      return;
    }
    const clerkEmail = clerkUser.primaryEmailAddress?.emailAddress || `${clerkUser.id}@clerk.local`;
    const needsSync =
      !user ||
      !hasChatToken ||
      user.clerk_id !== clerkUser.id ||
      user.email !== clerkEmail;

    if (!needsSync) {
      setClerkSyncStatus('synced');
      setClerkSyncError('');
      return;
    }
    syncClerkSession();
  }, [hasClerk, clerkLoaded, clerkSignedIn, clerkUser, user, syncClerkSession]);

  const handleSignOut = async () => {
    if (clerkSignedIn && clerkSignOut) {
      try {
        await clerkSignOut();
      } catch (err) {
        console.warn('Clerk sign out:', err);
      }
    }
    clearAuthSession();
    lastAttemptedClerkIdRef.current = null;
    setUser(null);
    setTripDirectory(null);
    setTripData(null);
    setTripLoadError('');
    setActiveTripId(null);
    setClerkSyncStatus('idle');
    setClerkSyncError('');
    setNotifications([]);
    setUnreadNotifications(0);
    notify('success', 'Signed out successfully.');
  };


  const refreshAll = useCallback(async (targetTripId) => {
    if (!userId || tripSelection.current.userId !== userId) return;
    const requestedTripId = targetTripId ?? tripSelection.current.activeTripId;
    const request = ++tripRequest.current;
    setTripLoadError('');
    try {
      const tripsData = await apiRequest('/api/trips');
      if (request !== tripRequest.current) return;
      setTripDirectory({ userId, trips: tripsData });
      const preferred = requestedTripId ? Number(requestedTripId) : null;
      const selected = tripsData.find((trip) => Number(trip.trip_id) === preferred) || tripsData[0];
      const tripId = selected?.trip_id || null;
      if (!tripId) {
        if (tripSelection.current.activeTripId !== null) setActiveTripId(null);
        setTripData(null);
        try {
          localStorage.removeItem('yatra_active_trip_id');
        } catch {
          // ignore storage errors
        }
        return;
      }
      if (tripId !== tripSelection.current.activeTripId) {
        setActiveTripId(tripId);
        return;
      }

      const [detail, plans, votes, expenses, payments, bookings, ticketSlots, reservations, overview] = await Promise.all([
        apiRequest(`/api/trips/${tripId}`),
        apiRequest(`/api/itineraries/trip/${tripId}`),
        apiRequest(`/api/voting/trip/${tripId}`),
        apiRequest(`/api/expenses/trip/${tripId}`),
        apiRequest(`/api/payments/trip/${tripId}`),
        apiRequest(`/api/saga/trip/${tripId}`),
        apiRequest(`/api/inventory/trip/${tripId}/slots`),
        apiRequest(`/api/inventory/holds?trip_id=${tripId}`),
        apiRequest('/api/trips/grouped-overview').catch(() => []),
      ]);
      if (request !== tripRequest.current) return;
      setTripData({
        userId,
        tripId,
        tripDetail: detail,
        itineraries: plans,
        proposals: votes,
        finances: expenses,
        paymentSummary: payments,
        sagas: bookings,
        slots: ticketSlots,
        holds: reservations,
        groupedOverview: Array.isArray(overview) ? overview : [],
      });
    } catch (err) {
      if (request === tripRequest.current) setTripLoadError(err.message);
    }
  }, [userId]);

  useEffect(() => {
    if (activeTripId) {
      try {
        localStorage.setItem('yatra_active_trip_id', String(activeTripId));
      } catch {
        // ignore storage failures
      }
    }
    refreshAll(activeTripId);
    return () => { tripRequest.current += 1; };
  }, [activeTripId, refreshAll]);

  useEffect(() => {
    setAllUsers([]);
    if (!userId) return;
    let current = true;
    chatApi.listPlatformUsers().then((users) => { if (current) setAllUsers(users); }).catch(() => {});
    return () => { current = false; };
  }, [userId]);

  const handleNotificationStateChange = useCallback((list, unread) => {
    setNotifications(list || []);
    setUnreadNotifications(unread || 0);
  }, []);

  const handleNavigateFromChat = useCallback((tab, targetTripId) => {
    if (targetTripId) {
      setActiveTripId(Number(targetTripId));
    }
    setActiveTab(tab);
  }, []);

  useEffect(() => {
    if (!getChatAuthToken()) return;
    chatApi.listNotifications()
      .then((res) => handleNotificationStateChange(res.notifications, res.unread_count))
      .catch(() => {});
  }, [user, handleNotificationStateChange]);

  return (
    <div className="min-h-screen bg-canvas text-ink flex flex-col font-sans">
      {/* Modern Clean Navbar (with subtle blur on scroll) */}
      <header
        className={`sticky top-0 z-40 h-16 transition-all duration-200 ${
          isScrolled
            ? 'bg-white/90 backdrop-blur-md shadow-xs border-b border-hairline'
            : 'bg-white border-b border-hairline'
        }`}
      >
        <div className="max-w-[1280px] mx-auto h-full px-6 flex items-center justify-between gap-4">
          <div className="flex items-center gap-6">
            {/* Simple Travel Logo */}
            <div className="flex items-center gap-2.5 cursor-pointer group" onClick={() => setActiveTab('chat')}>
              <div className="group-hover:scale-105 transition-transform">
                <YatraLogo />
              </div>
              <div className="flex items-baseline gap-2">
                <span className="text-xl font-bold tracking-tight text-black">Yatra</span>
                <span className="hidden sm:inline-block text-[11px] font-mono uppercase tracking-wider text-black/45">
                  Group Travel
                </span>
              </div>
            </div>

            {/* Trip Selector Dropdown */}
            <select
              aria-label="Active Trip"
              className="text-xs bg-surface-soft hover:bg-hairline border border-hairline rounded-pill px-3.5 py-1.5 font-semibold text-black focus:outline-none focus:ring-1 focus:ring-black max-w-[200px] sm:max-w-[320px] truncate transition-colors"
              value={selectedTrip?.trip_id || ''}
              onChange={(e) => setActiveTripId(Number(e.target.value))}
              disabled={!trips.length}
            >
              {trips.length === 0 ? (
                <option value="">{userId ? 'No trips yet' : 'My trips'}</option>
              ) : (
                trips.map((t) => (
                  <option key={t.trip_id} value={t.trip_id}>
                    {t.title}
                  </option>
                ))
              )}
            </select>
          </div>

          <div className="flex items-center gap-3">
            {/* Refresh Button */}
            <button
              onClick={() => refreshAll(activeTripId)}
              title="Refresh Data"
              className="w-9 h-9 rounded-full bg-surface-soft hover:bg-hairline text-black/70 flex items-center justify-center transition-colors shadow-2xs"
            >
              <RefreshCw className="w-3.5 h-3.5" />
            </button>

            <NotificationPopover
              notifications={notifications}
              unreadCount={unreadNotifications}
              onRefresh={async () => {
                if (!getChatAuthToken()) return;
                try {
                  const res = await chatApi.listNotifications();
                  setNotifications(res.notifications || []);
                  setUnreadNotifications(res.unread_count || 0);
                } catch {
                  // ignore silently
                }
              }}
              onSelectNotification={(n) => {
                setActiveTab('chat');
                setChatNavTarget({
                  conversationId: n.conversation_id,
                  messageId: n.message_id,
                  taskId: n.task_id,
                  ts: Date.now(),
                });
              }}
            />

            {/* User Profile / Auth Button */}
            {user ? (
              <div className="flex items-center gap-2">
                <div className="relative">
                  <button
                    onClick={() => setProfileOpen(!profileOpen)}
                    className="flex items-center gap-2 text-xs font-semibold px-3 py-1.5 rounded-pill bg-surface-soft hover:bg-hairline text-black border border-hairline transition-colors cursor-pointer"
                  >
                    {user.avatar_url ? (
                      <img
                        src={user.avatar_url}
                        alt={user.full_name}
                        className="w-5 h-5 rounded-full object-cover border border-hairline"
                      />
                    ) : (
                      <div className="w-5 h-5 rounded-full bg-sky-100 border border-sky-300 text-sky-900 flex items-center justify-center text-[10px] font-bold">
                        {user.full_name?.charAt(0) || 'U'}
                      </div>
                    )}
                    <span className="max-w-[120px] truncate">{user.full_name}</span>
                    <ChevronDown className="w-3 h-3 text-black/40" />
                  </button>
                  {profileOpen && (
                    <div className="absolute right-0 mt-1 w-52 bg-white border border-hairline rounded-xl shadow-lg p-2 z-50 animate-in fade-in duration-100">
                      <div className="px-2 py-1.5 border-b border-hairline mb-1">
                        <div className="flex items-center justify-between mb-0.5">
                          <span className="text-xs font-bold text-black block truncate">{user.full_name}</span>
                          {clerkSignedIn && (
                            <span className="text-[9px] font-mono uppercase bg-emerald-50 text-emerald-800 px-1.5 py-0.5 rounded-sm border border-emerald-200">
                              Clerk
                            </span>
                          )}
                        </div>
                        <span className="text-[11px] text-black/50 block truncate">{user.email}</span>
                      </div>
                      <button
                        onClick={() => {
                          setProfileOpen(false);
                          handleSignOut();
                        }}
                        className="w-full text-left px-2.5 py-1.5 text-xs rounded-lg text-rose-600 hover:bg-rose-50 flex items-center gap-1.5 font-medium transition-colors cursor-pointer"
                      >
                        <LogOut className="w-3.5 h-3.5" /> Sign out
                      </button>
                    </div>
                  )}
                </div>

                {/* Native Clerk UserButton when Clerk session is active */}
                {clerkSignedIn && (
                  <div className="flex items-center">
                    <UserButton afterSignOutUrl="/" />
                  </div>
                )}
              </div>
            ) : (
              <button
                onClick={() => setAuthOpen(true)}
                className="btn-primary text-xs py-2 px-5 flex items-center gap-1.5"
              >
                <User className="w-3.5 h-3.5" />
                <span>Sign in</span>
              </button>
            )}
          </div>
        </div>
      </header>

      {/* Modern Segmented Navigation Tabs */}
      <div className={`${activeTab === 'chat' ? 'max-w-[1440px]' : 'max-w-[1280px]'} mx-auto w-full px-4 sm:px-6 pt-3 pb-1`}>
        <div className="flex items-center gap-1.5 overflow-x-auto no-scrollbar border-b border-hairline pb-2.5">
          {WORKSPACE_TABS.map((t) => {
            const Icon = t.icon;
            const isActive = activeTab === t.id;
            return (
              <button
                key={t.id}
                onClick={() => setActiveTab(t.id)}
                className={`whitespace-nowrap px-4 py-2 text-xs font-semibold rounded-pill flex items-center gap-1.5 transition-all duration-200 ease-out active:scale-95 ${
                  isActive
                    ? 'bg-white text-black border border-hairline font-semibold shadow-xs scale-[1.02]'
                    : 'text-black/60 hover:text-black hover:bg-surface-soft border border-transparent'
                }`}
              >
                <Icon className={`w-3.5 h-3.5 transition-transform duration-200 ${isActive ? 'scale-110 text-black' : 'text-black/40'}`} />
                <span>{t.label}</span>
              </button>
            );
          })}
        </div>
      </div>

      {/* Main Content Area */}
      <main className={`${activeTab === 'chat' ? 'max-w-[1440px] pb-4' : 'max-w-[1280px] pb-16'} mx-auto w-full px-4 sm:px-6 flex-1 space-y-4`}>
        <div key={activeTab === 'chat' ? activeTab : `${activeTab}:${userId || ''}:${activeTripId || ''}`} className="animate-tab-shift space-y-6">
          {activeTab !== 'chat' && selectedTrip && (
            <div className="rounded-xl border border-hairline bg-white px-4 py-3 text-sm">
              <span className="text-black/60">Current trip</span>{' '}
              <strong>{selectedTrip.title}</strong>
              {selectedTrip.start_date && <span className="ml-3 text-xs text-black/60">{selectedTrip.start_date} – {selectedTrip.end_date}</span>}
            </div>
          )}
          {activeTab !== 'chat' && !userId && (
            <div className="editorial-card space-y-3">
              <p>Sign in to see your trips.</p>
              <button type="button" className="btn-primary" onClick={() => setAuthOpen(true)}>Sign in</button>
            </div>
          )}
          {userId && activeTab !== 'chat' && tripLoadError && (
            <div role="alert" className="editorial-card text-sm">Could not load trip data. {tripLoadError}</div>
          )}
          {userId && activeTab !== 'chat' && activeTab !== 'trips' && !selectedData && !tripLoadError && (
            <div className="editorial-card space-y-3">
              <p>{selectedTrip || !tripDirectory ? 'Loading your trip…' : 'You are not part of a trip yet.'}</p>
              {tripDirectory && !trips.length && <button type="button" className="btn-primary" onClick={() => setActiveTab('trips')}>Open Trips</button>}
            </div>
          )}
          {activeTab === 'chat' && (
            <TripChatHub
              key={user?.user_id || 'signed-out'}
              activeTripId={activeTripId}
              setActiveTripId={setActiveTripId}
              trips={trips}
              tripDetail={tripDetail}
              itineraries={itineraries}
              proposals={proposals}
              slots={slots}
              finances={finances}
              currentUser={user}
              onOpenAuth={() => setAuthOpen(true)}
              onNavigateTab={handleNavigateFromChat}
              onRefresh={refreshAll}
              notify={notify}
              externalNavTarget={chatNavTarget}
              onNotificationStateChange={handleNotificationStateChange}
            />
          )}
          {selectedData && activeTab === 'itinerary' && (
            <PlannerSection
              activeTripId={activeTripId}
              tripDetail={tripDetail}
              trips={trips}
              groupedOverview={groupedOverview}
              itineraries={itineraries}
              slots={slots}
              onSelectTrip={setActiveTripId}
              onRefresh={refreshAll}
              notify={notify}
            />
          )}
          {selectedData && activeTab === 'radar' && (
            <LiveRadarSection
              activeTripId={activeTripId}
              tripDetail={tripDetail}
              trips={trips}
              groupedOverview={groupedOverview}
              itineraries={itineraries}
              currentUser={user}
              onSelectTrip={setActiveTripId}
              onRefresh={refreshAll}
              notify={notify}
            />
          )}
          {selectedData && activeTab === 'tickets' && (
            <OperatorSection
              activeTripId={activeTripId}
              tripDetail={tripDetail}
              trips={trips}
              itineraries={itineraries}
              groupedOverview={groupedOverview}
              slots={slots}
              holds={holds}
              memberCount={tripDetail?.members?.length || 1}
              onOpenBookings={() => setActiveTab('payments')}
              onSelectTrip={setActiveTripId}
              onRefresh={refreshAll}
              notify={notify}
            />
          )}
          {selectedData && activeTab === 'expenses' && (
            <ExpensesSection
              activeTripId={activeTripId}
              tripDetail={tripDetail}
              trips={trips}
              groupedOverview={groupedOverview}
              finances={finances}
              onSelectTrip={setActiveTripId}
              onRefresh={refreshAll}
              notify={notify}
            />
          )}
          {selectedData && activeTab === 'voting' && (
            <VotingSection
              activeTripId={activeTripId}
              tripDetail={tripDetail}
              trips={trips}
              groupedOverview={groupedOverview}
              proposals={proposals}
              itineraries={itineraries}
              currentUser={user}
              onSelectTrip={setActiveTripId}
              onRefresh={refreshAll}
              notify={notify}
            />
          )}
          {selectedData && activeTab === 'payments' && (
            <SagaSection
              activeTripId={activeTripId}
              tripDetail={tripDetail}
              trips={trips}
              groupedOverview={groupedOverview}
              itineraries={itineraries}
              sagas={sagas}
              paymentSummary={paymentSummary}
              currentUser={user}
              onSelectTrip={setActiveTripId}
              onRefresh={refreshAll}
              notify={notify}
            />
          )}
          {userId && activeTab === 'trips' && (
            <TripsSection
              trips={trips}
              activeTripId={activeTripId}
              setActiveTripId={setActiveTripId}
              tripDetail={tripDetail}
              allUsers={allUsers}
              currentUser={user}
              onNavigateTab={(tab) => setActiveTab(tab)}
              onRefresh={refreshAll}
              notify={notify}
            />
          )}
        </div>
      </main>

      <footer className="border-t border-hairline bg-canvas py-5 px-6 mt-auto">
        <div className="max-w-[1280px] mx-auto flex items-center justify-between text-xs text-ink/50">
          <div className="flex items-center gap-2">
            <YatraLogo size="sm" />
            <span className="font-bold text-ink">Yatra</span>
          </div>
          <span>Plan trips together</span>
        </div>
      </footer>

      <AuthModal
        open={authOpen}
        onClose={() => setAuthOpen(false)}
        hasClerk={hasClerk}
        isYatraSynced={Boolean(user && getChatAuthToken() && (!clerkUser || user.clerk_id === clerkUser.id))}
        clerkSyncStatus={clerkSyncStatus}
        clerkSyncError={clerkSyncError}
        onRetryClerkSync={() => syncClerkSession({ force: true })}
        onAuthSuccess={(u) => {
          setTripDirectory(null);
          setTripData(null);
          setTripLoadError('');
          setActiveTripId(null);
          setUser(u);
          notify('success', `Signed in as ${u.full_name}`);
        }}
      />
      <ConstraintBanner feedback={feedback} onClose={() => setFeedback(null)} />
    </div>
  );
}

function AppWithClerk(props) {
  const { isLoaded, isSignedIn, user } = useUser();
  const { signOut } = useClerk();
  const { getToken } = useAuth();
  return <AppCore {...props} clerkState={{ isLoaded, isSignedIn, user, signOut, getToken }} />;
}

export default function App({ hasClerk = true }) {
  return hasClerk ? (
    <AppWithClerk hasClerk />
  ) : (
    <AppCore
      hasClerk={false}
      clerkState={{ isLoaded: false, isSignedIn: false, user: null, signOut: null }}
    />
  );
}
