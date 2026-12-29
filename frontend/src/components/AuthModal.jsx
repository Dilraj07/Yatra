import React, { useState } from 'react';
import { X } from 'lucide-react';
import { SignIn, useUser, useClerk } from '@clerk/react';
import { apiRequest, setAuthSession, SHOW_QUICK_LOGIN } from '../api/client';

function ClerkAuthTab({
  onClose,
  onSwitchDemo,
  isYatraSynced = false,
  syncStatus = 'idle',
  syncError = '',
  onRetrySync,
}) {
  const { isSignedIn: clerkSignedIn, user: clerkUser } = useUser();
  const { signOut: clerkSignOut } = useClerk();

  if (clerkSignedIn && clerkUser) {
    const isSyncing = syncStatus === 'syncing';
    return (
      <div className="p-5 rounded-xl border border-hairline bg-surface-soft text-center space-y-3">
        <div className="w-14 h-14 rounded-full mx-auto overflow-hidden border border-hairline shadow-2xs">
          {clerkUser.imageUrl ? (
            <img src={clerkUser.imageUrl} alt={clerkUser.fullName || 'User'} className="w-full h-full object-cover" />
          ) : (
            <div className="w-full h-full bg-slate-900 text-white flex items-center justify-center font-bold">
              {clerkUser.firstName?.charAt(0) || 'U'}
            </div>
          )}
        </div>
        <div>
          <h3 className="text-sm font-bold text-black">{clerkUser.fullName || clerkUser.username || 'Traveler'}</h3>
          <p className="text-xs text-black/60">{clerkUser.primaryEmailAddress?.emailAddress}</p>
        </div>

        {syncError && !isYatraSynced && (
          <div className="text-left text-xs border border-rose-200 bg-rose-50 text-rose-800 rounded-lg p-3 space-y-2">
            <p className="font-semibold">Could not open your Yatra workspace:</p>
            <p>{syncError}</p>
          </div>
        )}

        <div className="flex flex-wrap gap-2 pt-2">
          {isYatraSynced ? (
            <button onClick={onClose} className="btn-primary flex-1 text-xs py-2">
              Continue to Workspace
            </button>
          ) : isSyncing ? (
            <button type="button" disabled className="btn-primary flex-1 text-xs py-2 opacity-60 cursor-wait">
              Connecting workspace...
            </button>
          ) : (
            <>
              <button
                type="button"
                onClick={() => onRetrySync?.()}
                className="btn-primary flex-1 text-xs py-2"
              >
                Retry Connection
              </button>
              <button
                type="button"
                onClick={onSwitchDemo}
                className="btn-secondary text-xs py-2 px-3"
              >
                Use email instead
              </button>
            </>
          )}
          <button
            onClick={async () => {
              await clerkSignOut();
            }}
            className="btn-secondary text-xs py-2 px-4 text-rose-600 hover:bg-rose-50"
          >
            Sign out
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <p className="text-xs text-black/70 bg-surface-soft border border-hairline rounded-lg p-3">
        {SHOW_QUICK_LOGIN ? "Demo accounts (@yatra.local) don't work in this form." : 'Have a Yatra email and password?'}{' '}
        <button type="button" onClick={onSwitchDemo} className="text-sky-700 underline font-semibold">
          {SHOW_QUICK_LOGIN ? 'Use a demo account' : 'Sign in with email'}
        </button>
      </p>
      <div className="clerk-container w-full flex justify-center">
        <SignIn
          routing="hash"
          appearance={{
            elements: {
              rootBox: 'w-full',
              cardBox: 'w-full shadow-none border-0 p-0 bg-transparent',
              card: 'w-full shadow-none border-0 p-0 bg-transparent',
              header: 'hidden',
              headerTitle: 'hidden',
              headerSubtitle: 'hidden',
              socialButtonsBlockButton:
                'border border-hairline rounded-lg text-xs font-semibold py-2.5 hover:bg-surface-soft transition-colors text-black shadow-none',
              formButtonPrimary:
                'btn-primary rounded-lg text-xs py-2.5 font-semibold transition-all shadow-none w-full',
              formFieldInput: 'field-input text-xs py-2 w-full',
              footer: 'bg-transparent border-0 pt-3 pb-6 px-0',
              footerAction: 'text-xs text-black/60',
              footerActionLink: 'text-sky-600 hover:text-sky-700 font-semibold text-xs',
              footerPages: 'hidden',
              dividerRow: 'my-3 text-black/40',
              formFieldLabel: 'text-[11px] font-mono uppercase tracking-wider text-black/70 mb-1',
            },
            layout: {
              logoPlacement: 'none',
              showOptionalFields: false,
            },
          }}
        />
      </div>
    </div>
  );
}

export default function AuthModal({
  open,
  onClose,
  onAuthSuccess,
  hasClerk = true,
  isYatraSynced = false,
  clerkSyncStatus = 'idle',
  clerkSyncError = '',
  onRetryClerkSync,
}) {
  const [activeTab, setActiveTab] = useState('demo'); // 'clerk' | 'demo'

  // Demo account states
  const [demoMode, setDemoMode] = useState('login');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [fullName, setFullName] = useState('');
  const [homeCity, setHomeCity] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  if (!open) return null;

  async function handleDemoSubmit(e) {
    if (e) e.preventDefault();
    setError('');
    setLoading(true);
    try {
      const endpoint = demoMode === 'login' ? '/api/auth/login' : '/api/auth/register';
      const body = demoMode === 'login'
        ? { email, password }
        : { email, password, full_name: fullName, home_city: homeCity };
      const res = await apiRequest(endpoint, { method: 'POST', body: JSON.stringify(body) });
      setAuthSession(res.access_token, res.user, 'local');
      onAuthSuccess(res.user);
      onClose();
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }

  async function handleQuickLogin(quickEmail) {
    setError('');
    setLoading(true);
    try {
      const res = await apiRequest('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ email: quickEmail, password: 'yatra123' }),
      });
      setAuthSession(res.access_token, res.user, 'local');
      onAuthSuccess(res.user);
      onClose();
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-xs p-4 overflow-y-auto">
      <div className="w-full max-w-md bg-white rounded-2xl border border-hairline shadow-2xl p-6 sm:p-7 relative my-8 max-h-[90vh] overflow-y-auto no-scrollbar">
        {/* Modal Header */}
        <div className="flex items-center justify-between mb-5 pb-3 border-b border-hairline">
          <h2 className="text-lg font-bold text-black tracking-tight">
            Sign in to Yatra
          </h2>
          <button
            onClick={onClose}
            aria-label="Close"
            className="w-8 h-8 rounded-full bg-surface-soft hover:bg-hairline flex items-center justify-center transition-colors text-black/60 hover:text-black"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Tab Switcher (only shown when Clerk is configured) */}
        {hasClerk && (
          <div className="grid grid-cols-2 gap-1.5 p-1 bg-surface-soft rounded-pill mb-6 border border-hairline">
            <button
              type="button"
              onClick={() => setActiveTab('demo')}
              className={`py-2 text-xs font-semibold rounded-pill transition-all ${
                activeTab === 'demo'
                  ? 'bg-white text-black shadow-xs font-bold'
                  : 'text-black/60 hover:text-black'
              }`}
            >
              {SHOW_QUICK_LOGIN ? 'Email or demo account' : 'Email'}
            </button>
            <button
              type="button"
              onClick={() => setActiveTab('clerk')}
              className={`py-2 text-xs font-semibold rounded-pill transition-all ${
                activeTab === 'clerk'
                  ? 'bg-white text-black shadow-xs font-bold'
                  : 'text-black/60 hover:text-black'
              }`}
            >
              Google and more
            </button>
          </div>
        )}

        {/* TAB 1: Clerk Authentication */}
        {hasClerk && activeTab === 'clerk' && (
          <div className="space-y-4">
            <ClerkAuthTab
              onClose={onClose}
              onSwitchDemo={() => setActiveTab('demo')}
              isYatraSynced={isYatraSynced}
              syncStatus={clerkSyncStatus}
              syncError={clerkSyncError}
              onRetrySync={onRetryClerkSync}
            />
          </div>
        )}

        {/* TAB 2: Demo & Local Accounts */}
        {(!hasClerk || activeTab === 'demo') && (
          <div className="space-y-5">
            {/* 1-Click Fast Logins */}
            {SHOW_QUICK_LOGIN && <div>
              <span className="text-xs font-semibold block mb-2 text-black/60">Try a demo account</span>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                {[
                  { name: 'Dilraj Singh', role: 'Organises the demo trip', email: 'dilraj@yatra.local' },
                  { name: 'Arya Wadhwa', role: 'Member of the demo trip', email: 'arya@yatra.local' },
                  { name: 'Aarush Luthra', role: 'Member of the demo trip', email: 'aarush@yatra.local' },
                  { name: 'ASI Tickets', role: 'Runs the ticket desk', email: 'operator@asi.gov.in' },
                ].map((acc) => (
                  <button
                    key={acc.email}
                    type="button"
                    disabled={loading}
                    onClick={() => handleQuickLogin(acc.email)}
                    className="p-3 text-left rounded-xl border border-hairline bg-surface-soft hover:bg-hairline hover:border-black/30 transition-all flex flex-col justify-between group"
                  >
                    <div>
                      <span className="text-xs font-bold text-black block group-hover:text-black">
                        {acc.name}
                      </span>
                      <span className="text-xs text-black/60 block">
                        {acc.role}
                      </span>
                    </div>
                    <span className="text-[11px] text-black/55 mt-1.5 truncate">
                      {acc.email}
                    </span>
                  </button>
                ))}
              </div>
            </div>}

            {/* Direct Form Fallback */}
            <div className={SHOW_QUICK_LOGIN ? 'pt-3 border-t border-hairline space-y-3' : 'space-y-3'}>
              <div className="flex items-center justify-between">
                <span className="text-xs font-semibold text-black/60">
                  {demoMode === 'login' ? 'Sign in with email' : 'Create an account'}
                </span>
                <button
                  type="button"
                  onClick={() => setDemoMode(demoMode === 'login' ? 'register' : 'login')}
                  className="text-xs text-sky-700 hover:underline font-medium"
                >
                  {demoMode === 'login' ? 'Create new account' : 'Back to sign in'}
                </button>
              </div>

              <form onSubmit={handleDemoSubmit} className="space-y-3">
                {demoMode === 'register' && (
                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <label className="text-xs font-semibold block mb-1">Full Name</label>
                      <input
                        className="field-input text-xs"
                        required
                        value={fullName}
                        onChange={(e) => setFullName(e.target.value)}
                        placeholder="Asha Rao"
                      />
                    </div>
                    <div>
                      <label className="text-xs font-semibold block mb-1">Home City</label>
                      <input
                        className="field-input text-xs"
                        required
                        value={homeCity}
                        onChange={(e) => setHomeCity(e.target.value)}
                        placeholder="Bengaluru"
                      />
                    </div>
                  </div>
                )}

                <div>
                  <label className="text-xs font-semibold block mb-1">Email</label>
                  <input
                    className="field-input text-xs"
                    type="email"
                    required
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                  />
                </div>

                <div>
                  <label className="text-xs font-semibold block mb-1">Password</label>
                  <input
                    className="field-input text-xs"
                    type="password"
                    minLength={demoMode === 'register' ? 6 : undefined}
                    autoComplete={demoMode === 'register' ? 'new-password' : 'current-password'}
                    required
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                  />
                </div>

                {error && (
                  <p className="text-xs border border-rose-200 bg-rose-50 text-rose-800 rounded-lg p-2.5">
                    {error}
                  </p>
                )}

                <button
                  type="submit"
                  disabled={loading}
                  className="btn-primary w-full text-xs py-2.5 font-semibold"
                >
                  {loading ? 'Signing in…' : demoMode === 'login' ? 'Sign in' : 'Create account'}
                </button>
              </form>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
