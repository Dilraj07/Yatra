from datetime import datetime
from typing import Any

from app.core.db import get_pg_conn
from app.core.exceptions import ConflictError, NotFoundError


def list_suppliers() -> list[dict[str, Any]]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM supplier ORDER BY supplier_id ASC")
            return cur.fetchall()


def list_pois() -> list[dict[str, Any]]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT p.*, s.name AS supplier_name, s.kind AS supplier_kind "
                "FROM poi p LEFT JOIN supplier s ON s.supplier_id = p.supplier_id "
                "ORDER BY p.poi_id ASC"
            )
            return cur.fetchall()


def create_poi(
    supplier_id: int | None,
    name: str,
    city: str,
    lat: float,
    lon: float,
    capacity_managed: bool,
    description: str,
) -> dict[str, Any]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO poi (supplier_id, name, city, lat, lon, capacity_managed, description) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *",
                (supplier_id, name, city, lat, lon, capacity_managed, description),
            )
            row = cur.fetchone()
            conn.commit()
            return row


def list_slots(include_past: bool = False) -> list[dict[str, Any]]:
    """Slots that can still be booked; include_past also returns the ones already over."""
    with get_pg_conn() as conn:
        return conn.execute(
            "SELECT * FROM slot_availability WHERE %s OR window_start > NOW() ORDER BY window_start, slot_id",
            (include_past,),
        ).fetchall()


def create_slot(
    poi_id: int,
    circuit: str,
    window_start: datetime,
    window_end: datetime,
    capacity_total: int,
    price_inr: float,
) -> dict[str, Any]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO capacity_slot (poi_id, circuit, entry_window, capacity_total, seats_taken, price_inr) "
                "VALUES (%s, %s, tstzrange(%s, %s), %s, 0, %s) "
                "RETURNING slot_id, poi_id, circuit, lower(entry_window) AS window_start, "
                "upper(entry_window) AS window_end, capacity_total, seats_taken, price_inr",
                (poi_id, circuit, window_start, window_end, capacity_total, price_inr),
            )
            row = cur.fetchone()
            conn.commit()
            return row


def list_holds(limit: int = 50) -> list[dict[str, Any]]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT sh.*, cs.circuit, p.name AS poi_name, p.city AS poi_city, "
                "i.trip_id, t.title AS trip_title "
                "FROM slot_hold sh "
                "JOIN capacity_slot cs ON cs.slot_id = sh.slot_id "
                "JOIN poi p ON p.poi_id = cs.poi_id "
                "LEFT JOIN itinerary_leg il ON il.leg_id = sh.leg_id "
                "LEFT JOIN itinerary i ON i.itinerary_id = il.itinerary_id "
                "LEFT JOIN trip t ON t.trip_id = i.trip_id "
                "ORDER BY sh.hold_id DESC LIMIT %s",
                (limit,),
            )
            return cur.fetchall()


def list_trip_holds(trip_id: int) -> list[dict[str, Any]]:
    with get_pg_conn() as conn:
        return conn.execute(
            """
            SELECT sh.*, cs.circuit, cs.price_inr, p.name AS poi_name
            FROM slot_hold sh LEFT JOIN itinerary_leg l ON l.leg_id = sh.leg_id
            LEFT JOIN itinerary i ON i.itinerary_id = l.itinerary_id
            JOIN capacity_slot cs ON cs.slot_id = sh.slot_id JOIN poi p ON p.poi_id = cs.poi_id
            WHERE i.trip_id = %s OR (i.trip_id IS NULL AND EXISTS (
                SELECT 1 FROM chat_plan_action pa WHERE pa.hold_id = sh.hold_id AND pa.trip_id = %s
            )) ORDER BY sh.hold_id DESC
            """, (trip_id, trip_id),
        ).fetchall()


def list_trip_slots(trip_id: int) -> list[dict[str, Any]]:
    with get_pg_conn() as conn:
        return conn.execute(
            """
            SELECT availability.*, l.leg_id, l.title AS leg_title, i.version AS itinerary_version
            FROM itinerary_leg l JOIN itinerary i USING (itinerary_id)
            JOIN slot_availability availability ON availability.slot_id = l.slot_id
            WHERE i.itinerary_id = (
                SELECT itinerary_id FROM itinerary WHERE trip_id = %s
                ORDER BY status = 'CONFIRMED' DESC, status = 'APPROVED' DESC, version DESC LIMIT 1
            )
            ORDER BY availability.window_start, l.leg_id
            """, (trip_id,),
        ).fetchall()


