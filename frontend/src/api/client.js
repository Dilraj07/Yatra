/**
 * Yatra API Client
 *
 * Strict single-source-of-truth HTTP client targeting the FastAPI + PostgreSQL backend.
 * Zero mock datasets or silent in-memory fallbacks.
 */

export const API_BASE = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/+$/, '');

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
  return '';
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
  const email =
    clerkUser?.primaryEmailAddress?.emailAddress ||
    clerkUser?.emailAddresses?.[0]?.emailAddress ||
    `${clerkUser.id}@clerk.local`;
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
    if (!token || !isValidJwtToken(token)) {
      if (token) clearAuthSession();
      return null;
    }
    const raw = localStorage.getItem('yatra_user');
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

export async function apiRequest(path, options = {}) {
  const token = getToken();
  const headers = {
    'Content-Type': 'application/json',
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...(options.headers || {}),
  };

  const res = await fetch(`${API_BASE}${path}`, { ...options, headers });
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { detail: text };
  }

  if (!res.ok) {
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
