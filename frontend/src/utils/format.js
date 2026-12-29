// One way to show money, dates and statuses, shared by every screen.
// Trip times are Indian local time whatever the viewer's own time zone is.

const TZ = 'Asia/Kolkata';
const DAY = new Intl.DateTimeFormat('en-IN', { timeZone: TZ, day: 'numeric', month: 'short', year: 'numeric' });
const DAY_SHORT = new Intl.DateTimeFormat('en-IN', { timeZone: TZ, weekday: 'short', day: 'numeric', month: 'short' });
const CLOCK = new Intl.DateTimeFormat('en-GB', { timeZone: TZ, hour: '2-digit', minute: '2-digit' });
const DAY_KEY = new Intl.DateTimeFormat('en-CA', { timeZone: TZ, year: 'numeric', month: '2-digit', day: '2-digit' });

function toDate(value) {
  if (!value) return null;
  const date = value instanceof Date ? value : new Date(/^\d{4}-\d{2}-\d{2}$/.test(value) ? `${value}T00:00:00+05:30` : value);
  return Number.isNaN(date.getTime()) ? null : date;
}

export function inr(value) {
  const amount = Math.round(Number(value || 0) * 100) / 100;
  const digits = Number.isInteger(amount) ? 0 : 2;
  const text = Math.abs(amount).toLocaleString('en-IN', { minimumFractionDigits: digits, maximumFractionDigits: digits });
  return `${amount < 0 ? '−' : ''}₹${text}`;
}

export const signedInr = (value) => `${Number(value) > 0.004 ? '+' : ''}${inr(value)}`;

export function fmtDay(value) {
  const date = toDate(value);
  return date ? DAY.format(date) : '';
}

export function fmtTime(value) {
  const date = toDate(value);
  return date ? CLOCK.format(date) : '';
}

/** "Sat, 23 Jan, 07:00" */
export function fmtWhen(value) {
  const date = toDate(value);
  return date ? `${DAY_SHORT.format(date)}, ${CLOCK.format(date)}` : '';
}

/** The calendar day in India, as YYYY-MM-DD. */
export function dayKey(value = new Date()) {
  const date = toDate(value);
  return date ? DAY_KEY.format(date) : '';
}

/** "Sat, 23 Jan, 07:00 – 09:00", naming the end day only when it differs. */
export function fmtSpan(start, end) {
  if (!end) return fmtWhen(start);
  return `${fmtWhen(start)} – ${dayKey(start) === dayKey(end) ? fmtTime(end) : fmtWhen(end)}`;
}

export function fmtDateRange(start, end) {
  if (!start) return 'No dates yet';
  return end && end !== start ? `${fmtDay(start)} – ${fmtDay(end)}` : fmtDay(start);
}

export const istDateTime = (localValue) => `${localValue}:00+05:30`;

const STATUS_LABELS = {
  PROPOSED: 'Voting open',
  OPEN: 'Voting open',
  PASSED: 'Approved',
  CONFIRMED: 'Booked',
  HELD: 'Held',
  ROLLED_BACK: 'Cancelled',
  CAPTURED: 'Paid',
  CREATED: 'Not finished',
  COMPLETED: 'Done',
  COMPENSATED: 'Undone',
  PENDING_CONFIRMATION: 'Needs your OK',
  APPLIED: 'Done',
  APPROVE: 'Approved',
  REJECT: 'Rejected',
  ABSTAIN: 'Abstained',
};

/** Trips use PROPOSED for "still being planned"; plans use it for "being voted on". */
export function statusLabel(status, kind = '') {
  if (!status) return '';
  if (kind === 'trip' && status === 'PROPOSED') return 'Planning';
  const text = STATUS_LABELS[status] || String(status).replace(/_/g, ' ').toLowerCase();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

const LEG_LABELS = { FLIGHT: 'Flight', HOTEL: 'Stay', ATTRACTION: 'Sight', TRANSFER: 'Travel', ACTIVITY: 'Activity' };
export const legLabel = (leg) => {
  const mode = String(leg?.supplier_meta?.mode || '').toLowerCase();
  if (leg?.kind === 'TRANSFER' && mode) return mode.charAt(0).toUpperCase() + mode.slice(1);
  return LEG_LABELS[leg?.kind] || statusLabel(leg?.kind);
};

/** When a stop happens. A stay is stored as its check-in hour, so its length comes from the night count. */
export function legWhen(leg) {
  const nights = Number(leg?.supplier_meta?.nights || 0);
  if (leg?.kind !== 'HOTEL' || !nights) return fmtSpan(leg?.span_start, leg?.span_end);
  return `Check in ${fmtWhen(leg.span_start)}, ${nights} ${nights === 1 ? 'night' : 'nights'}`;
}

/** Chat text without markdown marks, for one-line previews. */
export function plainText(text) {
  return String(text || '')
    .replace(/\*\*|__|`|^#+\s*/gm, '')
    .replace(/^\s*[-*]\s+/gm, '')
    .replace(/\$\$?/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}
