import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Building, Landmark, Plane, Sun } from 'lucide-react';
import { apiRequest } from '../api/client';
import TripMap from './TripMap';
import TripContextBar from './TripContextBar';
import { CITY_CATALOG, inferTripContext, pickEditableItinerary } from '../utils/tripUtils';
import { dayKey, fmtDateRange, fmtDay, fmtTime, inr, legLabel, legWhen } from '../utils/format';

const query = (params) => new URLSearchParams(params).toString();
const cheapestFirst = (list, price) => [...list].sort((a, b) => (Number(a[price]) || Infinity) - (Number(b[price]) || Infinity));
// The fare service gives local times such as "2027-01-23 06:40".
const fareTime = (value) => `${value.replace(' ', 'T')}:00+05:30`;

export default function LiveRadarSection({ activeTripId, tripDetail, itineraries = [], onRefresh, notify }) {
  const ctx = useMemo(() => inferTripContext(tripDetail, itineraries), [tripDetail, itineraries]);
  const members = tripDetail?.members || [];
  const editable = tripDetail?.trip?.status === 'CANCELLED' ? null : pickEditableItinerary(itineraries);
  const travelLegs = (ctx.activeItinerary?.legs || []).filter((l) => ['FLIGHT', 'HOTEL', 'TRANSFER'].includes(l.kind));

  const [city, setCity] = useState(ctx.city);
  const [search, setSearch] = useState('');
  const [feeds, setFeeds] = useState({});
  const [loading, setLoading] = useState(false);
  const [showPlanes, setShowPlanes] = useState(false);
  const feedRequest = useRef(0);
  const [sights, setSights] = useState(null);

  const [origin, setOrigin] = useState(ctx.origins[0]?.city || '');
  const [fareDate, setFareDate] = useState(ctx.startDate);
  const [goingHome, setGoingHome] = useState(false);
  const [fares, setFares] = useState(null);
  const [stay, setStay] = useState({ from: ctx.startDate, to: ctx.endDate });
  const [rates, setRates] = useState(null);
  const [busy, setBusy] = useState('');

  useEffect(() => {
    if (!city) return;
    const request = ++feedRequest.current;
    setLoading(true);
    setFeeds({});
    setFares(null);
    setRates(null);
    Promise.all(
      ['weather', 'hotels', 'flights'].map((feed) =>
        apiRequest(`/api/radar/${feed}?${query({ city })}`).catch((err) => ({ error: err.message, notFound: err.status === 404 }))
      )
    ).then(([weather, hotels, flights]) => {
      if (request !== feedRequest.current) return;
      setFeeds({ weather, hotels, flights });
      setLoading(false);
    });
  }, [city]);

  // Slower than the other lookups, so it loads by itself and never holds them up.
  useEffect(() => {
    if (!city) return undefined;
    let current = true;
    setSights(null);
    apiRequest(`/api/radar/places?${query({ city })}`)
      .catch(() => ({ places: [] }))
      .then((found) => { if (current) setSights(found); });
    return () => { current = false; };
  }, [city]);

  const lookUp = useCallback(async (key, path, save) => {
    setBusy(key);
    try {
      save(await apiRequest(path));
    } catch (err) {
      notify('error', err.message);
    } finally {
      setBusy('');
    }
  }, [notify]);

  async function addLeg(key, leg, message) {
    setBusy(key);
    try {
      const saved = await apiRequest(`/api/itineraries/${editable.itinerary_id}/legs`, {
        method: 'POST',
        body: JSON.stringify({ participant_ids: members.map((m) => m.user_id), replace_estimate: true, ...leg }),
      });
      const lost = saved?.dropped?.length ? ` No time was left for: ${saved.dropped.join(', ')}.` : '';
      notify('success', `${message} It's in Plan v${editable.version} in place of the estimate.${lost}`);
      await onRefresh(activeTripId);
    } catch (err) {
      notify('error', err.message, err.pgDetail);
    } finally {
      setBusy('');
    }
  }

  function addFlight(f, i) {
    const travellers = members.filter((m) => m.joining_city?.toLowerCase() === origin.toLowerCase());
    const group = travellers.length ? travellers : members;
    addLeg(`fare-${i}`, {
      kind: 'FLIGHT',
      title: `${f.airline} ${f.flight_number}, ${goingHome ? `${city} to ${origin}` : `${origin} to ${city}`}`.trim(),
      span_start: fareTime(f.departure_time),
      span_end: fareTime(f.arrival_time),
      est_cost_inr: Number(f.price_inr) * group.length,
      participant_ids: group.map((m) => m.user_id),
      supplier_meta: { role: goingHome ? 'return' : 'outbound', mode: 'FLIGHT', origin: goingHome ? city : origin, destination: city, seats: group.length, airline: f.airline, flight_number: f.flight_number, price_source: 'live_fare' },
    }, `Flight for ${group.map((m) => m.full_name.split(' ')[0]).join(', ')}.`);
  }

  function addStay(h, i) {
    const nights = Math.max(1, Math.round((new Date(stay.to) - new Date(stay.from)) / 86400000));
    const rooms = Math.max(1, Math.ceil(members.length / 2));
    addLeg(`stay-${i}`, {
      kind: 'HOTEL',
      title: `Stay at ${h.name}`,
      // Only the check-in hour takes up people's time; the length of the stay is in the details.
      span_start: `${stay.from}T14:00:00+05:30`,
      span_end: `${stay.from}T15:00:00+05:30`,
      est_cost_inr: Number(h.price_per_night_inr) * nights * rooms,
      supplier_meta: { destination: city, rooms, nights, price_per_room_night_inr: h.price_per_night_inr, price_source: 'live_rate' },
    }, `${rooms} ${rooms === 1 ? 'room' : 'rooms'} for ${nights} ${nights === 1 ? 'night' : 'nights'}.`);
  }

  const weather = feeds.weather?.weather;
  const hotels = feeds.hotels?.hotels || [];
  const planes = feeds.flights?.flights || [];
  const notFound = feeds.weather?.notFound;
  const origins = ctx.origins.map((o) => o.city);

  return (
    <div className="color-block bg-surface-soft border border-hairline space-y-6">
      <div>
        <h2 className="display-lg">Flights &amp; Stays</h2>
        <p className="text-sm text-ink/70 mt-1">Look up fares and room rates for your dates, then add the ones you like to the plan.</p>
      </div>

      <TripContextBar tripDetail={tripDetail} itineraries={itineraries} />

      <section className="editorial-card space-y-2">
        <h3 className="font-bold">Travel and stays in your plan</h3>
        {!travelLegs.length && <p className="text-sm text-ink/65">None yet.</p>}
        {travelLegs.map((leg) => (
          <div key={leg.leg_id} className="flex flex-wrap items-center justify-between gap-2 border-t border-hairline-soft py-2 text-sm">
            <div>
              <div className="font-semibold">{leg.title}</div>
              <div className="text-xs text-ink/65">{legLabel(leg)} · {legWhen(leg)}</div>
            </div>
            <span>{inr(leg.est_cost_inr)}</span>
          </div>
        ))}
      </section>

      <section className="editorial-card space-y-4">
        <div className="flex flex-wrap items-center gap-2">
          {CITY_CATALOG.slice(0, 7).map((c) => (
            <button
              key={c.name}
              type="button"
              aria-pressed={city === c.name}
              onClick={() => setCity(c.name)}
              className={`text-sm px-3.5 py-1.5 rounded-pill border ${city === c.name ? 'bg-black text-white border-black' : 'bg-white border-hairline hover:bg-surface-soft'}`}
            >
              {c.name}
            </button>
          ))}
          <form
            className="flex gap-2 w-full sm:w-auto sm:ml-auto"
            onSubmit={(e) => {
              e.preventDefault();
              if (search.trim()) setCity(search.trim());
              setSearch('');
            }}
          >
            <input aria-label="Another city" placeholder="Another city" className="field-input py-1.5 text-sm" value={search} onChange={(e) => setSearch(e.target.value)} />
            <button type="submit" className="btn-secondary text-sm py-1.5">Go</button>
          </form>
        </div>
        {!city && <p className="text-sm text-ink/70">Choose the city you are going to.</p>}
        {city && loading && <p className="text-sm text-ink/60">Looking up {city}…</p>}
        {notFound && <p role="alert" className="text-sm text-rose-700">{feeds.weather.error}</p>}
        {city && !loading && !notFound && (
          <p className="text-sm flex items-center gap-2">
            <Sun className="w-4 h-4" />
            {weather ? `${feeds.weather.city} right now: ${weather.temperature_c}°C, ${String(weather.condition).toLowerCase()}, wind ${weather.windspeed_kmh} km/h` : 'Weather is not available right now.'}
          </p>
        )}
      </section>

      {city && !notFound && (
        <>
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
            <section className="editorial-card space-y-4 min-w-0">
              <h3 className="font-bold flex items-center gap-2"><Plane className="w-4 h-4" /> {goingHome ? 'Flights home from' : 'Flights to'} {city}</h3>
              <div className="flex gap-2" role="group" aria-label="Direction">
                {[[false, 'Going'], [true, 'Coming back']].map(([home, label]) => (
                  <button
                    key={label}
                    type="button"
                    aria-pressed={goingHome === home}
                    onClick={() => { setGoingHome(home); setFareDate(home ? ctx.endDate : ctx.startDate); setFares(null); }}
                    className={`text-xs px-3 py-1.5 rounded-pill border ${goingHome === home ? 'bg-black text-white border-black' : 'bg-white border-hairline hover:bg-surface-soft'}`}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <form
                className="flex flex-wrap items-end gap-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  lookUp('fares', `/api/radar/flight-prices?${query({ origin: goingHome ? city : origin.trim(), destination: goingHome ? origin.trim() : city, outbound_date: fareDate })}`, setFares);
                }}
              >
                <label className="text-xs font-semibold flex-1 min-w-[8rem]">{goingHome ? 'To' : 'From'}
                  <input list="origin-cities" className="field-input mt-1 py-1.5 text-sm" placeholder="City" value={origin} onChange={(e) => setOrigin(e.target.value)} required />
                  <datalist id="origin-cities">{[...new Set([...origins, ...CITY_CATALOG.map((c) => c.name)])].map((c) => <option key={c} value={c} />)}</datalist>
                </label>
                <label className="text-xs font-semibold">On<input type="date" min={dayKey()} className="field-input mt-1 py-1.5 text-sm" value={fareDate} onChange={(e) => setFareDate(e.target.value)} required /></label>
                <button type="submit" disabled={Boolean(busy)} className="btn-primary text-sm py-2">{busy === 'fares' ? 'Searching…' : 'Find fares'}</button>
              </form>
              {ctx.origins.length > 0 && (
                <p className="text-xs text-ink/65">Your group travels from {ctx.origins.map((o) => `${o.city} (${o.names.join(', ')})`).join(', ')}.</p>
              )}
              {fares && (
                <div className="space-y-1">
                  {editable && fares.flights.length > 0 && <p className="text-xs text-ink/65">Adding one replaces the estimated journey in your plan.</p>}
                  <p className="text-xs text-ink/65">{fares.origin} to {fares.destination}, {fmtDay(fares.outbound_date)}. Prices are per person, cheapest first.</p>
                  {fares.message && <p className="text-sm">{fares.message}</p>}
                  {!fares.message && !fares.flights.length && <p className="text-sm">No flights found for that day. Try another date or city.</p>}
                  {cheapestFirst(fares.flights, 'price_inr').slice(0, 8).map((f, i) => (
                    <div key={`${f.flight_number}-${i}`} className="flex flex-wrap items-center justify-between gap-2 border-t border-hairline-soft py-2 text-sm">
                      <div>
                        <strong className="font-semibold">{f.airline}</strong> <span className="text-ink/60">{f.flight_number}</span>
                        <div className="text-xs text-ink/65">
                          {f.departure_time ? `${fmtTime(fareTime(f.departure_time))} – ${fmtTime(fareTime(f.arrival_time))}${f.arrival_time.slice(0, 10) > f.departure_time.slice(0, 10) ? ' next day' : ''} · ` : ''}{f.stops === 0 ? 'direct' : `${f.stops} ${f.stops === 1 ? 'stop' : 'stops'}`}
                        </div>
                      </div>
                      <div className="flex items-center gap-2">
                        <strong>{f.price_inr ? inr(f.price_inr) : 'No price'}</strong>
                        {editable && f.price_inr && f.departure_time && (
                          <button type="button" disabled={Boolean(busy)} onClick={() => addFlight(f, i)} className="btn-secondary text-xs py-1.5 px-3">Add to plan</button>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </section>

            <section className="editorial-card space-y-4 min-w-0">
              <h3 className="font-bold flex items-center gap-2"><Building className="w-4 h-4" /> Stays in {city}</h3>
              <form
                className="flex flex-wrap items-end gap-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  lookUp('rates', `/api/radar/hotel-prices?${query({ city, check_in_date: stay.from, check_out_date: stay.to })}`, setRates);
                }}
              >
                <label className="text-xs font-semibold">Check in<input type="date" min={dayKey()} className="field-input mt-1 py-1.5 text-sm" value={stay.from} onChange={(e) => setStay({ ...stay, from: e.target.value })} required /></label>
                <label className="text-xs font-semibold">Check out<input type="date" min={stay.from} className="field-input mt-1 py-1.5 text-sm" value={stay.to} onChange={(e) => setStay({ ...stay, to: e.target.value })} required /></label>
                <button type="submit" disabled={Boolean(busy)} className="btn-primary text-sm py-2">{busy === 'rates' ? 'Searching…' : 'Find rates'}</button>
              </form>
              {rates && (
                <div className="space-y-1">
                  <p className="text-xs text-ink/65">{rates.city}, {fmtDateRange(rates.check_in_date, rates.check_out_date)}. Prices are per room, per night, cheapest first.</p>
                  {rates.message && <p className="text-sm">{rates.message}</p>}
                  {!rates.message && !rates.hotels.length && <p className="text-sm">No rooms found for those dates.</p>}
                  {cheapestFirst(rates.hotels, 'price_per_night_inr').slice(0, 8).map((h, i) => (
                    <div key={`${h.name}-${i}`} className="flex flex-wrap items-center justify-between gap-2 border-t border-hairline-soft py-2 text-sm">
                      <div className="min-w-0 flex-1">
                        <strong className="font-semibold">{h.name}</strong>
                        <div className="text-xs text-ink/65">
                          {[h.hotel_class, h.rating && `rated ${Number(h.rating).toFixed(1)} of 5`].filter(Boolean).join(' · ')}
                          {h.link?.startsWith('https://') && <> · <a href={h.link} target="_blank" rel="noreferrer" className="underline">website</a></>}
                        </div>
                      </div>
                      <div className="flex items-center gap-2">
                        <strong>{h.price_per_night_inr ? inr(h.price_per_night_inr) : 'No price'}</strong>
                        {editable && h.price_per_night_inr && (
                          <button type="button" disabled={Boolean(busy)} onClick={() => addStay(h, i)} className="btn-secondary text-xs py-1.5 px-3">Add to plan</button>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
              {!rates && (
                <div>
                  <p className="text-xs text-ink/65">Places to stay on the map (no prices):</p>
                  {hotels.map((h) => (
                    <div key={`${h.name}-${h.lat}`} className="border-t border-hairline-soft py-2 text-sm">
                      <span className="font-semibold">{h.name}</span> <span className="text-xs text-ink/65">{h.locality}</span>
                    </div>
                  ))}
                  {!hotels.length && <p className="text-sm text-ink/60 mt-1">{loading ? 'Loading places to stay…' : 'None to show right now.'}</p>}
                </div>
              )}
            </section>
          </div>

          <section className="editorial-card space-y-3">
            <h3 className="font-bold flex items-center gap-2"><Landmark className="w-4 h-4" /> Sights in {city}</h3>
            {sights?.summary && (
              <p className="text-sm text-ink/75">
                {sights.summary}{' '}
                {sights.guide_url?.startsWith('https://') && <a href={sights.guide_url} target="_blank" rel="noreferrer" className="underline">Read more on Wikipedia</a>}
              </p>
            )}
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2">
              {(sights?.places || []).map((p) => (
                <div key={p.name} className="rounded-md bg-surface-soft p-3 text-sm min-w-0">
                  <div className="font-semibold break-words">{p.name}</div>
                  <div className="text-xs text-ink/65">{p.category}</div>
                </div>
              ))}
            </div>
            {!sights && <p className="text-sm text-ink/60">Looking for sights…</p>}
            {sights && !sights.places.length && <p className="text-sm text-ink/60">None to show right now.</p>}
            {sights?.places.length > 0 && <p className="text-xs text-ink/60">From OpenStreetMap and Wikipedia.</p>}
          </section>

          <TripMap center={feeds.weather?.coordinates} cityName={city} hotels={hotels} liveHotels={rates?.hotels || []} flights={showPlanes ? planes : []}>
            <label className="inline-flex items-center gap-1.5">
              <input type="checkbox" checked={showPlanes} onChange={(e) => setShowPlanes(e.target.checked)} />
              Planes overhead now {loading ? '' : feeds.flights?.available ? `(${planes.length})` : '(not available)'}
            </label>
          </TripMap>
        </>
      )}
    </div>
  );
}
