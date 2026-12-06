export const CITY_CATALOG = [
  { id: 'goa', name: 'Goa', iata: 'GOI', keywords: ['goa', 'panaji', 'candolim', 'palolem', 'anjuna'] },
  { id: 'agra', name: 'Agra', iata: 'AGR', keywords: ['agra', 'taj', 'fatehpur'] },
  { id: 'bengaluru', name: 'Bengaluru', iata: 'BLR', keywords: ['bengaluru', 'bangalore', 'blr'] },
  { id: 'delhi', name: 'Delhi', iata: 'DEL', keywords: ['delhi', 'new delhi', 'ncr', 'qutub'] },
  { id: 'jaipur', name: 'Jaipur', iata: 'JAI', keywords: ['jaipur', 'amber', 'pink city'] },
  { id: 'mumbai', name: 'Mumbai', iata: 'BOM', keywords: ['mumbai', 'bombay', 'colaba'] },
  { id: 'hampi', name: 'Hampi', iata: 'HBX', keywords: ['hampi', 'vijayanagara', 'virupaksha'] },
  { id: 'udaipur', name: 'Udaipur', iata: 'UDR', keywords: ['udaipur', 'pichola'] },
  { id: 'kochi', name: 'Kochi', iata: 'COK', keywords: ['kochi', 'cochin', 'fort kochi', 'kerala'] },
  { id: 'manali', name: 'Manali', iata: 'KUU', keywords: ['manali', 'kullu', 'rohtang', 'solang'] },
  { id: 'varanasi', name: 'Varanasi', iata: 'VNS', keywords: ['varanasi', 'kashi', 'banaras'] },
  { id: 'hyderabad', name: 'Hyderabad', iata: 'HYD', keywords: ['hyderabad', 'charminar'] },
  { id: 'chennai', name: 'Chennai', iata: 'MAA', keywords: ['chennai', 'madras'] },
];

export function matchCityEntry(text) {
  const hay = String(text || '').toLowerCase();
  if (!hay) return null;
  for (const city of CITY_CATALOG) {
    if (city.keywords.some((kw) => hay.includes(kw))) {
      return city;
    }
  }
  return null;
}

export function getCityIata(cityKeyOrName) {
  const entry = matchCityEntry(cityKeyOrName);
  return entry ? entry.iata : 'GOI';
}

export const AIRLINE_ALIASES = [
  { code: '6E', icao: 'IGO', name: 'IndiGo', keywords: ['indigo', '6e', 'igo'] },
  { code: 'AI', icao: 'AIC', name: 'Air India', keywords: ['air india', 'aic', 'ai '] },
  { code: 'IX', icao: 'AXB', name: 'Air India Express', keywords: ['air india express', 'axb', 'ix'] },
  { code: 'SG', icao: 'SEJ', name: 'SpiceJet', keywords: ['spicejet', 'sej', 'sg'] },
  { code: 'QP', icao: 'AKJ', name: 'Akasa Air', keywords: ['akasa', 'akj', 'qp'] },
  { code: 'UK', icao: 'VTI', name: 'Vistara', keywords: ['vistara', 'vti', 'uk'] },
];

const INDIAN_CARRIER_CODES = new Set(AIRLINE_ALIASES.map((a) => a.code));

export function pickPrimaryItinerary(itineraries = []) {
  const list = Array.isArray(itineraries) ? itineraries : [];
  if (!list.length) return null;
  return (
    list.find((i) => i.status === 'APPROVED') ||
    list.find((i) => Array.isArray(i.legs) && i.legs.length > 0) ||
    list[0]
  );
}

