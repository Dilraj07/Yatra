# Yatra — Viva Presentation & Demonstration Guide

> **Course:** Database Management Systems (`CD252IA`)  
> **Institution:** RV College of Engineering · Dept. of CSE (AIML)  
> **Team:** Aarush Luthra (`1RV24CI004`), Arya Wadhwa (`1RV24CI023`), Dilraj Singh (`1RV24CI032`)

---

## 0. Before the Demo

```bash
bash start_demo.sh --fresh
```

This erases the local Yatra data and loads the demo trip with dates about a month ahead. Leave out `--fresh` to keep saved trips. The script prints the address to open.

- Needs internet for the AI planner, weather and fare search. Without an AI key the planner still works from built-in rules and says so.
- With Razorpay **test** keys in `.env`, checkout opens Razorpay's own window. Without keys it shows a practice checkout. No real money moves either way.
- Sign in as Dilraj in one window and as Arya in a private window, so both can vote.

---

## 1. Five-Minute Presentation Script

### 🕒 Minute 0:00 – 1:00: Problem & Architecture (Aarush Luthra)
* **The Problem**: Conventional group travel planning relies on chat apps, informal consensus, and one person fronting money. AI travel agents (LLMs) can plan itineraries, but LLMs hallucinate prices, schedules, and capacity, leading to financial disputes.
* **Our Core Philosophy**: **Clear division of authority**.
  * The LLM behaves as an **untrusted creative agent** that extracts intent and drafts itineraries.
  * **PostgreSQL 16 is the final authority** enforcing human quorum, row locks, double-entry financial invariants, and atomicity.

### 🕒 Minute 1:00 – 2:30: Relational Schema & 4 Database Invariants (Arya Wadhwa)
* **3NF / BCNF Normalization**: 32 tables: 18 core relations in 3NF/BCNF (trips, members, itineraries, votes, ledger, bookings, capacity slots), plus chat, invitations, tasks and payments added by later migrations.
* **4 Database-Enforced Invariants**:
  1. **DEFERRABLE Quorum Trigger (`trg_enforce_itinerary_quorum`)**: An itinerary cannot become `APPROVED` or `CONFIRMED` until the trip's share of members (60% in the demo, so 2 of 3) has voted to approve. Checked at `COMMIT`.
  2. **Row-Level Capacity Locking (`SELECT ... FOR UPDATE` + `CHECK`)**: Prevents overselling limited-capacity attraction slots.
  3. **Zero-Sum Double-Entry Ledger (`trg_enforce_balanced_ledger_on_entry` and `trg_enforce_balanced_ledger_on_expense`)**: Guarantees $\sum \text{Debit} - \sum \text{Credit} = 0$.
  4. **GiST Exclusion Constraint (`excl_leg_participant_no_overlap`)**: Uses `tstzrange` to mathematically prevent any traveler from having overlapping itinerary time blocks.

