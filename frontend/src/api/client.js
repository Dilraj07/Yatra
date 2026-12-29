/** Calls to the Yatra backend, and the signed-in session kept in this browser. */

export const API_BASE = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/+$/, '');

/** One-click demo accounts: on in local development and the local Docker demo, off on a public site. */
export const SHOW_QUICK_LOGIN = import.meta.env.DEV || import.meta.env.VITE_SHOW_QUICK_LOGIN === 'true';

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

/** Turn a validation error from the server into one readable sentence. */
function validationMessage(detail) {
  const first = detail[0] || {};
  const field = (first.loc || []).filter((part) => part !== 'body').join(' ').replace(/_/g, ' ');
  return `${field ? `${field.charAt(0).toUpperCase()}${field.slice(1)}: ` : ''}${first.msg || 'Please check what you entered.'}`;
}

export async function apiRequest(path, options = {}) {
  const token = getToken();
  const headers = {
    'Content-Type': 'application/json',
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...(options.headers || {}),
  };

  let res;
  try {
    res = await fetch(`${API_BASE}${path}`, { ...options, headers });
  } catch {
    throw new Error('Cannot reach the Yatra server. Check that it is running, then try again.');
  }
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = null;
  }
  if (res.ok) return data;

  const detail = data?.detail;
  const message =
    (typeof detail === 'string' && detail) ||
    (Array.isArray(detail) && validationMessage(detail)) ||
    detail?.message ||
    (res.status >= 500 ? 'The Yatra server had a problem. Please try again.' : `Request failed (${res.status}).`);
  if (res.status === 401 && !path.startsWith('/api/auth/')) notifyAuthExpired(message);
  const err = new Error(message);
  err.status = res.status;
  err.pgDetail = detail && typeof detail === 'object' && !Array.isArray(detail) ? detail : null;
  throw err;
}
