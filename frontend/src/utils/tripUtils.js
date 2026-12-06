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

export function inferTripContext(tripLike, itineraries = []) {
  const tripObj = tripLike?.trip || tripLike || {};
  const members = tripLike?.members || [];

  const textSources = [
    tripObj.title,
    ...(itineraries || []).map((i) => i.summary),
    ...(itineraries || []).flatMap((i) => (i.legs || []).map((l) => l.title)),
  ].filter(Boolean);

  let matched = null;
  for (const src of textSources) {
    matched = matchCityEntry(src);
    if (matched) break;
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
    originIata: originMatch && originMatch.iata !== matched?.iata ? originMatch.iata : 'DEL',
    startDate,
    endDate,
  };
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
