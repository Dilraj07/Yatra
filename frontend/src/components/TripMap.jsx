import React, { useEffect, useRef } from 'react';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';

function escapeHtml(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

export default function TripMap({
  center,
  cityName,
  hotels = [],
  liveHotels = [],
  flights = [],
}) {
  const containerRef = useRef(null);
  const mapRef = useRef(null);
  const layerRef = useRef(null);

  useEffect(() => {
    if (!containerRef.current || mapRef.current) return undefined;

    const lat = Number.isFinite(center?.lat) ? center.lat : 15.2993;
    const lon = Number.isFinite(center?.lon) ? center.lon : 74.124;

    const map = L.map(containerRef.current, {
      center: [lat, lon],
      zoom: 11,
      scrollWheelZoom: false,
    });

    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      attribution: '&copy; OpenStreetMap contributors',
      maxZoom: 19,
    }).addTo(map);

    layerRef.current = L.layerGroup().addTo(map);
    mapRef.current = map;

    return () => {
      map.remove();
      mapRef.current = null;
      layerRef.current = null;
    };
  }, []);

  useEffect(() => {
    const map = mapRef.current;
    const layer = layerRef.current;
    if (!map || !layer) return;

    layer.clearLayers();
    const bounds = [];

    if (Number.isFinite(center?.lat) && Number.isFinite(center?.lon)) {
      L.circleMarker([center.lat, center.lon], {
        radius: 8,
        color: '#0f172a',
        weight: 2,
        fillColor: '#d9f99d',
        fillOpacity: 0.95,
      })
        .bindPopup(`<strong>${escapeHtml(cityName || 'Destination')}</strong><br/>Radar Center`)
        .addTo(layer);
      bounds.push([center.lat, center.lon]);
    }

    (hotels || []).forEach((h) => {
      if (!Number.isFinite(h?.lat) || !Number.isFinite(h?.lon)) return;
      const price = h.est_cost_inr ? `INR ${Number(h.est_cost_inr).toLocaleString('en-IN')}/nt` : '';
      L.circleMarker([h.lat, h.lon], {
        radius: 6,
        color: '#0f172a',
        weight: 1.5,
        fillColor: '#0284c7',
        fillOpacity: 0.85,
      })
        .bindPopup(
          `<strong>${escapeHtml(h.name)}</strong><br/>${escapeHtml(h.locality || '')}${price ? `<br/>${escapeHtml(price)}` : ''}`
        )
        .addTo(layer);
      bounds.push([h.lat, h.lon]);
    });

    (liveHotels || []).forEach((h) => {
      if (!Number.isFinite(h?.lat) || !Number.isFinite(h?.lon)) return;
      const price = h.price_per_night_inr
        ? `INR ${Number(h.price_per_night_inr).toLocaleString('en-IN')}/nt`
        : '';
      L.circleMarker([h.lat, h.lon], {
        radius: 7,
        color: '#064e3b',
        weight: 2,
        fillColor: '#10b981',
        fillOpacity: 0.9,
      })
        .bindPopup(
          `<strong>${escapeHtml(h.name)}</strong><br/>${escapeHtml(h.hotel_class || 'Live Rate')}${price ? `<br/>${escapeHtml(price)}` : ''}`
        )
        .addTo(layer);
      bounds.push([h.lat, h.lon]);
    });

    (flights || []).forEach((f) => {
      if (!Number.isFinite(f?.lat) || !Number.isFinite(f?.lon)) return;
      L.circleMarker([f.lat, f.lon], {
        radius: 5,
        color: '#ffffff',
        weight: 1.5,
        fillColor: '#dc2626',
        fillOpacity: 0.9,
      })
        .bindPopup(
          `<strong>${escapeHtml(f.callsign)}</strong> (${escapeHtml(f.airline || '')})<br/>${escapeHtml(f.status || '')}`
        )
        .addTo(layer);
      bounds.push([f.lat, f.lon]);
    });

    if (bounds.length > 1) {
      map.fitBounds(bounds, { padding: [28, 28], maxZoom: 13 });
    } else if (bounds.length === 1) {
      map.setView(bounds[0], 11);
    }
  }, [center, cityName, hotels, liveHotels, flights]);

  return (
    <div className="bg-white border border-hairline rounded-2xl p-4 shadow-xs space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="caption-mono font-bold text-black">LIVE OPENSTREETMAP RADAR</span>
          <span className="text-[11px] font-mono text-black/50">
            {cityName || 'Destination'} · No API key
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-3 text-[11px] font-mono text-black/60">
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2.5 rounded-full bg-[#0284c7] inline-block border border-[#0f172a]" />
            OSM Stays
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2.5 rounded-full bg-[#10b981] inline-block border border-[#064e3b]" />
            Live INR Rates
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2.5 rounded-full bg-[#dc2626] inline-block border border-black/20" />
            Aircraft
          </span>
        </div>
      </div>
      <div
        ref={containerRef}
        className="w-full h-72 rounded-xl border border-hairline overflow-hidden z-0"
      />
    </div>
  );
}