### 🕒 Minute 2:30 – 4:00: Live Demo & Razorpay Gateway (Dilraj Singh)
* **Live Demo Sequence** (Dilraj's window unless it says otherwise):
  1. **Chat**: send `@copilot plan a relaxed 4 day Agra trip with forts and the Taj at night, under 60000`. The reply shows travel from each person's own city, a hotel, daily stops and the total.
  2. **Itinerary**: tick **Demo: force a time clash** and press **Make a plan**. The steps list shows PostgreSQL refusing the overlap (`23P01`) and the planner moving the stop. Then press **Start vote**.
  3. **Approvals**: Dilraj approves, then Arya approves in the other window. Press **Finish vote**.
  4. **Bookings & Pay**: under **Rehearse a failed booking** press **Run it**. Finished steps are undone and seats released. Then **Pay for everyone and book**.
  5. **Expenses**: the two others now each owe Dilraj their share.
  6. **Activity log**: **Changes** shows each row the database recorded. **Test the rules** has one button per invariant. The quorum and overlap tests need a plan still being voted on, so show those two during step 3, before anyone else approves.

### 🕒 Minute 4:00 – 5:00: Conclusion & Production Scaling (Team)
* Summary of how this bridges academic relational theory with modern multi-agent systems and fintech.

---

## 2. Top 10 Viva Questions & Exact Answers

### Q1: Why use a `DEFERRABLE INITIALLY DEFERRED` constraint trigger for Quorum instead of a standard trigger?
**Answer**: In group booking, inserting the final batch of votes and updating the trip status often happens within the same transaction block (`BEGIN ... UPDATE status ... INSERT votes ... COMMIT`). A standard trigger fires immediately on `UPDATE status` and would fail because the vote rows haven't been inserted yet. A `DEFERRABLE` trigger postpones validation to the `COMMIT` boundary, ensuring all transactional changes are present before validation.

### Q2: What is an `EXCLUDE USING gist` constraint and why can't a `UNIQUE` constraint do this?
**Answer**: A standard `UNIQUE` constraint only checks scalar equality ($a = b$). Time ranges require checking for **overlap** ($[\text{start}_1, \text{end}_1] \ \&\& \ [\text{start}_2, \text{end}_2]$). Using the `btree_gist` extension, PostgreSQL builds a Generalized Search Tree (GiST) index that enforces:
$$\text{traveler\_id WITH } = , \quad \text{time\_block WITH } \&\&$$
If an overlap occurs, PostgreSQL rejects it at the storage engine level with SQLSTATE `23P01 (EXCLUSION_VIOLATION)`.

### Q3: How do you prevent overbooking when two users buy tickets simultaneously?
**Answer**: We use pessimistic concurrency control. In `trg_sync_capacity_slot_seats`, before updating seat counts, we execute:
```sql
SELECT capacity_total, seats_taken FROM capacity_slot WHERE slot_id = NEW.slot_id FOR UPDATE;
```
This acquires an exclusive row lock. The second transaction blocks until the first completes. A declarative `CHECK (seats_taken <= capacity_total)` ensures that if capacity is exceeded, PostgreSQL throws an exception.

### Q4: Why implement a Double-Entry Ledger in the database?
**Answer**: Single-entry expense logs allow rounding errors and balance mismatches. Under double-entry accounting, every expenditure creates equal and opposite debit and credit entries. Our deferred trigger verifies that across any trip:
$$\sum \text{amount} = 0$$
No money can be created or lost due to software glitches or AI hallucination.

### Q5: What is the Saga Pattern and why not use 2-Phase Commit (2PC)?
**Answer**: 2PC needs every participant to hold locks until all agree. Airlines, hotels and payment gateways do not offer that. A **saga** runs local steps, each with a compensating step:
$$\text{Hold seats} \rightarrow \text{Book flights} \rightarrow \text{Book hotel} \rightarrow \text{Attach payment}$$
If a step fails, the finished ones are undone newest first: cancel hotel, cancel flights, release seats. A group payment is refunded. Shares already paid stay as credit for the next attempt. Flight and hotel suppliers are simulated in this project.

### Q6: Why use a Hybrid RDBMS + NoSQL architecture?
**Answer**: 
* **PostgreSQL (RDBMS)**: Handles structured, ACID-critical data (ledger, votes, capacity slots, payments).
* **MongoDB / JSONB (NoSQL)**: Handles unstructured, fast-evolving data (raw LLM conversation history, third-party API response snapshots, exploratory draft itineraries).

### Q7: What SQLSTATE error codes does your system handle?
* `23P01`: exclusion violation (a traveller in two places at once).
* `23514`: check violation (more seats than the slot holds).
* `P0001`: quorum not met.
* `P0002`: an expense whose ledger entries do not sum to zero.

### Q8: How does the AI planner self-correct when the database rejects an insert?
**Answer**: The model only suggests activities. Python checks every suggestion first: the ticket slot must exist, the place must be in the right city, and the time must be free. Each stop is then inserted under a `SAVEPOINT`. If PostgreSQL raises `23P01`, we roll back to the savepoint, read which stop is in the way, move the new one to the next free time and try again, up to 8 times. The attempts are shown on screen and saved in MongoDB.

### Q9: What happens if payment succeeds on Razorpay but the network disconnects before confirmation?
**Answer**: Razorpay also calls our webhook. We check its HMAC signature and mark the payment `CAPTURED` once, whichever arrives first; a repeat is ignored. Every booking step has a unique idempotency key, and a booking interrupted by a restart is undone after 10 minutes so it cannot hold seats forever. The webhook needs a public address, so on a laptop only the browser confirmation is used.

### Q10: How does this prototype compare to commercial products (Hopper, Airbnb)?
**Answer**: Commercial products complement our database authority model with:
1. **Durable workflow engines (Temporal.io / Cadence)** to survive server crashes midway through multi-step sagas.
2. **Multi-party escrow pooling (Razorpay Route)** where each traveler pays their individual share through separate UPI links before the atomic vendor commit is triggered.

---

## 3. Quick psql Verification Commands

To demonstrate the database directly in the terminal for the evaluator:

```bash
# Connect to the database
docker compose exec postgres psql -U yatra -d yatra_db
```

```sql
-- 1. All tables
\dt

-- 2. The GiST exclusion constraint
\d leg_participant

-- 3. The deferred quorum trigger
SELECT tgname, tgdeferrable, tginitdeferred FROM pg_trigger WHERE tgname = 'trg_enforce_itinerary_quorum';

-- 4. Every trip's ledger sums to zero
SELECT trip_id, SUM(amount_inr) AS net_balance FROM ledger_entry GROUP BY trip_id;

-- 5. Which monthly partition the audit rows went to
SELECT tableoid::regclass AS partition, COUNT(*) FROM audit_log GROUP BY 1;
```
