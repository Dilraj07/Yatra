import { dayKey } from './format';

// Cities offered as shortcuts. The server looks up any other Indian city itself.
export const CITY_CATALOG = [
  { name: 'Agra', keywords: ['agra', 'taj mahal', 'fatehpur'] },
  { name: 'Goa', keywords: ['goa', 'panaji', 'candolim', 'palolem', 'anjuna'] },
  { name: 'Jaipur', keywords: ['jaipur', 'amber fort', 'pink city'] },
  { name: 'Udaipur', keywords: ['udaipur', 'pichola'] },
  { name: 'Hampi', keywords: ['hampi', 'virupaksha'] },
  { name: 'Varanasi', keywords: ['varanasi', 'kashi', 'banaras'] },
  { name: 'Manali', keywords: ['manali', 'rohtang', 'solang'] },
  { name: 'Kochi', keywords: ['kochi', 'cochin'] },
  { name: 'Delhi', keywords: ['delhi', 'qutub'] },
  { name: 'Mumbai', keywords: ['mumbai', 'bombay', 'colaba'] },
  { name: 'Bengaluru', keywords: ['bengaluru', 'bangalore'] },
  { name: 'Hyderabad', keywords: ['hyderabad', 'charminar'] },
  { name: 'Chennai', keywords: ['chennai', 'madras'] },
];

export function matchCity(text) {
  const hay = String(text || '').toLowerCase();
  const hit = CITY_CATALOG.find((city) => city.keywords.some((kw) => new RegExp(`\\b${kw}\\b`).test(hay)));
  return hit ? hit.name : '';
}

/** The plan that counts right now: booked, else approved, else the newest. Same rule as the server. */
export function pickActiveItinerary(itineraries = []) {
  return (
    itineraries.find((i) => i.status === 'CONFIRMED') ||
    itineraries.find((i) => i.status === 'APPROVED') ||
    itineraries[0] ||
    null
  );
}

/** The group's own budget, else the tightest personal limit for everyone. Same rule as the server; 0 when none is set. */
export function groupBudget(tripDetail) {
  const members = tripDetail?.members || [];
  const limits = members.map((m) => Number(m.budget_ceiling || 0)).filter(Boolean);
  return Number(tripDetail?.trip?.group_budget_inr || 0) || (limits.length ? Math.min(...limits) * members.length : 0);
}

/** Newest plan that can still be changed. */
export const pickEditableItinerary = (itineraries = []) => itineraries.find((i) => i.status !== 'CONFIRMED') || null;

export function inferTripContext(tripLike, itineraries = []) {
  const trip = tripLike?.trip || tripLike || {};
  const active = pickActiveItinerary(itineraries);
  const ordered = active ? [active, ...itineraries.filter((i) => i !== active)] : [];
  const legs = ordered.flatMap((i) => i.legs || []);
  const planned = legs.map((l) => l.supplier_meta?.destination).find(Boolean) || '';
  const texts = [planned, trip.title, ...ordered.map((i) => i.summary), ...legs.map((l) => l.title)];
  const city = texts.map(matchCity).find(Boolean) || planned;

  const origins = [];
  for (const m of tripLike?.members || []) {
    const name = (m.joining_city || '').trim();
    if (!name || name.toLowerCase() === city.toLowerCase()) continue;
    const known = origins.find((o) => o.city.toLowerCase() === name.toLowerCase());
    if (known) known.names.push(m.full_name.split(' ')[0]);
    else origins.push({ city: name, names: [m.full_name.split(' ')[0]] });
  }

  return {
    title: trip.title || '',
    city, // empty when the trip does not say where it is going
    origins,
    activeItinerary: active,
    startDate: String(trip.start_date || dayKey()).slice(0, 10),
    endDate: String(trip.end_date || trip.start_date || dayKey()).slice(0, 10),
  };
}
