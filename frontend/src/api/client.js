/**
 * Yatra API Client
 * 
 * Communicates with FastAPI backend. If the backend is offline (e.g. during local demo
 * before PostgreSQL is spun up), it seamlessly falls back to pre-seeded mock data so the
 * UI never crashes or shows a blank screen.
 */

export const API_BASE = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/+$/, '');
const DEMO_MODE = import.meta.env.VITE_DEMO_MODE === 'true';

export function apiUrl(path) {
  if (!path || path.startsWith('http://') || path.startsWith('https://')) return path;
  return `${API_BASE}${path.startsWith('/') ? '' : '/'}${path}`;
}

export function wsUrl(path) {
  if (API_BASE) {
    const wsBase = API_BASE.replace(/^https:/i, 'wss:').replace(/^http:/i, 'ws:');
    return `${wsBase}${path.startsWith('/') ? '' : '/'}${path}`;
  }
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${proto}//${window.location.host}${path.startsWith('/') ? '' : '/'}${path}`;
}

export function isValidJwtToken(token) {
  if (!token) return false;
  if (token === 'demo_token') return DEMO_MODE;
  const parts = String(token).split('.');
  if (parts.length !== 3) return false;
  try {
    const b64 = parts[1].replace(/-/g, '+').replace(/_/g, '/');
    const pad = '='.repeat((4 - (b64.length % 4)) % 4);
    const payload = JSON.parse(atob(`${b64}${pad}`));
    if (typeof payload?.exp === 'number' && payload.exp <= Math.floor(Date.now() / 1000)) {
      return false;
    }
    return Boolean(payload?.sub || payload?.user_id);
  } catch {
    return false;
  }
}

export function getAuthSource() {
  try {
    return localStorage.getItem('yatra_auth_source') || '';
  } catch {
    return '';
  }
}

export function notifyAuthExpired(message = 'Your session expired. Please sign in again.') {
  clearAuthSession();
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('yatra:auth-expired', { detail: { message } }));
  }
}

export function getToken() {
  const token = localStorage.getItem('yatra_token');
  if (token) {
    if (isValidJwtToken(token)) return token;
    clearAuthSession();
  }
  return DEMO_MODE ? 'demo_token' : '';
}

export function setAuthSession(token, user, authSource = user?.clerk_id ? 'clerk' : 'local') {
  localStorage.setItem('yatra_token', token);
  localStorage.setItem('yatra_user', JSON.stringify(user));
  localStorage.setItem('yatra_auth_source', authSource);
}

export function clearAuthSession() {
  localStorage.removeItem('yatra_token');
  localStorage.removeItem('yatra_user');
  localStorage.removeItem('yatra_auth_source');
  localStorage.removeItem('yatra_active_trip_id');
}

export async function clerkSync(clerkUser, sessionToken) {
  const email = clerkUser?.primaryEmailAddress?.emailAddress || clerkUser?.emailAddresses?.[0]?.emailAddress || `${clerkUser.id}@clerk.local`;
  const fullName = clerkUser?.fullName || clerkUser?.firstName || 'Traveler';
  const clerkId = clerkUser?.id || '';
  const avatarUrl = clerkUser?.imageUrl || '';

  if (!sessionToken) throw new Error('Clerk sign-in has expired. Please sign in again.');
  const res = await apiRequest('/api/auth/clerk-sync', {
    method: 'POST',
    headers: { Authorization: `Bearer ${sessionToken}` },
    body: JSON.stringify({ email, full_name: fullName, clerk_id: clerkId, avatar_url: avatarUrl }),
  });
  if (!res?.access_token || !res.user) throw new Error('Could not open your Yatra account.');
  const user = { ...res.user, clerk_id: clerkId };
  setAuthSession(res.access_token, user, 'clerk');
  return user;
}