def create_hold(slot_id: int, seats: int, leg_id: int | None) -> dict[str, Any]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT lower(entry_window) <= NOW() AS started FROM capacity_slot WHERE slot_id = %s", (slot_id,)
            )
            slot = cur.fetchone()
            if not slot:
                raise NotFoundError("Ticket slot not found.")
            if slot["started"]:
                raise ConflictError("This ticket slot has already started. Pick a later one.")
            if leg_id is not None:
                cur.execute(
                    "SELECT 1 FROM slot_hold WHERE leg_id = %s AND "
                    "(state = 'CONFIRMED' OR (state = 'HELD' AND held_until > NOW()))",
                    (leg_id,),
                )
                if cur.fetchone():
                    raise ConflictError("Seats are already reserved for this activity.")
            cur.execute(
                "INSERT INTO slot_hold (slot_id, leg_id, seats, state) "
                "VALUES (%s, %s, %s, 'HELD') RETURNING *",
                (slot_id, leg_id, seats),
            )
            row = cur.fetchone()
            conn.commit()
            return row


def release_hold(hold_id: int) -> dict[str, Any] | None:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE slot_hold SET state = 'RELEASED' WHERE hold_id = %s RETURNING *", (hold_id,))
            row = cur.fetchone()
            conn.commit()
            return row


def expire_stale_holds() -> list[int]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE slot_hold SET state = 'EXPIRED' "
                "WHERE state = 'HELD' AND held_until < NOW() RETURNING hold_id"
            )
            ids = [r["hold_id"] for r in cur.fetchall()]
            conn.commit()
            return ids


# Everyday chat words that say nothing about which place is meant.
_SEARCH_FILLER = frozenset(
    "@copilot @agent add all and are book can for from going group hold include let "
    "like our place plan please schedule see seats spot the ticket tickets trip "
    "visit visiting want wants will with would".split()
)


def search_pois_and_slots(
    query_text: str = "",
    city: str | None = None,
    min_seats: int = 1,
) -> list[dict[str, Any]]:
    """Find matching POIs and their available capacity slots."""
    pois = list_pois()
    slots = list_slots()
    q_tokens = [tok for tok in (query_text or "").lower().replace(",", " ").split() if len(tok) >= 3 and tok not in _SEARCH_FILLER]
    if (query_text or "").strip() and not q_tokens:
        return []
    city_l = (city or "").strip().lower()

    slots_by_poi: dict[int, list[dict[str, Any]]] = {}
    for s in slots:
        rem = s.get("seats_remaining")
        if rem is None:
            rem = int(s.get("capacity_total", 0)) - int(s.get("seats_taken", 0))
        slot_copy = {**s, "seats_remaining": int(rem)}
        slots_by_poi.setdefault(int(s["poi_id"]), []).append(slot_copy)

    scored: list[tuple[int, dict[str, Any]]] = []
    for p in pois:
        pid = int(p["poi_id"])
        p_slots = [s for s in slots_by_poi.get(pid, []) if s["seats_remaining"] >= min_seats]
        haystack = " ".join([
            str(p.get("name") or ""),
            str(p.get("city") or ""),
            str(p.get("description") or ""),
            " ".join(str(s.get("circuit") or "") for s in slots_by_poi.get(pid, [])),
        ]).lower()

        if city_l and city_l not in str(p.get("city") or "").lower() and city_l not in haystack:
            continue

        score = 0
        for tok in q_tokens:
            if tok in str(p.get("name") or "").lower():
                score += 4
            elif tok in str(p.get("city") or "").lower():
                score += 3
            elif tok in haystack:
                score += 1

        if q_tokens and score == 0:
            continue
        scored.append((score, {**p, "available_slots": p_slots}))

    scored.sort(key=lambda item: (-item[0], int(item[1]["poi_id"])))
    return [item[1] for item in scored]