export function inferTripContext(tripLike, itineraries = []) {
  const tripObj = tripLike?.trip || tripLike || {};
  const members = tripLike?.members || [];
  const primaryItinerary = pickPrimaryItinerary(itineraries);
  const orderedItineraries = primaryItinerary
    ? [primaryItinerary, ...(itineraries || []).filter((i) => i !== primaryItinerary)]
    : itineraries || [];

  const allLegs = orderedItineraries.flatMap((i) => i?.legs || []);
  const flightLegs = allLegs.filter((l) => l.kind === 'FLIGHT');
  const metaDestinations = allLegs
    .map((l) => l.supplier_meta?.destination)
    .filter(Boolean);

  const textSources = [
    ...metaDestinations,
    tripObj.title,
    ...orderedItineraries.map((i) => i.summary),
    ...allLegs.map((l) => l.title),
  ].filter(Boolean);

  let matched = null;
  for (const src of textSources) {
    matched = matchCityEntry(src);
    if (matched) break;
  }

  const seenOrigins = new Set();
  const memberOrigins = [];
  for (const m of members) {
    const cityName = (m?.joining_city || '').trim();
    if (!cityName) continue;
    const entry = matchCityEntry(cityName);
    const iata = entry ? entry.iata : getCityIata(cityName);
    if (!iata || (matched && iata === matched.iata)) continue;
    const key = `${iata}:${cityName.toLowerCase()}`;
    if (seenOrigins.has(key)) continue;
    seenOrigins.add(key);
    memberOrigins.push({
      userId: m.user_id,
      fullName: m.full_name || 'Member',
      city: entry ? entry.name : cityName,
      iata,
    });
  }

  const joiningCity = members[0]?.joining_city || '';
  const originMatch = matchCityEntry(joiningCity);

  const fallbackDate = (offsetDays) =>
    new Date(Date.now() + offsetDays * 86400000).toISOString().slice(0, 10);

  const startDate = tripObj.start_date ? String(tripObj.start_date).slice(0, 10) : fallbackDate(7);
  const endDate = tripObj.end_date ? String(tripObj.end_date).slice(0, 10) : fallbackDate(10);

  return {
    tripId: tripObj.trip_id || null,
    title: tripObj.title || 'Selected Trip',
    cityKey: matched ? matched.id : 'goa',
    cityName: matched ? matched.name : (tripObj.title || 'Destination'),
    destIata: matched ? matched.iata : 'GOI',
    originIata: memberOrigins[0]?.iata || (originMatch && originMatch.iata !== matched?.iata ? originMatch.iata : 'DEL'),
    memberOrigins,
    flightLegs,
    primaryItinerary,
    startDate,
    endDate,
  };
}

export function filterFlightsForTrip(
  overheadFlights = [],
  { tripFlightLegs = [], fareFlights = [], showAll = false } = {}
) {
  const list = Array.isArray(overheadFlights) ? overheadFlights : [];
  if (showAll) return list;

  const targetCodes = new Set();
  const targetNames = new Set();
  const targetCallsigns = new Set();

  const registerCarrierText = (text = '') => {
    const lower = String(text || '').toLowerCase();
    for (const alias of AIRLINE_ALIASES) {
      if (alias.keywords.some((kw) => lower.includes(kw))) {
        targetCodes.add(alias.code);
        targetNames.add(alias.name.toLowerCase());
      }
    }
    const flightNoMatches = String(text || '').toUpperCase().match(/\b([A-Z0-9]{2})[-\s]?(\d{2,4})\b/g) || [];
    for (const m of flightNoMatches) {
      targetCallsigns.add(m.replace(/[-\s]/g, ''));
    }
  };

  for (const leg of tripFlightLegs || []) {
    registerCarrierText(leg.title);
    registerCarrierText(leg.supplier_meta?.airline);
    registerCarrierText(leg.supplier_meta?.flight_number);
  }
  for (const f of fareFlights || []) {
    registerCarrierText(f.airline);
    registerCarrierText(f.flight_number);
  }

  const hasTripSpecificCarriers = targetCodes.size > 0 || targetNames.size > 0 || targetCallsigns.size > 0;
  return list.filter((f) => {
    const code = String(f.airline_code || '').toUpperCase();
    const name = String(f.airline || '').toLowerCase();
    const cs = String(f.callsign || '').toUpperCase().replace(/[-\s]/g, '');

    if (hasTripSpecificCarriers) {
      return (
        targetCodes.has(code) ||
        targetNames.has(name) ||
        targetCallsigns.has(cs)
      );
    }
    return INDIAN_CARRIER_CODES.has(code);
  });
}

export function formatTripWindow(startDate, endDate) {
  if (!startDate) return 'Dates flexible';
  const s = String(startDate).slice(0, 10);
  const e = endDate ? String(endDate).slice(0, 10) : '';
  return e ? `${s} to ${e}` : s;
}

export function groupItemsByTrip(items = [], trips = [], getTripId = (x) => x?.trip_id) {
  const tripMap = new Map(
    (trips || []).map((t) => [Number(t.trip_id), { trip: t, items: [] }])
  );
  const ungrouped = [];

  for (const item of items || []) {
    const rawId = getTripId(item);
    const tid = rawId != null ? Number(rawId) : null;
    if (tid && tripMap.has(tid)) {
      tripMap.get(tid).items.push(item);
    } else if (tid && item?.trip_title) {
      const entry = { trip: { trip_id: tid, title: item.trip_title }, items: [item] };
      tripMap.set(tid, entry);
    } else {
      ungrouped.push(item);
    }
  }

  const groups = Array.from(tripMap.values()).filter((g) => g.items.length > 0);
  if (ungrouped.length > 0) {
    groups.push({ trip: { trip_id: null, title: 'General / Unlinked' }, items: ungrouped });
  }
  return groups;
}