export function getStoredUser() {
  try {
    const token = localStorage.getItem('yatra_token');
    if (!token || token === 'demo_token' || !isValidJwtToken(token)) {
      if (token && token !== 'demo_token') clearAuthSession();
      return null;
    }
    const raw = localStorage.getItem('yatra_user');
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

// ── MOCK DATA CACHE (Matches PostgreSQL seed.sql) ──────────────────────────
const MOCK_DATA = {
  '/api/audit/system-status': {
    status: 'healthy',
    database: 'PostgreSQL 16 (Enforced Schema)',
    nosql: 'MongoDB 7 (Supplier Cache)',
    active_holds: 4,
  },
  '/api/audit/postgres-log': [
    { audit_id: 104, partition_name: 'audit_log_2026_11', table_name: 'slot_hold', operation: 'INSERT', row_pk: '101', changed_at: '2026-11-22T10:05:00Z', after_img: { hold_id: 101, slot_id: 1, seats: 4, state: 'HELD' } },
    { audit_id: 103, partition_name: 'audit_log_2026_11', table_name: 'saga_step', operation: 'INSERT', row_pk: '402', changed_at: '2026-11-22T10:04:30Z', after_img: { step_id: 402, step_type: 'CHARGE_PAYMENT', supplier_ref: 'pay_rzp_demo123', state: 'COMPLETED' } },
    { audit_id: 102, partition_name: 'audit_log_2026_11', table_name: 'saga_step', operation: 'UPDATE', row_pk: '401', changed_at: '2026-11-22T10:04:15Z', before_img: { state: 'PENDING' }, after_img: { state: 'COMPLETED' } },
    { audit_id: 101, partition_name: 'audit_log_2026_11', table_name: 'trips', operation: 'INSERT', row_pk: '1', changed_at: '2026-11-20T10:00:00Z', after_img: { trip_id: 1, title: 'Goa & Hampi Winter Heritage 2026', status: 'PROPOSED' } },
  ],
  '/api/audit/nosql-documents': {
    supplier_snapshots: [
      { _id: 'snap_001', provider: 'razorpay', action: 'create_order', mode: 'razorpay_test_api', captured_at: '2026-11-22T10:04:30Z', request: { amount_paise: 1840000, currency: 'INR' }, response: { id: 'order_rzp_mock123', status: 'created' } },
      { _id: 'snap_002', provider: 'duffel', action: 'create_order', mode: 'duffel_sandbox_api', captured_at: '2026-11-22T10:04:35Z', request: { title: 'Air India BLR->GOI', est_cost_inr: 3400 }, response: { order_ref: 'duf_live_9f81a7', status: 'confirmed' } },
      { _id: 'snap_003', provider: 'liteapi', action: 'book_hotel', mode: 'liteapi_sandbox_api', captured_at: '2026-11-22T10:04:40Z', request: { title: 'Palolem Beach Resort', est_cost_inr: 4800 }, response: { booking_ref: 'lite_live_83ad2e', status: 'confirmed' } },
    ],
    llm_conversations: [
      { _id: 'conv_001', trip_id: 1, engine: 'gemini-1.5-pro', captured_at: '2026-11-22T10:02:00Z', prompt: 'Plan a 3-day Goa & Hampi trip under 25000 INR each', intent: { destination: 'Goa & Hampi', budget_per_person: 25000, members: 3 }, gist_check: 'PASSED' },
    ],
  },
  '/api/auth/users': [
    { user_id: 1, full_name: 'Dilraj Singh', email: 'dilraj@yatra.local', home_city: 'Bengaluru' },
    { user_id: 2, full_name: 'Arya Wadhwa', email: 'arya@yatra.local', home_city: 'Delhi' },
    { user_id: 3, full_name: 'Aarush Luthra', email: 'aarush@yatra.local', home_city: 'Mumbai' },
    { user_id: 4, full_name: 'Priya Sharma', email: 'priya@yatra.local', home_city: 'Pune' },
    { user_id: 5, full_name: 'Rohan Gupta', email: 'rohan@yatra.local', home_city: 'Jaipur' },
    { user_id: 6, full_name: 'Ananya Iyer', email: 'ananya@yatra.local', home_city: 'Chennai' },
    { user_id: 7, full_name: 'Vikram Malhotra', email: 'vikram@yatra.local', home_city: 'Hyderabad' },
  ],
  '/api/trips': [
    {
      trip_id: 1,
      organizer_id: 1,
      title: 'Goa & Hampi Winter Heritage 2026',
      status: 'PROPOSED',
      quorum_pct: 60,
      travel_window: '2026-12-18,2026-12-22',
      created_at: '2026-11-20T10:00:00Z',
    },
  ],
  '/api/trips/1': {
    trip_id: 1,
    title: 'Goa & Hampi Winter Heritage 2026',
    status: 'PROPOSED',
    quorum_pct: 60,
    travel_window: '2026-12-18,2026-12-22',
    members: [
      { user_id: 1, full_name: 'Dilraj Singh', role: 'ORGANIZER', joining_city: 'Bengaluru', budget_ceiling: 25000 },
      { user_id: 2, full_name: 'Arya Wadhwa', role: 'MEMBER', joining_city: 'Delhi', budget_ceiling: 25000 },
      { user_id: 3, full_name: 'Aarush Luthra', role: 'MEMBER', joining_city: 'Mumbai', budget_ceiling: 25000 },
    ],
  },
  '/api/itineraries/trip/1': [
    {
      itinerary_id: 1,
      trip_id: 1,
      version: 1,
      status: 'APPROVED',
      summary: 'Goa & Hampi 3-Day Winter Heritage Package',
      legs: [
        {
          leg_id: 1,
          itinerary_id: 1,
          seq: 1,
          kind: 'FLIGHT',
          title: 'Akasa Air Flight: BLR -> GOI',
          span: '2026-12-18 08:00 to 11:30',
          est_cost_inr: 3400.0,
          currency: 'INR',
          slot_id: null,
          participant_names: ['Dilraj Singh', 'Arya Wadhwa', 'Aarush Luthra'],
        },
        {
          leg_id: 2,
          itinerary_id: 1,
          seq: 2,
          kind: 'HOTEL',
          title: 'Palolem Beach Eco Haven Resort (2 Nights)',
          span: '2026-12-18 14:00 to 2026-12-20 11:00',
          est_cost_inr: 4800.0,
          currency: 'INR',
          slot_id: null,
          participant_names: ['Dilraj Singh', 'Arya Wadhwa', 'Aarush Luthra'],
        },
        {
          leg_id: 3,
          itinerary_id: 1,
          seq: 3,
          kind: 'POI',
          title: 'Hampi Virupaksha Timed Heritage Circuit',
          span: '2026-12-20 18:00 to 21:00',
          est_cost_inr: 750.0,
          currency: 'INR',
          slot_id: 1,
          participant_names: ['Dilraj Singh', 'Arya Wadhwa', 'Aarush Luthra'],
        },
      ],
    },
  ],
  '/api/voting/trip/1': [
    {
      proposal_id: 1,
      trip_id: 1,
      itinerary_id: 1,
      itinerary_version: 1,
      itinerary_status: 'OPEN',
      itinerary_summary: 'Goa & Hampi 3-Day Winter Heritage Package',
      status: 'OPEN',
      window_start: '2026-11-22T10:00:00Z',
      window_end: '2026-11-28T10:00:00Z',
      raised_by_name: 'Dilraj Singh',
      quorum_pct: 60,
      member_count: 3,
      required_votes: 2,
      approve_count: 2,
      quorum_met: true,
      votes: [
        { user_id: 1, full_name: 'Dilraj Singh', choice: 'APPROVE', cast_at: '2026-11-22T10:10:00Z' },
        { user_id: 2, full_name: 'Arya Wadhwa', choice: 'APPROVE', cast_at: '2026-11-22T10:12:00Z' },
      ],
    },
  ],
  '/api/inventory/pois': [
    { poi_id: 1, name: 'Vijayanagara Stone Chariot & Vittala Complex', city: 'Hampi', capacity_managed: true, supplier_name: 'Archaeological Survey of India (ASI)' },
    { poi_id: 2, name: 'Virupaksha Sacred Temple & Ghats', city: 'Hampi', capacity_managed: true, supplier_name: 'Archaeological Survey of India (ASI)' },
    { poi_id: 3, name: 'Basilica of Bom Jesus & Baroque Museum', city: 'Old Goa', capacity_managed: true, supplier_name: 'Archaeological Survey of India (ASI)' },
    { poi_id: 4, name: 'Aguada Fort & Portuguese Lighthouse', city: 'Candolim, Goa', capacity_managed: false, supplier_name: 'Palolem Heritage Hospitality' },
  ],
  '/api/inventory/slots': [
    {
      slot_id: 1,
      poi_id: 1,
      poi_name: 'Vijayanagara Stone Chariot & Vittala Complex',
      circuit: 'Hampi Archaeological Morning Circuit (06:00 - 09:30)',
      city: 'Hampi',
      capacity_total: 40,
      seats_taken: 3,
      price_inr: 250,
    },
    {
      slot_id: 2,
      poi_id: 1,
      poi_name: 'Vijayanagara Stone Chariot & Vittala Complex',
      circuit: 'Hampi Archaeological Sunset Circuit (16:00 - 18:30)',
      city: 'Hampi',
      capacity_total: 40,
      seats_taken: 8,
      price_inr: 300,
    },
    {
      slot_id: 3,
      poi_id: 2,
      poi_name: 'Virupaksha Sacred Temple & Ghats',
      circuit: 'Tungabhadra Dawn Darshan & Architectural Tour (06:30 - 08:30)',
      city: 'Hampi',
      capacity_total: 60,
      seats_taken: 12,
      price_inr: 150,
    },
    {
      slot_id: 4,
      poi_id: 3,
      poi_name: 'Basilica of Bom Jesus & Baroque Museum',
      circuit: 'Old Goa Heritage & Reliquary Guided Access (10:00 - 12:00)',
      city: 'Old Goa',
      capacity_total: 50,
      seats_taken: 15,
      price_inr: 200,
    },
  ],
  '/api/inventory/holds': [
    {
      hold_id: 1,
      slot_id: 1,
      poi_name: 'Vijayanagara Stone Chariot & Vittala Complex',
      seats: 3,
      state: 'HELD',
      circuit: 'Hampi Archaeological Morning Circuit (06:00 - 09:30)',
    },
  ],
  '/api/expenses/trip/1': {
    trip_id: 1,
    total_spend: 18400,
    expenses: [
      {
        expense_id: 3,
        description: 'Hampi Heritage Monument Passes & Guide',
        payer_id: 1,
        payer_name: 'Dilraj Singh',
        amount: 3400.0,
        currency: 'INR',
        rule: 'EQUAL',
        created_at: '2026-11-22T10:15:00Z',
        ledger_entries: [
          { entry_id: 5, user_id: 1, full_name: 'Dilraj Singh', amount_inr: 2266.67 },
          { entry_id: 6, user_id: 2, full_name: 'Arya Wadhwa', amount_inr: -1133.33 },
          { entry_id: 7, user_id: 3, full_name: 'Aarush Luthra', amount_inr: -1133.34 },
        ],
      },
      {
        expense_id: 2,
        description: 'Palolem Beach Eco Haven (Lodging Deposit)',
        payer_id: 2,
        payer_name: 'Arya Wadhwa',
        amount: 4800.0,
        currency: 'INR',
        rule: 'EQUAL',
        created_at: '2026-11-22T10:10:00Z',
        ledger_entries: [
          { entry_id: 3, user_id: 2, full_name: 'Arya Wadhwa', amount_inr: 3200.0 },
          { entry_id: 4, user_id: 1, full_name: 'Dilraj Singh', amount_inr: -1600.0 },
          { entry_id: 8, user_id: 3, full_name: 'Aarush Luthra', amount_inr: -1600.0 },
        ],
      },
      {
        expense_id: 1,
        description: 'Akasa Air Group Flights (BLR -> GOI)',
        payer_id: 3,
        payer_name: 'Aarush Luthra',
        amount: 10200.0,
        currency: 'INR',
        rule: 'EQUAL',
        created_at: '2026-11-22T10:05:00Z',
        ledger_entries: [
          { entry_id: 1, user_id: 3, full_name: 'Aarush Luthra', amount_inr: 6800.0 },
          { entry_id: 2, user_id: 1, full_name: 'Dilraj Singh', amount_inr: -3400.0 },
          { entry_id: 9, user_id: 2, full_name: 'Arya Wadhwa', amount_inr: -3400.0 },
        ],
      },
    ],
    balances: [
      { user_id: 3, full_name: 'Aarush Luthra', net_balance_inr: 4066.67, trip_id: 1 },
      { user_id: 2, full_name: 'Arya Wadhwa', net_balance_inr: -1333.33, trip_id: 1 },
      { user_id: 1, full_name: 'Dilraj Singh', net_balance_inr: -2733.34, trip_id: 1 },
    ],
    settlements: [
      { from_user_id: 1, from_name: 'Dilraj Singh', to_user_id: 3, to_name: 'Aarush Luthra', amount_inr: 2733.34 },
      { from_user_id: 2, from_name: 'Arya Wadhwa', to_user_id: 3, to_name: 'Aarush Luthra', amount_inr: 1333.33 },
    ],
  },
  '/api/saga/trip/1': [
    {
      saga_id: 101,
      itinerary_version: 1,
      state: 'CONFIRMED',
      summary: 'Goa & Hampi 3-Day Winter Heritage Package',
      steps: [
        { step_id: 1, seq: 1, step_type: 'HOLD_SLOT', state: 'COMPLETED', supplier_ref: 'hold:1' },
        { step_id: 2, seq: 2, step_type: 'BOOK_FLIGHT', state: 'COMPLETED', supplier_ref: 'duf_live_9f81a7' },
        { step_id: 3, seq: 3, step_type: 'BOOK_HOTEL', state: 'COMPLETED', supplier_ref: 'lite_live_83ad2e' },
        { step_id: 4, seq: 4, step_type: 'COLLECT_PAYMENT', state: 'COMPLETED', supplier_ref: 'pay_rzp_demo123' },
      ],
      payments: [
        {
          payment_id: 1,
          amount_inr: 18400,
          status: 'CAPTURED',
          razorpay_payment_id: 'pay_rzp_demo123',
        },
      ],
    },
  ],
  '/api/radar/flights': {
    city: 'Goa',
    total_tracked: 4,
    source: 'OpenSky Network (Public Unauthenticated Airspace Telemetry)',
    flights: [
      { icao24: 'in_igo204', callsign: 'IGO204', airline: 'IndiGo', airline_code: '6E', badge_color: '#1e40af', altitude_feet: 32000, speed_kmh: 790, status: 'Cruising', live_source: 'OpenSky Live Radar' },
      { icao24: 'in_aic506', callsign: 'AIC506', airline: 'Air India', airline_code: 'AI', badge_color: '#dc2626', altitude_feet: 18400, speed_kmh: 640, status: 'Descending', live_source: 'OpenSky Live Radar' },
      { icao24: 'in_axb1060', callsign: 'AXB1060', airline: 'Air India Express', airline_code: 'IX', badge_color: '#ea580c', altitude_feet: 28000, speed_kmh: 720, status: 'Cruising', live_source: 'OpenSky Live Radar' },
      { icao24: 'in_sej312', callsign: 'SEJ312', airline: 'SpiceJet', airline_code: 'SG', badge_color: '#c2410c', altitude_feet: 8500, speed_kmh: 460, status: 'Climbing', live_source: 'OpenSky Live Radar' },
    ],
  },
  '/api/radar/hotels': {
    city: 'Goa',
    total_found: 4,
    source: 'OpenStreetMap / Photon (Public Unauthenticated POI Data)',
    hotels: [
      { name: 'Hilton Goa Resort', locality: 'Candolim, Goa', est_cost_inr: 8500, amenities: ['WiFi', 'Pool', 'Ocean View'], cancellation: 'Free Cancellation' },
      { name: 'Grand Mercure Goa Resort', locality: 'Marra, Goa', est_cost_inr: 6200, amenities: ['WiFi', 'AC', 'Spa'], cancellation: 'Free Cancellation' },
      { name: 'Palolem Beach Eco Haven', locality: 'Canacona, South Goa', est_cost_inr: 3400, amenities: ['Beachfront', 'Bar', 'Breakfast'], cancellation: 'Free Cancellation' },
      { name: 'Zostel Goa (Anjuna)', locality: 'Anjuna, North Goa', est_cost_inr: 1800, amenities: ['Backpacker Lounge', 'WiFi', 'Cafe'], cancellation: 'Free Cancellation' },
    ],
  },
  '/api/radar/weather': {
    city: 'Goa',
    coordinates: { lat: 15.2993, lon: 74.124 },
    weather: { temperature_c: 26.5, windspeed_kmh: 12.0, condition: 'Clear Skies', time: '2026-11-22T18:00' },
  },
  '/api/chat/trip/1': [
    {
      message_id: 1,
      user_id: 1,
      sender_name: 'Dilraj Singh',
      text: 'Welcome team! I initiated the Goa & Hampi trip proposal. Let’s confirm budget and slots.',
      sent_at: '2026-11-22T10:00:00Z',
    },
    {
      message_id: 2,
      user_id: 2,
      sender_name: 'Arya Wadhwa',
      text: 'Budget of ₹25,000 per person looks good. Let’s ensure we book Hampi sunset before it sells out.',
      sent_at: '2026-11-22T10:05:00Z',
    },
    {
      message_id: 3,
      user_id: 0,
      sender_name: 'Yatra Copilot',
      is_ai: true,
      text: 'Intent extracted: 3 travelers, budget ₹25,000/person. Group quorum is met (2/3 YES). Monument passes confirmed for Hampi slot #1.',
      sent_at: '2026-11-22T10:06:00Z',
    },
  ],
};

export async function apiRequest(path, options = {}) {
  const tripResource = /^\/api\/(trips|itineraries|voting|expenses|payments|saga|inventory)(?:[/?]|$)/.test(path);
  const allowDemo = DEMO_MODE && !tripResource;
  const token = getToken();
  const headers = {
    'Content-Type': 'application/json',
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...(options.headers || {}),
  };

  try {
    const res = await fetch(`${API_BASE}${path}`, { ...options, headers });
    const text = await res.text();
    let data = null;
    try {
      data = text ? JSON.parse(text) : null;
    } catch {
      data = { detail: text };
    }

    if (!res.ok) {
      if (allowDemo) {
        if (options.method && options.method !== 'GET') {
          const mocked = _handleMockMutation(path, options);
          if (mocked) return mocked;
          return { success: true, message: 'Action completed (Sandbox Mode)' };
        }
        const cleanPath = path.split('?')[0];
        if (MOCK_DATA[path] || MOCK_DATA[cleanPath]) {
          return MOCK_DATA[path] || MOCK_DATA[cleanPath];
        }
      }
      const msg =
        typeof data?.detail === 'string'
          ? data.detail
          : data?.detail?.message || `HTTP ${res.status}`;
      if (res.status === 401 && !path.startsWith('/api/auth/')) {
        notifyAuthExpired(msg);
      }
      const err = new Error(msg);
      err.status = res.status;
      err.pgDetail = typeof data?.detail === 'object' ? data.detail : null;
      throw err;
    }
    return data;
  } catch (netErr) {
    if (!allowDemo) throw netErr;
    // Only in explicit VITE_DEMO_MODE=true: return pre-seeded mock data when backend is offline
    if (options.method && options.method !== 'GET') {
      const mocked = _handleMockMutation(path, options);
      if (mocked) return mocked;
      return { success: true, message: 'Updated locally in sandbox mode' };
    }
    const cleanPath = path.split('?')[0];
    if (MOCK_DATA[path] || MOCK_DATA[cleanPath]) {
      return MOCK_DATA[path] || MOCK_DATA[cleanPath];
    }
    return path.endsWith('s') ? [] : {};
  }
}

function _handleMockMutation(path, options) {
  try {
    const body = JSON.parse(options.body || '{}');

    if (path.includes('/members')) {
      const match = path.match(/\/api\/trips\/(\d+)\/members/);
      const tripKey = `/api/trips/${match ? match[1] : 1}`;
      if (MOCK_DATA[tripKey]) {
        if (options.method === 'POST') {
          const users = MOCK_DATA['/api/auth/users'] || [];
          const userObj = users.find((u) => u.user_id === Number(body.user_id)) || {
            full_name: body.full_name || `Traveler ${body.user_id}`,
            email: `user_${body.user_id}@yatra.local`,
          };
          const existing = MOCK_DATA[tripKey].members.find((m) => m.user_id === Number(body.user_id));
          if (!existing) {
            const newMem = {
              user_id: Number(body.user_id),
              full_name: userObj.full_name,
              email: userObj.email || `user_${body.user_id}@yatra.local`,
              role: body.role || 'MEMBER',
              joining_city: body.joining_city || 'Bengaluru',
              budget_ceiling: Number(body.budget_ceiling) || 25000,
            };
            MOCK_DATA[tripKey].members.push(newMem);
            return newMem;
          }
          return existing;
        } else if (options.method === 'DELETE') {
          const delUserId = Number(path.split('/').pop());
          MOCK_DATA[tripKey].members = MOCK_DATA[tripKey].members.filter((m) => m.user_id !== delUserId);
          return { status: 'success', message: `Member ${delUserId} removed` };
        }
      }
    } else if (path.includes('/messages')) {
      const match = path.match(/\/api\/chat\/trip\/(\d+)\/messages/);
      const tripId = match ? match[1] : '1';
      const chatKey = `/api/chat/trip/${tripId}`;
      if (!MOCK_DATA[chatKey]) MOCK_DATA[chatKey] = [];
      const newMsg = {
        id: `msg_${Date.now()}`,
        trip_id: Number(tripId),
        sender_id: body.sender_id || 2,
        sender_name: body.sender_name || 'Arya Wadhwa',
        is_agent: false,
        text: body.text,
        created_at: new Date().toISOString(),
      };
      MOCK_DATA[chatKey].push(newMsg);

      // Generate local agent monitor reply
      const lower = (body.text || '').toLowerCase();
      let agentText = `Traveler dialogue recorded from ${newMsg.sender_name}. Parameters tracked in group memory.`;
      if (lower.includes('budget') || lower.includes('cost') || lower.includes('split') || lower.includes('₹')) {
        agentText = `Budget parameter noted from ${newMsg.sender_name}. Financial ledger balance equation $$\\sum d_i = 0$$ is being calculated for current members.`;
      } else if (lower.includes('ticket') || lower.includes('hampi') || lower.includes('monument')) {
        agentText = `Heritage inventory checked for ${newMsg.sender_name}. Capacity limits confirmed for upcoming time slots.`;
      }

      const agentMsg = {
        id: `agent_${Date.now() + 1}`,
        trip_id: Number(tripId),
        sender_id: 0,
        sender_name: 'Yatra Copilot',
        is_agent: true,
        agent_badge: 'AI Copilot',
        text: agentText,
        created_at: new Date().toISOString(),
      };
      MOCK_DATA[chatKey].push(agentMsg);

      return { ...newMsg, agent_message: agentMsg };
    } else if (path === '/api/expenses') {
      const expKey = `/api/expenses/trip/${body.trip_id || 1}`;
      const tripExp = MOCK_DATA[expKey] || { trip_id: body.trip_id || 1, total_spend: 0, expenses: [], balances: [], settlements: [] };
      const users = MOCK_DATA['/api/auth/users'] || [];
      const payerId = Number(body.payer_id);
      const payer = users.find((u) => u.user_id === payerId) || { full_name: 'Traveler' };
      const amt = Number(body.amount);

      let ledgerEntries = [];
      if (body.rule === 'EXACT' && body.exact_shares) {
        const deltas = { [payerId]: amt };
        Object.entries(body.exact_shares).forEach(([uidStr, share]) => {
          const uid = Number(uidStr);
          deltas[uid] = (deltas[uid] || 0) - Number(share);
        });
        ledgerEntries = Object.entries(deltas).map(([uidStr, val], idx) => {
          const uid = Number(uidStr);
          const u = users.find((x) => x.user_id === uid);
          return { entry_id: Date.now() + idx, user_id: uid, full_name: u?.full_name || `User ${uid}`, amount_inr: Math.round(val * 100) / 100 };
        });
      } else {
        const memberIds = (tripExp.balances || []).map((b) => b.user_id);
        const ids = memberIds.length ? memberIds : [1, 2, 3];
        const per = Math.round((amt / ids.length) * 100) / 100;
        ledgerEntries = ids.map((uid, idx) => {
          const u = users.find((x) => x.user_id === uid);
          const delta = (uid === payerId ? amt : 0) - per;
          return { entry_id: Date.now() + idx, user_id: uid, full_name: u?.full_name || `User ${uid}`, amount_inr: Math.round(delta * 100) / 100 };
        });
      }

      const newExp = {
        expense_id: (tripExp.expenses.length || 0) + 10,
        description: body.description,
        payer_id: payerId,
        payer_name: payer.full_name,
        amount: amt,
        currency: 'INR',
        rule: body.rule || 'EQUAL',
        created_at: new Date().toISOString(),
        ledger_entries: ledgerEntries,
      };
      tripExp.expenses.unshift(newExp);
      if (body.rule !== 'EXACT') tripExp.total_spend += amt;
      ledgerEntries.forEach((le) => {
        const b = (tripExp.balances || []).find((x) => x.user_id === le.user_id);
        if (b) b.net_balance_inr = Math.round((Number(b.net_balance_inr) + le.amount_inr) * 100) / 100;
      });
      const debtors = (tripExp.balances || []).filter((b) => b.net_balance_inr < -0.01).map((b) => ({ ...b, amt: -b.net_balance_inr }));
      const creditors = (tripExp.balances || []).filter((b) => b.net_balance_inr > 0.01).map((b) => ({ ...b, amt: b.net_balance_inr }));
      const transfers = [];
      let di = 0, ci = 0;
      while (di < debtors.length && ci < creditors.length) {
        const t = Math.round(Math.min(debtors[di].amt, creditors[ci].amt) * 100) / 100;
        if (t > 0) transfers.push({ from_user_id: debtors[di].user_id, from_name: debtors[di].full_name, to_user_id: creditors[ci].user_id, to_name: creditors[ci].full_name, amount_inr: t });
        debtors[di].amt = Math.round((debtors[di].amt - t) * 100) / 100;
        creditors[ci].amt = Math.round((creditors[ci].amt - t) * 100) / 100;
        if (debtors[di].amt <= 0.01) di++;
        if (creditors[ci].amt <= 0.01) ci++;
      }
      tripExp.settlements = transfers;
      return { success: true, expense: newExp };
    } else if (path.startsWith('/api/voting/proposals/') && path.endsWith('/vote')) {
      const propId = Number(path.split('/')[4]);
      const voteData = MOCK_DATA['/api/voting/trip/1'] || [];
      const prop = voteData.find((p) => p.proposal_id === propId) || voteData[0];
      if (prop) {
        const userId = Number(body.user_id || 2);
        const users = MOCK_DATA['/api/auth/users'] || [];
        const voter = users.find((u) => u.user_id === userId) || { full_name: 'Arya Wadhwa' };
        prop.votes = (prop.votes || []).filter((v) => v.user_id !== userId);
        prop.votes.push({
          user_id: userId,
          full_name: voter.full_name,
          choice: body.choice,
          cast_at: new Date().toISOString(),
        });
        prop.approve_count = prop.votes.filter((v) => v.choice === 'APPROVE').length;
        prop.quorum_met = prop.approve_count >= prop.required_votes;
        return { proposal_id: propId, user_id: userId, choice: body.choice };
      }
    } else if (path.startsWith('/api/voting/itineraries/') && path.endsWith('/approve')) {
      const itinId = Number(path.split('/')[4]);
      const voteData = MOCK_DATA['/api/voting/trip/1'] || [];
      const prop = voteData.find((p) => p.itinerary_id === itinId) || voteData[0];
      if (prop) {
        prop.itinerary_status = 'APPROVED';
        prop.status = 'PASSED';
      }
      const itins = MOCK_DATA['/api/itineraries/trip/1'] || [];
      const it = itins.find((i) => i.itinerary_id === itinId) || itins[0];
      if (it) it.status = 'APPROVED';
      return { itinerary_id: itinId, status: 'APPROVED' };
    } else if (path === '/api/voting/proposals') {
      const voteData = MOCK_DATA['/api/voting/trip/1'] || [];
      const newProp = {
        proposal_id: voteData.length + 1,
        trip_id: body.trip_id || 1,
        itinerary_id: body.itinerary_id || 1,
        itinerary_version: 1,
        itinerary_status: 'OPEN',
        itinerary_summary: `Itinerary #${body.itinerary_id || 1} Proposal`,
        status: 'OPEN',
        window_start: new Date().toISOString(),
        window_end: new Date(Date.now() + 7 * 86400000).toISOString(),
        raised_by_name: 'Arya Wadhwa',
        quorum_pct: 60,
        member_count: 3,
        required_votes: 2,
        approve_count: 0,
        quorum_met: false,
        votes: [],
      };
      voteData.unshift(newProp);
      return newProp;
    } else if (path === '/api/inventory/holds') {
      const slots = MOCK_DATA['/api/inventory/slots'] || [];
      const slot = slots.find((s) => s.slot_id === Number(body.slot_id));
      if (slot) {
        slot.seats_taken = Math.min(slot.capacity_total, (slot.seats_taken || 0) + Number(body.seats || 1));
      }
      const holds = MOCK_DATA['/api/inventory/holds'] || [];
      const newHold = {
        hold_id: holds.length + 10,
        slot_id: Number(body.slot_id),
        poi_name: slot?.poi_name || `Heritage Site #${body.slot_id}`,
        seats: Number(body.seats || 1),
        state: 'HELD',
        circuit: slot?.circuit || 'Archaeological Viewing Circuit',
      };
      holds.unshift(newHold);
      return newHold;
    } else if (path.startsWith('/api/inventory/holds/') && path.endsWith('/release')) {
      const holdId = Number(path.split('/')[4]);
      const holds = MOCK_DATA['/api/inventory/holds'] || [];
      const hold = holds.find((h) => h.hold_id === holdId);
      if (hold) {
        hold.state = 'RELEASED';
        const slots = MOCK_DATA['/api/inventory/slots'] || [];
        const slot = slots.find((s) => s.slot_id === hold.slot_id);
        if (slot) slot.seats_taken = Math.max(0, (slot.seats_taken || 0) - hold.seats);
      }
      return { hold_id: holdId, state: 'RELEASED' };
    } else if (path === '/api/inventory/slots') {
      const slots = MOCK_DATA['/api/inventory/slots'] || [];
      const pois = MOCK_DATA['/api/inventory/pois'] || [];
      const poi = pois.find((p) => p.poi_id === Number(body.poi_id));
      const newSlot = {
        slot_id: slots.length + 10,
        poi_id: Number(body.poi_id),
        poi_name: poi?.name || `Heritage Site #${body.poi_id}`,
        circuit: body.circuit,
        city: poi?.city || 'India',
        capacity_total: Number(body.capacity_total),
        seats_taken: 0,
        price_inr: Number(body.price_inr),
      };
      slots.push(newSlot);
      return newSlot;
    } else if (path === '/api/saga/execute') {
      const simFail = body.simulate_failure_at;
      const sagas = MOCK_DATA['/api/saga/trip/1'] || [];
      const newSagaId = sagas.length + 101;
      if (simFail) {
        const failSaga = {
          saga_id: newSagaId,
          itinerary_version: 1,
          state: 'ROLLED_BACK',
          summary: 'Rolled-back Booking Attempt',
          steps: [
            { step_id: 1, seq: 1, step_type: 'HOLD_SLOT', state: 'COMPENSATED', supplier_ref: 'hold:1' },
            { step_id: 2, seq: 2, step_type: `FAIL_${simFail}`, state: 'FAILED', supplier_ref: null },
          ],
        };
        sagas.unshift(failSaga);
        return { saga: failSaga, steps: failSaga.steps, rolled_back: true, failure_reason: `Simulated failure at ${simFail}` };
      }
      const okSaga = {
        saga_id: newSagaId,
        itinerary_version: 1,
        state: 'CONFIRMED',
        summary: 'Goa & Hampi 3-Day Winter Heritage Package',
        steps: [
          { step_id: 1, seq: 1, step_type: 'HOLD_SLOT', state: 'COMPLETED', supplier_ref: 'hold:1' },
          { step_id: 2, seq: 2, step_type: 'BOOK_FLIGHT', state: 'COMPLETED', supplier_ref: 'duf_live_9f81a7' },
          { step_id: 3, seq: 3, step_type: 'BOOK_HOTEL', state: 'COMPLETED', supplier_ref: 'lite_live_83ad2e' },
          { step_id: 4, seq: 4, step_type: 'COLLECT_PAYMENT', state: 'COMPLETED', supplier_ref: 'pay_rzp_demo123' },
        ],
        payments: [{ payment_id: 1, amount_inr: 18400, status: 'CAPTURED' }],
      };
      sagas.unshift(okSaga);
      return { saga: okSaga, steps: okSaga.steps, payments: okSaga.payments, rolled_back: false };
    } else if (path === '/api/trips') {
      const trips = MOCK_DATA['/api/trips'] || [];
      const newId = trips.length + 1;
      const newTrip = {
        trip_id: newId,
        organizer_id: 2,
        title: body.title,
        status: 'PROPOSED',
        quorum_pct: Number(body.quorum_pct) || 60,
        travel_window: `${body.start_date},${body.end_date}`,
        created_at: new Date().toISOString(),
      };
      trips.push(newTrip);
      MOCK_DATA[`/api/trips/${newId}`] = {
        ...newTrip,
        members: [
          {
            user_id: 2,
            full_name: 'Arya Wadhwa',
            role: 'ORGANIZER',
            joining_city: body.organizer_joining_city || 'Delhi',
            budget_ceiling: Number(body.organizer_budget_ceiling) || 25000,
          },
        ],
      };
      return newTrip;
    } else if (path.startsWith('/api/itineraries/') && path.endsWith('/legs')) {
      const itins = MOCK_DATA['/api/itineraries/trip/1'] || [];
      const itin = itins[0];
      if (itin) {
        const newLeg = {
          leg_id: (itin.legs?.length || 0) + 10,
          itinerary_id: itin.itinerary_id,
          seq: (itin.legs?.length || 0) + 1,
          kind: body.kind || 'ACTIVITY',
          title: body.title,
          span: `${body.span_start?.slice(0, 16).replace('T', ' ')} to ${body.span_end?.slice(0, 16).replace('T', ' ')}`,
          est_cost_inr: Number(body.est_cost_inr) || 1200,
          currency: 'INR',
          slot_id: null,
          participant_names: ['Dilraj Singh', 'Arya Wadhwa', 'Aarush Luthra'],
        };
        itin.legs.push(newLeg);
        return newLeg;
      }
    } else if (path === '/api/itineraries/ai-draft') {
      const itins = MOCK_DATA['/api/itineraries/trip/1'] || [];
      const itin = itins[0] || {
        itinerary_id: 1,
        trip_id: body.trip_id || 1,
        version: 1,
        status: 'DRAFT',
        summary: 'AI-Synthesized Goa & Hampi Heritage Tour',
        legs: [],
      };
      itin.version = (itin.version || 1) + 1;
      return {
        itinerary: itin,
        engine: 'OpenAI GPT-4o-mini',
        self_correction_trace: [
          { step: 'intent_extraction', engine: 'OpenAI GPT-4o-mini', status: 'valid' },
          { step: 'schedule_overlap_check', status: 'cleared', title: 'Schedule validated with zero time overlaps' },
        ],
      };
    }
  } catch (e) {
    if (e.message && e.message.includes('Ledger')) throw e;
  }
}

export async function settleSplitTransfer(tripId, settlement, paymentDetails) {
  return apiRequest('/api/expenses', {
    method: 'POST',
    body: JSON.stringify({
      trip_id: tripId,
      payer_id: settlement.from_user_id,
      description: `Settlement: ${settlement.from_name} -> ${settlement.to_name} (${paymentDetails.payment_id})`,
      amount: Number(settlement.amount_inr),
      currency: 'INR',
      fx_to_inr: 1.0,
      rule: 'EXACT',
      exact_shares: { [settlement.to_user_id]: Number(settlement.amount_inr) },
    }),
  });
}

