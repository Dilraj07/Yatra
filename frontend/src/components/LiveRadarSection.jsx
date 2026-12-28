import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import {
  Plane,
  Building,
  Sun,
  Wind,
  RefreshCw,
  Compass,
  Globe,
} from 'lucide-react';
import { apiRequest } from '../api/client';
import TripMap from './TripMap';
import TripContextBar from './TripContextBar';
import {
  CITY_CATALOG,
  filterFlightsForTrip,
  formatTripWindow,
  getCityIata,
  inferTripContext,
} from '../utils/tripUtils';

const PRESET_CITIES = CITY_CATALOG.slice(0, 7);

export default function LiveRadarSection({
  activeTripId,
  tripDetail,
  trips = [],
  groupedOverview = [],
  itineraries = [],
  currentUser = null,
  onSelectTrip,
  notify,
}) {
  const trip = tripDetail?.trip;
  const tripCtx = useMemo(() => inferTripContext(tripDetail, itineraries), [tripDetail, itineraries]);
  const itinerary = tripCtx.primaryItinerary;
  const travelLegs = useMemo(
    () => (itinerary?.legs || []).filter((leg) => ['FLIGHT', 'HOTEL', 'TRANSFER'].includes(leg.kind)),
    [itinerary]
  );
  const flightLegs = useMemo(() => travelLegs.filter((leg) => leg.kind === 'FLIGHT'), [travelLegs]);
  const firstFlightLegDate = flightLegs[0]?.span_start?.slice(0, 10) || '';
  const firstHotelLegDate = travelLegs.find((leg) => leg.kind === 'HOTEL')?.span_start?.slice(0, 10) || '';
  const legDestination = travelLegs.find((leg) => leg.supplier_meta?.destination)?.supplier_meta.destination || '';
  const joiningCity = tripDetail?.members?.find((member) => member.user_id === currentUser?.user_id)?.joining_city;

  const [selectedCity, setSelectedCity] = useState(() => legDestination.trim().toLowerCase() || tripCtx.cityKey);
  const [customCity, setCustomCity] = useState('');
  const [loading, setLoading] = useState(false);

  const [flightsData, setFlightsData] = useState(null);
  const [hotelsData, setHotelsData] = useState(null);
  const [weatherData, setWeatherData] = useState(null);
  const [placesData, setPlacesData] = useState(null);
  const [scrapeUrl, setScrapeUrl] = useState('');
  const [scrapeResult, setScrapeResult] = useState(null);
  const [scraping, setScraping] = useState(false);
  const [fareOrigin, setFareOrigin] = useState(() => (joiningCity ? getCityIata(joiningCity) : tripCtx.originIata));
  const [fareDate, setFareDate] = useState(() => firstFlightLegDate || tripCtx.startDate);
  const [faresData, setFaresData] = useState(null);
  const [faresLoading, setFaresLoading] = useState(false);
  const [showAllOverheadFlights, setShowAllOverheadFlights] = useState(false);
  const [hotelCheckIn, setHotelCheckIn] = useState(() => firstHotelLegDate || tripCtx.startDate);
  const [hotelCheckOut, setHotelCheckOut] = useState(() => (trip?.end_date ? String(trip.end_date).slice(0, 10) : tripCtx.endDate));
  const [hotelPricesData, setHotelPricesData] = useState(null);
  const [hotelPricesLoading, setHotelPricesLoading] = useState(false);

  const feedRequest = useRef(0);
  const fareRequest = useRef(0);

  useEffect(() => {
    setSelectedCity(legDestination.trim().toLowerCase() || tripCtx.cityKey);
    setFareOrigin(joiningCity ? getCityIata(joiningCity) : tripCtx.originIata);
    setFareDate(firstFlightLegDate || tripCtx.startDate);
    setHotelCheckIn(firstHotelLegDate || tripCtx.startDate);
    setHotelCheckOut(trip?.end_date ? String(trip.end_date).slice(0, 10) : tripCtx.endDate);
    setCustomCity('');
    setFaresData(null);
    setHotelPricesData(null);
    setPlacesData(null);
    setScrapeResult(null);
    setShowAllOverheadFlights(false);
  }, [activeTripId, legDestination, joiningCity, firstFlightLegDate, firstHotelLegDate, tripCtx.cityKey, tripCtx.originIata, tripCtx.startDate, tripCtx.endDate, trip?.end_date]);

  const destIata = getCityIata(selectedCity);

  const fetchRouteFares = useCallback(async (originCode, destCode, outboundDate) => {
    if (!originCode || !destCode || !outboundDate || originCode === destCode) {
      setFaresData(null);
      return;
    }
    const request = ++fareRequest.current;
    setFaresLoading(true);
    try {
      const res = await apiRequest(
        `/api/radar/flight-prices?origin=${encodeURIComponent(originCode)}&destination=${encodeURIComponent(destCode)}&outbound_date=${encodeURIComponent(outboundDate)}`
      );
      if (request === fareRequest.current) setFaresData(res);
    } catch (err) {
      if (request === fareRequest.current && notify) {
        notify('error', `Could not fetch INR fares: ${err.message}`);
      }
    } finally {
      if (request === fareRequest.current) setFaresLoading(false);
    }
  }, [notify]);

  useEffect(() => {
    if (selectedCity && fareOrigin && fareDate && fareOrigin !== destIata) {
      fetchRouteFares(fareOrigin, destIata, fareDate);
    } else {
      setFaresData(null);
    }
  }, [selectedCity, destIata, fareOrigin, fareDate, fetchRouteFares]);

  const displayedFlights = useMemo(
    () =>
      filterFlightsForTrip(flightsData?.flights || [], {
        tripFlightLegs: flightLegs,
        fareFlights: faresData?.flights || [],
        showAll: showAllOverheadFlights,
      }),
    [flightsData, flightLegs, faresData, showAllOverheadFlights]
  );

  const originOptions = useMemo(() => {
    const base = [
      { code: 'DEL', label: 'DEL (Delhi)' },
      { code: 'BOM', label: 'BOM (Mumbai)' },
      { code: 'BLR', label: 'BLR (Bengaluru)' },
      { code: 'HYD', label: 'HYD (Hyderabad)' },
      { code: 'MAA', label: 'MAA (Chennai)' },
    ];
    const seen = new Set(base.map((o) => o.code));
    for (const mo of tripCtx.memberOrigins || []) {
      if (mo.iata && !seen.has(mo.iata)) {
        seen.add(mo.iata);
        base.unshift({ code: mo.iata, label: `${mo.iata} (${mo.city})` });
      }
    }
    return base;
  }, [tripCtx.memberOrigins]);

  const fetchLiveFeeds = useCallback(async (cityKey) => {
    const request = ++feedRequest.current;
    setLoading(true);
    try {
      const city = cityKey || selectedCity;
      const [flightsRes, hotelsRes, weatherRes, placesRes] = await Promise.all([
        apiRequest(`/api/radar/flights?city=${encodeURIComponent(city)}`).catch(() => null),
        apiRequest(`/api/radar/hotels?city=${encodeURIComponent(city)}`).catch(() => null),
        apiRequest(`/api/radar/weather?city=${encodeURIComponent(city)}`).catch(() => null),
        apiRequest(`/api/radar/places?city=${encodeURIComponent(city)}`).catch(() => null),
      ]);

      if (request !== feedRequest.current) return;
      setFlightsData(flightsRes);
      setHotelsData(hotelsRes);
      setWeatherData(weatherRes);
      setPlacesData(placesRes);
    } catch (err) {
      if (notify) notify('error', 'Could not load flights & stays: ' + err.message);
    } finally {
      if (request === feedRequest.current) setLoading(false);
    }
  }, [selectedCity, notify]);

  // Initial load and on city change
  useEffect(() => {
    if (selectedCity) fetchLiveFeeds(selectedCity);
  }, [selectedCity, fetchLiveFeeds]);

  function handleCityChange(cityId) {
    setCustomCity('');
    if (cityId === selectedCity) return;
    setSelectedCity(cityId);
    setFaresData(null);
    setHotelPricesData(null);
    setFlightsData(null);
    setHotelsData(null);
    setWeatherData(null);
    setPlacesData(null);
    setScrapeResult(null);
  }

  async function handleScrapeUrl(e, overrideUrl = '') {
    if (e) e.preventDefault();
    const targetUrl = (overrideUrl || scrapeUrl).trim();
    if (!targetUrl) return;
    if (overrideUrl) setScrapeUrl(overrideUrl);
    setScraping(true);
    try {
      const res = await apiRequest('/api/radar/scrape', {
        method: 'POST',
        body: JSON.stringify({ url: targetUrl }),
      });
      setScrapeResult(res);
    } catch (err) {
      setScrapeResult({ url: targetUrl, available: false, error: err.message });
    } finally {
      setScraping(false);
    }
  }

  function handleSearchSubmit(e) {
    e.preventDefault();
    if (!customCity.trim()) return;
    handleCityChange(customCity.trim().toLowerCase());
  }

  async function handleCheckFares(e) {
    if (e) e.preventDefault();
    await fetchRouteFares(fareOrigin, destIata, fareDate);
  }

  async function handleCheckHotelPrices(e) {
    if (e) e.preventDefault();
    setHotelPricesLoading(true);
    try {
      const res = await apiRequest(
        `/api/radar/hotel-prices?city=${encodeURIComponent(selectedCity)}&check_in_date=${encodeURIComponent(hotelCheckIn)}&check_out_date=${encodeURIComponent(hotelCheckOut)}`
      );
      setHotelPricesData(res);
    } catch (err) {
      if (notify) notify('error', `Could not fetch hotel rates: ${err.message}`);
    } finally {
      setHotelPricesLoading(false);
    }
  }

  return (
    <div className="space-y-6">
      <section className="editorial-card space-y-3">
        <h2 className="font-bold">Flights, stays, and transport on this itinerary</h2>
        {!travelLegs.length && <p className="text-sm text-black/60">This trip has no scheduled flights, stays, or transfers yet.</p>}
        {travelLegs.map((leg) => (
          <div key={leg.leg_id} className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline py-2 text-sm">
            <div>
              <div className="font-semibold">{leg.title}</div>
              <div className="text-xs text-black/60">{leg.kind === 'HOTEL' ? 'Stay' : leg.kind === 'FLIGHT' ? 'Flight' : 'Transfer'}{leg.span_start ? ` · ${new Date(leg.span_start).toLocaleString('en-IN')}` : ''}</div>
            </div>
            <span>₹{Number(leg.est_cost_inr || 0).toLocaleString('en-IN')} estimated</span>
          </div>
        ))}
      </section>
      {/* Header Banner */}
      <div className="bg-white border border-hairline rounded-2xl p-6 shadow-xs">
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
          <div className="space-y-1">
            <h1 className="text-2xl md:text-3xl font-bold tracking-tight text-black">
              Flights & Stays
            </h1>
            <p className="text-xs text-black/60">
              Search flights, stays, and weather for this trip.
            </p>
          </div>

          <button
            onClick={() => fetchLiveFeeds(selectedCity)}
            disabled={!selectedCity || loading}
            className="btn-primary text-xs py-2 px-4 flex items-center gap-1.5 cursor-pointer shadow-xs shrink-0 self-start md:self-auto"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            {loading ? 'Refreshing...' : 'Refresh'}
          </button>
        </div>

        <div className="mt-4">
          <TripContextBar tripDetail={tripDetail} itineraries={itineraries} tripsCount={trips.length} />
        </div>

        {trips.length > 0 && (
          <div className="mt-4 pt-4 border-t border-hairline">
            <span className="caption-mono block text-black/50 mb-2">
              YOUR TRIPS BY DESTINATION &amp; DATES (CLICK TO SWITCH RADAR)
            </span>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2.5">
              {(groupedOverview.length > 0 ? groupedOverview : trips).map((t) => {
                const ctx = inferTripContext(t, t.itineraries || []);
                const isSelected = Number(t.trip_id) === Number(activeTripId);
                return (
                  <button
                    key={t.trip_id}
                    type="button"
                    onClick={() => onSelectTrip?.(Number(t.trip_id))}
                    className={`text-left rounded-xl p-3 border transition-all cursor-pointer ${
                      isSelected
                        ? 'bg-black text-white border-black shadow-xs'
                        : 'bg-surface-soft text-black border-hairline hover:border-black/40'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-bold text-xs truncate">{t.title}</span>
                      <span
                        className={`text-[10px] font-mono px-2 py-0.5 rounded-pill shrink-0 ${
                          isSelected ? 'bg-white/20 text-white' : 'bg-white border border-hairline text-black/70'
                        }`}
                      >
                        {ctx.cityName} · {ctx.destIata}
                      </span>
                    </div>
                    <div className={`text-[11px] font-mono mt-1 ${isSelected ? 'text-white/75' : 'text-black/55'}`}>
                      {formatTripWindow(t.start_date, t.end_date)} · {t.status}
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
        )}
      </div>

      {/* City Selector & Weather Bar */}
      <div className="bg-white border border-hairline rounded-2xl p-5 shadow-xs space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-mono font-bold text-black/50 mr-1">CITY:</span>
            {PRESET_CITIES.map((c) => (
              <button
                key={c.id}
                onClick={() => handleCityChange(c.id)}
                className={`text-xs px-3.5 py-1.5 rounded-pill font-semibold transition-all ${
                  selectedCity === c.id
                    ? 'bg-black text-white shadow-xs'
                    : 'bg-surface-soft text-black/70 hover:bg-hairline hover:text-black border border-hairline'
                }`}
              >
                {c.name}
              </button>
            ))}
          </div>

          <form onSubmit={handleSearchSubmit} className="flex items-center gap-2 w-full md:w-auto">
            <input
              type="text"
              placeholder="Search any city..."
              value={customCity}
              onChange={(e) => setCustomCity(e.target.value)}
              className="field-input text-xs py-1.5 px-3 w-48"
            />
            <button type="submit" className="btn-secondary text-xs py-1.5 px-3">
              Search
            </button>
          </form>
        </div>

        {!loading && !weatherData?.weather && <p className="text-xs text-black/60">Current weather is unavailable.</p>}
        {/* Live Weather Widget */}
        {weatherData?.weather && (
          <div className="rounded-xl bg-surface-soft p-3.5 flex flex-wrap items-center justify-between gap-4 border border-hairline">
            <div className="flex items-center gap-3">
              <div className="w-9 h-9 rounded-full bg-white border border-hairline text-black flex items-center justify-center font-bold shadow-2xs">
                <Sun className="w-4 h-4 text-black/70" />
              </div>
              <div>
                <div className="text-xs text-black/50 font-mono uppercase">
                  {weatherData.city} Weather
                </div>
                <div className="text-base font-bold text-black flex items-center gap-2">
                  <span>{weatherData.weather.temperature_c}°C</span>
                  <span className="text-xs font-normal text-black/60">
                    ({weatherData.weather.condition})
                  </span>
                </div>
              </div>
            </div>

            <div className="flex items-center gap-1.5 text-xs font-mono text-black/60">
              <Wind className="w-3.5 h-3.5 text-black/40" />
              <span>Wind: {weatherData.weather.windspeed_kmh} km/h</span>
            </div>
          </div>
        )}
      </div>

      {/* Free OpenStreetMap Interactive Radar */}
      <TripMap
        center={weatherData?.coordinates}
        cityName={weatherData?.city || hotelsData?.city}
        hotels={hotelsData?.hotels || []}
        liveHotels={hotelPricesData?.hotels || []}
        flights={displayedFlights}
      />

      {/* Two-Column Grid: Flights & Stays */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* Column 1: Flights */}
        <div className="bg-white border border-hairline rounded-2xl p-6 shadow-xs space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 pb-3 border-b border-hairline">
            <div className="flex items-center gap-2 min-w-0">
              <Plane className="w-4 h-4 text-black shrink-0" />
              <span className="caption-mono font-bold text-black truncate">
                {fareOrigin && fareOrigin !== destIata
                  ? `TRIP FLIGHTS (${fareOrigin} -> ${destIata})`
                  : `TRIP FLIGHTS (${destIata})`}
              </span>
            </div>
            <div className="flex items-center gap-1.5">
              <span className="text-xs font-mono text-black/60 bg-surface-soft px-2.5 py-0.5 rounded-pill border border-hairline">
                {showAllOverheadFlights
                  ? `${displayedFlights.length} overhead`
                  : `${displayedFlights.length} matched`}
              </span>
              {(flightsData?.flights?.length || 0) > 0 && (
                <button
                  type="button"
                  onClick={() => setShowAllOverheadFlights((v) => !v)}
                  className="text-[11px] font-mono px-2.5 py-0.5 rounded-pill border border-hairline bg-white hover:bg-surface-soft text-black/70 cursor-pointer"
                >
                  {showAllOverheadFlights
                    ? 'Trip Only'
                    : `All Sky (${flightsData.flights.length})`}
                </button>
              )}
            </div>
          </div>

          {tripCtx.memberOrigins?.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[10px] font-mono uppercase text-black/50 mr-1">Member routes:</span>
              {tripCtx.memberOrigins.map((mo) => (
                <button
                  key={`${mo.userId}-${mo.iata}`}
                  type="button"
                  onClick={() => setFareOrigin(mo.iata)}
                  className={`text-[11px] font-mono px-2.5 py-1 rounded-pill border transition-colors cursor-pointer ${
                    fareOrigin === mo.iata
                      ? 'bg-black text-white border-black'
                      : 'bg-surface-soft text-black/75 border-hairline hover:border-black/40'
                  }`}
                >
                  {mo.iata} · {mo.fullName.split(' ')[0]}
                </button>
              ))}
            </div>
          )}

          <form onSubmit={handleCheckFares} className="rounded-xl bg-surface-soft p-3 border border-hairline flex flex-wrap items-center gap-2">
            <select
              aria-label="Origin Airport"
              value={fareOrigin}
              onChange={(e) => setFareOrigin(e.target.value)}
              className="text-xs font-mono bg-white border border-hairline rounded-lg px-2 py-1.5"
              required
            >
              <option value="">Origin airport</option>
              {originOptions.map((o) => (
                <option key={o.code} value={o.code}>{o.label}</option>
              ))}
            </select>
            <input
              type="date"
              value={fareDate}
              onChange={(e) => setFareDate(e.target.value)}
              className="text-xs font-mono bg-white border border-hairline rounded-lg px-2 py-1.5"
            />
            <button
              type="submit"
              disabled={faresLoading || !selectedCity || !fareOrigin || !fareDate}
              className="btn-secondary text-xs py-1.5 px-3"
            >
              {faresLoading ? 'Checking...' : 'Check INR Fares'}
            </button>
          </form>

          {flightLegs.length > 0 && (
            <div className="rounded-xl border border-hairline bg-block-lime/35 p-3 space-y-1.5">
              <span className="text-[10px] font-mono uppercase tracking-wider text-black/60 block">
                Itinerary Flight Legs ({flightLegs.length})
              </span>
              {flightLegs.map((leg) => (
                <div key={leg.leg_id} className="flex items-center justify-between text-xs py-1 border-t border-hairline/70 first:border-t-0">
                  <span className="font-semibold text-black truncate pr-2">{leg.title}</span>
                  <span className="font-mono text-black shrink-0">
                    ₹{Number(leg.est_cost_inr || 0).toLocaleString('en-IN')}
                  </span>
                </div>
              ))}
            </div>
          )}

          {faresData && (
            <div className="rounded-xl border border-hairline bg-white p-3 space-y-2">
              <div className="flex items-center justify-between text-[11px] font-mono text-black/60">
                <span>{faresData.origin} -&gt; {faresData.destination} ({faresData.outbound_date})</span>
                <span>{faresData.configured ? `${faresData.flights?.length || 0} fares` : 'Not configured'}</span>
              </div>
              {faresData.message && (
                <p className="text-xs text-black/60">{faresData.message}</p>
              )}
              {(faresData.flights || []).slice(0, 5).map((f, i) => (
                <div key={`${f.flight_number}-${i}`} className="flex items-center justify-between text-xs py-1.5 border-t border-hairline">
                  <div>
                    <span className="font-semibold text-black">{f.airline}</span>{' '}
                    <span className="font-mono text-black/50">{f.flight_number}</span>
                    <div className="text-[11px] text-black/50 font-mono">
                      {f.departure_time} -&gt; {f.arrival_time} · {f.stops === 0 ? 'Non-stop' : `${f.stops} stop`}
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <span className="font-mono font-bold text-black">
                      {f.price_inr ? `INR ${Number(f.price_inr).toLocaleString('en-IN')}` : 'N/A'}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          )}

          <div className="space-y-3 max-h-[520px] overflow-y-auto pr-1">
            {displayedFlights.map((flight, idx) => (
              <div
                key={flight.icao24 + idx}
                className="rounded-xl bg-surface-soft p-3.5 space-y-2.5 border border-hairline shadow-2xs hover:border-black/30 transition-colors"
              >
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <span
                      className="text-xs font-mono font-bold px-2 py-0.5 rounded-md text-white shadow-2xs"
                      style={{ backgroundColor: flight.badge_color || '#0f172a' }}
                    >
                      {flight.callsign}
                    </span>
                    <span className="font-bold text-sm text-black">{flight.airline}</span>
                  </div>
                  <span className="text-xs font-mono font-semibold text-black/70 bg-white px-2.5 py-0.5 rounded-pill border border-hairline">
                    {flight.status}
                  </span>
                </div>

                <div className="grid grid-cols-2 gap-2 text-xs font-mono text-black/60 pt-2 border-t border-hairline">
                  <div>
                    <span className="text-[10px] block text-black/40">ALTITUDE</span>
                    <span className="font-bold text-black">
                      {flight.altitude_feet ? flight.altitude_feet.toLocaleString() + ' ft' : 'N/A'}
                    </span>
                  </div>
                  <div>
                    <span className="text-[10px] block text-black/40">SPEED</span>
                    <span className="font-bold text-black">
                      {flight.speed_kmh ? flight.speed_kmh + ' km/h' : 'N/A'}
                    </span>
                  </div>
                </div>
              </div>
            ))}

            {displayedFlights.length === 0 && (
              <div className="p-8 text-center text-xs text-black/50 font-mono space-y-2">
                <div>
                  {loading
                    ? 'Loading trip flights...'
                    : !showAllOverheadFlights && (flightsData?.flights?.length || 0) > 0
                    ? `No live radar aircraft matched this trip's airlines (${flightsData.flights.length} unrelated overhead nearby).`
                    : flightsData?.available
                    ? 'No aircraft reported in this area.'
                    : 'Aircraft telemetry is unavailable.'}
                </div>
                {!showAllOverheadFlights && (flightsData?.flights?.length || 0) > 0 && (
                  <button
                    type="button"
                    onClick={() => setShowAllOverheadFlights(true)}
                    className="btn-secondary text-[11px] py-1 px-3"
                  >
                    View all {flightsData.flights.length} overhead aircraft
                  </button>
                )}
              </div>
            )}
          </div>
        </div>

        {/* Column 2: Hotels & Stays */}
        <div className="bg-white border border-hairline rounded-2xl p-6 shadow-xs space-y-4">
          <div className="flex items-center justify-between pb-3 border-b border-hairline">
            <div className="flex items-center gap-2">
              <Building className="w-4 h-4 text-black" />
              <span className="caption-mono font-bold text-black">HOTELS & STAYS</span>
            </div>
            <span className="text-xs font-mono text-black/60 bg-surface-soft px-2.5 py-0.5 rounded-pill border border-hairline">
              {hotelsData?.hotels?.length || 0} found
            </span>
          </div>

          <form onSubmit={handleCheckHotelPrices} className="rounded-xl bg-surface-soft p-3 border border-hairline flex flex-wrap items-center gap-2">
            <input
              type="date"
              aria-label="Hotel Check-in"
              value={hotelCheckIn}
              onChange={(e) => setHotelCheckIn(e.target.value)}
              className="text-xs font-mono bg-white border border-hairline rounded-lg px-2 py-1.5"
            />
            <input
              type="date"
              aria-label="Hotel Check-out"
              value={hotelCheckOut}
              onChange={(e) => setHotelCheckOut(e.target.value)}
              className="text-xs font-mono bg-white border border-hairline rounded-lg px-2 py-1.5"
            />
            <button
              type="submit"
              disabled={hotelPricesLoading || !selectedCity || !hotelCheckIn || !hotelCheckOut}
              className="btn-secondary text-xs py-1.5 px-3"
            >
              {hotelPricesLoading ? 'Checking...' : 'Check INR Rates'}
            </button>
          </form>

          {hotelPricesData && (
            <div className="rounded-xl border border-hairline bg-white p-3 space-y-2">
              <div className="flex items-center justify-between text-[11px] font-mono text-black/60">
                <span>{hotelPricesData.city} ({hotelPricesData.check_in_date} -&gt; {hotelPricesData.check_out_date})</span>
                <span>{hotelPricesData.configured ? `${hotelPricesData.hotels?.length || 0} stays` : 'Not configured'}</span>
              </div>
              {hotelPricesData.message && (
                <p className="text-xs text-black/60">{hotelPricesData.message}</p>
              )}
              {(hotelPricesData.hotels || []).slice(0, 6).map((h, i) => (
                <div key={`${h.name}-${i}`} className="flex items-center justify-between gap-2 text-xs py-1.5 border-t border-hairline">
                  <div className="min-w-0">
                    <span className="font-semibold text-black block truncate">{h.name}</span>
                    <div className="text-[11px] text-black/50 font-mono">
                      {h.hotel_class || 'Stay'}
                      {h.rating ? ` · ${h.rating}/5 (${h.reviews || 0})` : ''}
                    </div>
                  </div>
                  <div className="flex items-center gap-2 shrink-0">
                    <span className="font-mono font-bold text-black">
                      {h.price_per_night_inr ? `INR ${Number(h.price_per_night_inr).toLocaleString('en-IN')}/nt` : 'N/A'}
                    </span>
                    {h.link?.startsWith('https://') && (
                      <a href={h.link} target="_blank" rel="noreferrer" className="btn-secondary py-1 px-2.5 text-[11px]">Hotel site</a>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}

          <div className="space-y-3 max-h-[520px] overflow-y-auto pr-1">
            {(hotelsData?.hotels || []).map((hotel, idx) => (
              <div
                key={hotel.name + idx}
                className="rounded-xl bg-surface-soft p-3.5 space-y-2.5 border border-hairline shadow-2xs hover:border-black/30 transition-colors"
              >
                <h4 className="font-bold text-sm text-black">{hotel.name}</h4>
                <p className="text-xs text-black/60">{hotel.locality}</p>
              </div>
            ))}

            {(!hotelsData?.hotels || hotelsData.hotels.length === 0) && (
              <div className="p-8 text-center text-xs text-black/50 font-mono">
                {loading ? 'Loading hotel locations...' : hotelsData?.available ? 'No hotel locations found.' : 'Hotel locations are unavailable.'}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Live Sights Discovery & Real-Time Web Scraper */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <div className="bg-white border border-hairline rounded-2xl p-6 shadow-xs space-y-4">
          <div className="flex items-center justify-between pb-3 border-b border-hairline">
            <div className="flex items-center gap-2">
              <Compass className="w-4 h-4 text-black" />
              <span className="caption-mono font-bold text-black">LIVE SIGHTS &amp; DINING</span>
            </div>
            <span className="text-[11px] font-mono text-black/60 bg-surface-soft px-2.5 py-0.5 rounded-pill border border-hairline">
              {placesData?.places?.length || 0} live
            </span>
          </div>

          {placesData?.summary && (
            <div className="rounded-xl bg-surface-soft p-3 border border-hairline text-xs text-black/75 space-y-1.5">
              <p>{placesData.summary}</p>
              {placesData.guide_url && (
                <a
                  href={placesData.guide_url}
                  target="_blank"
                  rel="noreferrer"
                  className="text-sky-700 font-semibold hover:underline inline-block"
                >
                  Open Wikipedia guide
                </a>
              )}
            </div>
          )}

          <div className="space-y-2 max-h-[300px] overflow-y-auto pr-1">
            {(placesData?.places || []).map((place, idx) => (
              <div key={`${place.name}-${idx}`} className="rounded-xl bg-surface-soft px-3.5 py-2.5 border border-hairline flex items-center justify-between gap-2">
                <div className="min-w-0">
                  <div className="font-semibold text-xs text-black truncate">{place.name}</div>
                  <div className="text-[11px] font-mono text-black/55">
                    {place.category}{place.cuisine ? ` · ${place.cuisine}` : ''}
                  </div>
                </div>
                <span className="text-[10px] font-mono text-black/50 shrink-0">
                  {place.source?.includes('Overpass') ? 'OSM Live' : 'Live'}
                </span>
              </div>
            ))}
            {(!placesData?.places || placesData.places.length === 0) && (
              <p className="text-xs font-mono text-black/50 py-4 text-center">
                {loading ? 'Querying live landmarks...' : 'No live landmarks returned for this area yet.'}
              </p>
            )}
          </div>
        </div>

        <div className="bg-white border border-hairline rounded-2xl p-6 shadow-xs space-y-4">
          <div className="flex items-center justify-between pb-3 border-b border-hairline">
            <div className="flex items-center gap-2">
              <Globe className="w-4 h-4 text-black" />
              <span className="caption-mono font-bold text-black">REAL-TIME TRAVEL SCRAPER</span>
            </div>
            <span className="text-[10px] font-mono text-black/55">Jina Reader + HTML</span>
          </div>

          <form onSubmit={(e) => handleScrapeUrl(e)} className="flex flex-wrap gap-2">
            <input
              type="url"
              placeholder="https://en.wikivoyage.org/wiki/Jaipur"
              value={scrapeUrl}
              onChange={(e) => setScrapeUrl(e.target.value)}
              className="field-input text-xs flex-1 min-w-[200px]"
              required
            />
            <button type="submit" disabled={scraping} className="btn-primary text-xs py-2 px-4">
              {scraping ? 'Scraping...' : 'Scrape Live'}
            </button>
          </form>

          <div className="flex flex-wrap items-center gap-2 text-[11px]">
            <span className="font-mono text-black/50">Quick fill:</span>
            <button
              type="button"
              onClick={() => handleScrapeUrl(null, `https://en.wikivoyage.org/wiki/${encodeURIComponent(tripCtx.cityName || 'Goa')}`)}
              className="btn-secondary text-[11px] py-1 px-2.5"
            >
              Wikivoyage ({tripCtx.cityName})
            </button>
            {placesData?.guide_url && (
              <button
                type="button"
                onClick={() => handleScrapeUrl(null, placesData.guide_url)}
                className="btn-secondary text-[11px] py-1 px-2.5"
              >
                Wikipedia ({placesData.city})
              </button>
            )}
          </div>

          {scrapeResult && (
            <div className="rounded-xl border border-hairline bg-surface-soft p-3.5 space-y-2">
              <div className="flex items-center justify-between gap-2 text-xs">
                <strong className="truncate">{scrapeResult.title || scrapeResult.url}</strong>
                <span className="text-[10px] font-mono text-black/55 shrink-0">{scrapeResult.source}</span>
              </div>
              {scrapeResult.error ? (
                <p className="text-xs text-rose-700">{scrapeResult.error}</p>
              ) : (
                <pre className="text-[11px] font-mono text-black/75 whitespace-pre-wrap max-h-48 overflow-y-auto bg-white rounded-lg p-2.5 border border-hairline">
                  {scrapeResult.excerpt}
                </pre>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
