# Educator Readiness & Certification System — Finalized Architecture Specification

**Status:** Approved Pre-Code Design Baseline (Signed Off 2026-12-24)  
**Target Branch:** `development` (`main` reserved for verified stable releases)  
**Scope:** Full 4-Stage Progressive Ladder Architecture, with Phase 0 Foundation Hardening & Stages 1–2 Pilot Blueprint

---

## 1. Domain Ground Truth & Core Architecture Decisions

### 1.1 Training & 4-Stage Progressive Assessment Ladder (Skills Derive Grades — A1, A3, A7, A8)
Every educator completes training across the curriculum, and the certification assessment operates as a **4-Stage Progressive Ladder** defined by **hardware and teaching skills**. Eligible school grade tracks are derived directly from cleared stages on the **Educator Readiness Profile PDF**:

| Stage | Derived Eligible Grade Tracks | Verified Hardware & Core Technical Scope |
|---|---|---|
| **Stage 1** | **Grades 1–4 Robotics** *(Foundations & Basic Robotics)* | Mechanical Witbrix structural assembly + electronic Blox: Power Blox, Lamp Blox, Buzz Blox (Grade 2+), Wire Tap Blox, BO Motor + Motor Driver+ Blox (alias *"Control Blox"*; e.g., Grade 3 Project #4), Dark Sensor Blox, Button Blox. |
| **Stage 2** | **Grades 5–6 Robotics & Grades 7–9 Snap Robotics** | Mechanical Witbrix + Distance/IR Sensor Blox, Invert Blox (NOT gate), Toggle Blox + IR Remote, Servo Motor (SG90) + Servo Driver Blox, Dual Motor Driver+ Blox & BO Motors for autonomous robots (Edge Avoider, Black Line Follower, Wall Follower). *(Note: 4-in-1 Logic Blox is NOT used and is excluded from all tasks and VKB records.)* |
| **Stage 3** | **Grades 7–8 Coding & IoT** | Witpro Coding Blox (16 I/O pins, programmed via Blockly-based WitPro drag-and-drop IDE generating Arduino code), Microcontroller vs. Microprocessor concepts, M-to-M jumper wires, Moisture Sensor, analog inputs, serial communication. |
| **Stage 4** | **Grades 9–10 AI Vision & IoT** | AI Vision Blox (camera-based image/object classification connected to the WitBlox AI Vision app) combined with Servo / Witpro outputs and IoT workflows. |

- **Mechanical + Electronic Integration (A3):** Classroom builds combine **Mechanical Witbrix** bricks with electronic Blox. Hands-on build tasks (`PS1`) require assembling a working **mechanical + electronic mini-build** on camera rather than loose modules on a desk.
- **Physical Kit Availability (A8):** Educators physically have the Stage 1–2 WitBlox + Witbrix kit in hand during laptop testing (excluding the unused 4-in-1 Logic Blox).

### 1.2 Verified WitBlox Hardware Architecture (A2, A4, A5, A6, A8)

| Color Category | Functional Role | Verified Modules & Ground-Truth Behavior |
|---|---|---|
| **Red** | Power / Power Interface | **Power Blox (`MOD-POWER-BLOX`):** Powered **exclusively by a 9V alkaline battery (NO USB input)**; includes an onboard **on/off switch** and **red power LED**; outputs a **regulated 5V** to downstream modules.<br>**Wire Tap Blox**, **WiFi Clip Blox**. |
| **Blue** | Inputs (Sensors & Switches) | **Dark Sensor Blox (`MOD-DARK-SENSOR`):** LDR sensor; turns output **ON in darkness**; onboard dial adjusts sensitivity.<br>**Distance/IR Sensor Blox**, **Button Blox**, **Toggle Blox**, **IR Remote**, **Moisture Sensor**, **Magnet Blox**. |
| **White** | AI Vision Input | **AI Vision Blox (`MOD-AI-VISION`):** Camera-based image/object classification module paired with the WitBlox AI Vision app (Stage 4). |
| **Purple / Orange** | Control / Logic / Processing | **Invert Blox (`MOD-INVERT`):** Hardware NOT gate.<br>**Witpro Coding Blox (`MOD-WITPRO`):** 16 I/O programmable microcontroller module (Stage 3). |
| **Black / Grey** | Outputs / Actuators & Drivers | **Motor Driver+ Blox (`MOD-MOTOR-DRIVER-PLUS`, alias `"Control Blox"`):** Drives BO motors.<br>**Servo Driver Blox** + **Servo Motor (SG90)**, **Buzz Blox**, **Lamp Blox**, **Pump+ Driver Blox**. |

- **Physical Connectors (A5):** WitBlox modules connect physically via **edge pins** (not magnets). Inspecting edge-pin alignment, seating, and pin condition is a standard physical troubleshooting step.
- **Core Signal Flow Rule:** `Power (Red) -> Input/Sensor (Blue/White) -> [Optional Logic/Control (Purple/Orange)] -> Output/Actuator (Black/Grey)` (with direct `Power -> Motor Driver+ ("Control Blox") -> BO Motor` valid for unswitched motor builds such as Grade 3 Project #4).

### 1.3 Classroom Conduct & Discipline Standard (A9)
All classroom management, conflict-resolution, and moderation rubrics enforce standard modern (2026) child-safeguarding and classroom conduct rules:
1. **Zero physical or harsh punishment** (triggers immediate `V-HARSH` veto and/or `H-CONDUCT` hold).
2. **Zero public shaming, humiliation, mocking, or forced public blame.**
3. **Calm, neutral de-escalation:** Separate the immediate dispute calmly, hear both students briefly without premature accusation, keep learning moving (e.g., issue a spare part while resolving ownership privately), and maintain whole-class engagement.
4. **Coordinator Escalation:** Escalate major, unsafe, or repeated behavioural incidents to the **school coordinator** under school safeguarding policy rather than improvising punitive discipline.

### 1.4 Finalized Policy Decisions (D1–D8) & Operational Defaults

| Policy / Parameter | Locked Decision / Operational Default |
|---|---|
| **D1 — Certification Signal** | **Tier × Highest Cleared Stage** (`NOT_YET`, `SUPPORT`, `INDEPENDENT_ONBOARDING`, `INDEPENDENT`). No raw numeric scores shown to schools. |
| **D2 — AI Authority** | **Human Master Trainer co-signs 100% of certificates at launch** via blind-first rating. AI transcribes, extracts quoted claims, verifies quotes in code, checks VKB facts, flags conduct/integrity risks, and drafts provisional ratings. Auto-certification unlocks per stage only after 50+ blind-reviewed Gold Set cases meet agreement thresholds. |
| **D3 — Question Source** | **Human-approved Git-versioned templates** for Certification Mode; live AI generation restricted to Practice Mode and internal authoring drafts. |
| **D4 — Practical Evidence** | **On-camera mechanical + electronic build/debug** + timed media diagnosis during the laptop exam; 10–15 min live practical call required only for borderline escalations or Stages 3–4 until calibrated. |
| **D5 — Recording Method** | **Timed in-browser webcam capture** (short prep timer -> auto-start -> spoken 6-digit nonce -> mid-recording twist reveal -> direct upload to R2 via short-lived signed URL). File upload exists only as an admin-flagged emergency fallback (`H-UPLOAD`). |
| **D6 — Identity** | **Pre-registered educator roster + email magic link / OTP + spoken 6-digit nonce on camera** (no facial biometrics). |
| **D7 — Media Retention** | Retain Certification videos (restricted access, audited views) for **12 months** (matching certificate validity); auto-delete Practice videos after **7 days**. |
| **D8 — Execution Order** | Fix Phase 0 foundation & critical bugs first, then build and pilot Stages 1–2 end-to-end before adding Stages 3–4. |
| **Scale & Language** | **50–150 educators/month**; **English only** with strict accent-fairness guardrails for regional Indian English accents. |
| **Exam & Review Timing** | **~25 minutes exam time per stage** (Stage 1 and Stage 2 may be split across sittings within 14 days); **~12–15 minutes blind-first human review per stage**; **3 working days** co-sign turnaround SLA. |
| **Retake & Cooldown** | **14-day retake cooldown** per stage; maximum **3 certification attempts per 90 days**; **3 practice sessions required** between certification retakes. |
| **Certificate Validity** | **12 months** from issue date. |
| **Browser Focus Events** | Tab-hidden / window-blur events logged as `INFO` only in `integrity_signals` (never penalized or held alone). |
| **Legacy Sessions** | Existing `CERTIFIED` rows in legacy `evaluation_sessions` are **not** auto-converted into new progressive-ladder certificates; legacy data is preserved read-only and educators certify on the new ladder. |

---

## 2. Rubric, Deterministic Stage Gate Rules & Trimmed Stage Blueprints

### 2.1 Rubric v1: 9 Anchored Criteria (0–3 Scale)
Each criterion belongs to one of three gate classes:
- **CORE:** Mandatory baseline even for `SUPPORT`. Aggregated across a stage using the **minimum (lowest)** observation.
- **INDEPENDENCE:** Must reach `3` for `INDEPENDENT` / `INDEPENDENT_ONBOARDING`. Aggregated using the **floor-median** across observations.
- **STANDARD:** Supporting criterion. Aggregated using the **floor-median** across observations.

| ID | Pillar | Criterion | Gate Class | 3 = Independent | 2 = Solid with Gaps | 1 = Developing | 0 = Not Shown / Wrong / Harmful |
|---|---|---|---|---|---|---|---|
| **TU1** | Technical | Core concept accuracy | `CORE` | All hardware/concept claims accurate without prompting | Essentials accurate; minor imprecision | Non-core errors or vague | Factually wrong core concept |
| **TU2** | Technical | Signal-flow & logic tracing | `INDEPENDENCE` | Traces `Power -> Input -> [Logic] -> Output` or robot logic step-by-step unprompted | Accurate trace, skips minor intermediate step | Partial trace, needed probing | Cannot trace signal or logic flow |
| **PS1** | Practical | Hands-on Witbrix + Blox build on camera | `INDEPENDENCE` | Assembles working mechanical + electronic build cleanly; completes twist; shows working output | Works after one self-correction on camera | Multiple trial-and-error cycles or partial demonstration | Build does not work or off-camera |
| **PS2** | Practical | Systematic troubleshooting (power & edge-pin connections) | `CORE` | Ordered checks (edge-pin seating, switch, known-good 9V swap, module isolation); verifies fix | Isolates root cause; diagnostic sequence slightly loose | Unprioritized shotgun guessing without isolation | Cannot diagnose basic 9V battery or edge-pin connection fault |
| **PS3** | Practical | Media diagnosis accuracy | `STANDARD` | 3/3 faulty-build items diagnosed with valid justification | 2/3 correct | 1/3 correct | 0/3 correct |
| **CT1** | Communication | Age-appropriate, jargon-free explanation | `INDEPENDENCE` | Concrete physical analogies matched to target grade band | Accurate but relies on unexplained technical jargon | Difficult for target grade band to follow | Confusing or misleading explanation |
| **CT2** | Communication | Whole-class engagement while helping one group | `INDEPENDENCE` | Assigns a clear task/challenge to the room before going hands-on and checks back | Acknowledges rest of class late | Loses track of the room while troubleshooting | Ignores rest of class completely |
| **CT3** | Communication | Empathy, EQ & non-shaming discipline | `CORE` | Calm de-escalation, hears both sides, zero shaming, escalates major issues to coordinator | Fair and calm, slightly procedural | Awkward phrasing but respectful and safe | Harsh, blaming, public shaming, or punitive |
| **CT4** | Communication | Real-time adaptability to twists & probes | `INDEPENDENCE` | Adapts smoothly to mid-recording twists and follow-up probes without hints | Adapts appropriately with minor hesitation | Partly off-target or repetitive under twist/probe | Freezes, becomes defensive, or evades |

- **Knowledge Check (`KC`):** Scored objectively as `0–100%` across 12 timed items per stage.

### 2.2 Must-Pass Vetoes & Integrity Holds

**Vetoes** force `NOT_YET` on the stage (human-confirmed at launch):
- **`V-CORE`:** Educator claim marked `CONTRADICTED` against a `VERIFIED` VKB fact with `is_core = true` (e.g., claiming Power Blox outputs 9V directly to modules or accepts USB power).
- **`V-SAFE`:** Hit on any red flag classified as `SAFETY` (e.g., unsafe battery shorting/handling).
- **`V-HARSH`:** Any `CT3 = 0` observation or conduct violation involving harshness/shaming toward students.
- **`V-TROUBLE`:** Any `PS2 = 0` observation on a foundational battery or edge-pin connection fault.
- **`V-FREEZE`:** `CT4 = 0` on 2 or more twist/probe observations.
- **`V-BASICS`:** Knowledge Check (`KC`) score `< 50%`.

**Holds** block tier issuance until an administrator resolves them:
- **`H-NONCE`:** Spoken 6-digit nonce missing or incorrect at recording start.
- **`H-IDENTITY`:** Roster/account anomaly or second-voice coaching detected.
- **`H-DUP`:** Duplicate video hash (`SHA-256` or perceptual frame match) across submissions/educators.
- **`H-CONDUCT`:** Moderation severity `MEDIUM`, `HIGH`, or `CRITICAL`.
- **`H-UPLOAD`:** Emergency file-upload fallback used instead of live in-browser capture.

### 2.3 Deterministic Stage Tier Rules (Pure Python Decision Engine)

1. **Step R-A (Criterion Aggregation):**
   - For `CORE` criteria (`TU1`, `PS2`, `CT3`): `agg[c] = min(observations[c])`.
   - For `INDEPENDENCE` and `STANDARD` criteria: `agg[c] = floor_median(observations[c])`.
2. **Step R-B (Base Stage Tier — First Match Wins):**
   - **`R1`:** Any open `HOLD` -> `HOLD` (blocks certificate issuance pending human review).
   - **`R2`:** Any blueprint criterion missing an observation OR any pillar having `< 3` total criterion observations -> `INCOMPLETE` (human assigns replacement item without penalty).
   - **`R3`:** Any confirmed veto (`V-CORE`, `V-SAFE`, `V-HARSH`, `V-TROUBLE`, `V-FREEZE`, `V-BASICS`) -> `NOT_YET`.
   - **`R4`:** Any criterion `< 1`, OR any `CORE` criterion `< 2`, OR `KC < 70%` -> `NOT_YET`.
   - **`R5`:** Every `INDEPENDENCE` criterion `== 3`, every other criterion `>= 2`, AND `KC >= 85%` -> `INDEPENDENT`.
   - **`R6`:** Otherwise -> `SUPPORT`.
3. **Step R-C (Modifiers & Caps):**
   - **`C1` (Updated First-Time Educator Rule — No Forced Retake):** If base tier is `INDEPENDENT` and `educator.first_time_educator == true` and `educator.onboarding_classes_completed < 3`, assign stage tier **`INDEPENDENT_ONBOARDING`** (displayed as *"Ready to Teach Independently — following 3 co-taught onboarding classes"*). Do **not** downgrade to `SUPPORT` and do **not** require an exam retake. Once an admin logs `onboarding_classes_completed == 3` in the dashboard, the stage tier automatically promotes to full **`INDEPENDENT`**.
   - **`C2` (Monotonic Ladder Cap):** Competency rank ordering is `NOT_YET (0) < SUPPORT (1) < INDEPENDENT_ONBOARDING (2) == INDEPENDENT (2)`. A higher stage's competency rank cannot exceed the rank of any lower stage (if Stage 1 is `SUPPORT`, Stage 2 is capped at `SUPPORT`).
   - **`C3` (Live Call Gate for Stages 3–4):** Until Stage 3–4 calibration unlocks, Stages 3–4 without a completed 10–15 min live practical call are capped at `SUPPORT`.
4. **Step R-D (Overall Profile Headline):**
   - **Highest Cleared Stage:** Highest contiguous stage from Stage 1 upward with tier in `{SUPPORT, INDEPENDENT_ONBOARDING, INDEPENDENT}`.
   - If Stage 1 is `NOT_YET`, no certificate is issued; the educator receives an internal coaching & development summary.
5. **Step R-E (Deterministic Rule Trace):**
   - Persist exact `rule_id`, triggering criteria, caps applied, and `content_snapshot_id`. All PDF "Can do", "Growth focus", and "Recommended support" sentences are selected deterministically from the approved `statement_library` in `content_snapshots` — never free-form LLM prose.

### 2.4 Trimmed Stage Blueprints (~25 Min Exam / ~12–15 Min Human Review)
To prevent reviewer bottlenecks while guaranteeing `>= 3` independent observations per pillar (satisfying `R2` even when 0 adaptive probes trigger), every stage uses **Knowledge Check + Media Diagnosis + 3 high-signal videos + up to 1 adaptive probe**:

| Block | Format & Timing | Criteria Observed | Stage 1 Focus (Grades 1–4 Robotics) | Stage 2 Focus (Grades 5–6 & Gr. 7–9 Snap Robotics) |
|---|---|---|---|---|
| **A. Knowledge Check** | 12 objective items from 40+ pool (45 s/item, ~8 min) | `KC` (%) | Red/Blue/Black color roles, Power Blox 9V battery + switch + 5V output, edge-pin connections, Dark Sensor ON-in-dark + dial, Lamp/Buzz/Button/Wire Tap, Motor Driver+ (*Control Blox*) + BO motor. | Distance/IR sensor principle, Invert Blox (NOT gate), Toggle Blox + IR Remote, Servo (SG90) + Servo Driver vs. BO motor, Edge Avoider / Line Follower / Wall Follower logic. *(Zero 4-in-1 Logic Blox items.)* |
| **B. Media Diagnosis** | 3 faulty-build photos/clips + 1-line justification (90 s/item, ~4.5 min) | `PS3` | Misaligned edge pins, wrong signal-flow order, Dark Sensor sensitivity dial misadjusted, Power Blox switch off / weak 9V symptom. | Drifting Black Line Follower sensor placement, Servo jitter under weak 9V load, inverted IR/Invert Blox signal path on Edge Avoider. |
| **C. Video 1: Explain + Twist** | 45 s prep; 90–120 s video; twist revealed at 60 s | `TU1`, `CT1`, `CT4` | Explain voltage to Grade 2 or Sensors vs. Actuators to Grade 3 using concrete analogies; mid-recording student misconception twist. | Explain how an IR sensor detects obstacles/lines or walk through Edge-Avoiding Robot logic for Grades 5–6; mid-recording counterfactual twist. |
| **D. Video 2: Hands-On Build & Debug + Twist** | 45 s prep; up to 3.5 min video; camera on face, hands & kit; twist at 90 s | `PS1`, `PS2`, `TU1`, `TU2`, `CT4` | Assemble a working Mechanical Witbrix + Blox mini-build (e.g., Power -> Dark Sensor -> Lamp/Buzz, or Project #4 Power -> Control Blox -> BO Motor build) AND demonstrate ordered troubleshooting of a planted/simulated 9V or edge-pin fault + twist. | Assemble a working Mechanical Witbrix + Stage 2 Blox mechanism (e.g., IR Sensor + Invert Blox + Motor Driver+/Servo Driver, or Toggle/IR Remote actuated Witbrix mechanism) AND isolate a sensor/servo/power fault on camera + twist. |
| **E. Video 3: Classroom / EQ + Twist** | 30 s prep; up to 2.5 min video; twist revealed at 60 s | `CT2`, `CT3`, `CT4`, `CT1` | Manage a 30+ student room while helping one group with a stalled build; mid-recording twist: forgotten kit, broken part, or two students accusing each other of taking a Button Blox. | Keep a multi-group robotics challenge on track under time pressure when robots move at different speeds; mid-recording conflict/stealing accusation or damaged servo horn twist. |
| **F. Adaptive Probe** | **0 or 1 video** (max 90 s, no prep buffer, no re-record) | Targeted (`TU1`/`TU2`/`PS2`/`CT1`) | Fires only if deterministic priority trigger hits on Videos 1–3 (e.g., missed core fact `MC`, borderline jargon, or unverified troubleshooting step). | Fires only if deterministic priority trigger hits on Videos 1–3 (e.g., incomplete Edge Avoider boundary case or missing Invert/Servo isolation step). |

**Pillar Evidence Check (0-Probe Baseline):**
- **Technical (`TU`):** Video 1 (`TU1`), Video 2 (`TU1`, `TU2`) -> **3 observations** (`>= 3` required by `R2`).
- **Practical (`PS`):** Block B (`PS3`), Video 2 (`PS1`, `PS2`) -> **3 observations** (`>= 3` required by `R2`).
- **Communication (`CT`):** Video 1 (`CT1`, `CT4`), Video 2 (`CT4`), Video 3 (`CT1`, `CT2`, `CT3`, `CT4`) -> **7 observations** (`>= 3` required by `R2`).

### 2.5 Exam Progression & Calibration Unlock (D2)
```mermaid
flowchart TD
    A["Roster Login: Magic Link / OTP"] --> B["Consent + Camera / Mic / Physical Kit Check"]
    B --> C["Stage 1: Blocks A-E (+ up to 1 Adaptive Probe F)"]
    C --> D{"Stage 1 Provisional Rules"}
    D -->|"HOLD"| H["Human Integrity / Conduct Queue"]
    D -->|"NOT_YET"| E["Stop Ladder -> Human Review"]
    D -->|"SUPPORT / INDEPENDENT_ONBOARDING / INDEPENDENT"| F["Advance to Stage 2 (Now or within 14 Days)"]
    E -->|"Human Overturns Stop"| F
    F --> G["Stage 2: Blocks A-E (+ up to 1 Adaptive Probe F)"]
    G --> I["Blind-First Human Co-Sign (~12-15 min/stage)"]
    I --> J["Pure Python Rules Compute Final Tier x Stage"]
    J --> K["Certificate + Readiness Profile PDF + FastAPI QR Verify URL"]
```
- **Calibration Unlock Gate (Per Stage):** Requires `>= 50` blind-first Gold Set cases, `>= 85%` exact tier agreement, `0` dangerous misses in the last 50 cases (`<= 2%` overall), and weighted `kappa >= 0.60` on `CORE` criteria (`TU1`, `PS2`, `CT3`). Even after unlock, `NOT_YET`, vetoes, holds, and a `20%` random audit sample always route to human review, with an automatic kill switch if rolling agreement drops.

---

## 3. Verified Knowledge Base (VKB) Structure & Approved Sample Records

### 3.1 Git-Versioned VKB Architecture
All VKB entities (`Fact`, `Module`, `Fault`, `ClassroomScenario`, `QuestionTemplate`), rubrics, blueprints, policies, prompts, and school-facing statement templates are authored as **schema-validated JSON files in Git** and loaded atomically into PostgreSQL via a single immutable `content_snapshots` record (keyed by SHA-256 `snapshot_hash`).
- **Immutability Rule:** `Fact` statements are never mutated in place; corrections mint a new `fact_id` with `supersedes_fact_id`.
- **Scoring Activation Rule:** A `must_cover` check or `red_flag` rule is active in automated claim checking **only** when every referenced `fact_id` has `status == "VERIFIED"`.

### 3.2 Sample Record 1 — Hardware Module (`MOD-POWER-BLOX`, Updated for A5 & A6)
```json
{
  "entity_type": "MODULE",
  "module_id": "MOD-POWER-BLOX",
  "aliases": ["Power Module"],
  "version": 2,
  "status": "VERIFIED",
  "name": "Power Blox",
  "color_category": "RED",
  "role": "POWER",
  "stage_introduced": 1,
  "function_summary": "Supplies regulated 5V DC power to the WitBlox circuit from a 9V alkaline battery via an onboard on/off switch and edge-pin connectors.",
  "inputs": [
    {"kind": "9V alkaline battery"}
  ],
  "outputs": [
    {"kind": "regulated DC via edge pins", "voltage_v": 5}
  ],
  "indicators": [
    {"name": "Power LED", "color": "red", "meaning": "Indicates the Power Blox is switched ON and power is present"}
  ],
  "controls": [
    {"name": "On/Off Switch", "kind": "physical power switch"}
  ],
  "physical_interface": {
    "connector_type": "edge_pins",
    "fact_id": "F-CONN-001"
  },
  "flow_position": {
    "rule_fact_id": "F-FLOW-001",
    "allowed_next_roles": ["INPUT", "LOGIC", "OUTPUT"]
  },
  "facts": [
    {"fact_id": "F-PWR-001", "statement": "Power Blox is a Red (power) blox.", "is_core": true, "is_safety": false, "status": "VERIFIED", "source_ref": "OLL Hardware Sign-Off 2026-12-24"},
    {"fact_id": "F-PWR-002", "statement": "Power Blox is powered exclusively by a 9V alkaline battery and has NO USB power input.", "is_core": true, "is_safety": false, "status": "VERIFIED", "source_ref": "OLL Hardware Sign-Off 2026-12-24 (A5/A6)"},
    {"fact_id": "F-PWR-003", "statement": "Power Blox outputs a regulated 5V DC to downstream blox.", "is_core": true, "is_safety": false, "status": "VERIFIED", "source_ref": "OLL Hardware Sign-Off 2026-12-24"},
    {"fact_id": "F-PWR-004", "statement": "Power Blox has an onboard on/off switch and a red power LED.", "is_core": true, "is_safety": false, "status": "VERIFIED", "source_ref": "OLL Hardware Sign-Off 2026-12-24 (A5)"},
    {"fact_id": "F-CONN-001", "statement": "WitBlox modules connect physically via edge pins, not magnets.", "is_core": true, "is_safety": false, "status": "VERIFIED", "source_ref": "OLL Hardware Sign-Off 2026-12-24 (A5)"},
    {"fact_id": "F-FLOW-001", "statement": "Core signal flow is Power (Red) -> Input/Sensor (Blue/White) -> optional Logic/Control (Purple/Orange) -> Output/Actuator (Black/Grey), with Power -> Motor Driver+ ('Control Blox') -> BO Motor used in direct motor builds.", "is_core": true, "is_safety": false, "status": "VERIFIED", "source_ref": "OLL Hardware Sign-Off 2026-12-24 (A2)"}
  ],
  "common_fault_ids": ["FLT-WEAK-9V"],
  "misconceptions": [
    {"id": "MIS-PWR-01", "statement": "Power Blox passes raw 9V directly to downstream sensors and drivers.", "correction_fact_id": "F-PWR-003"},
    {"id": "MIS-PWR-02", "statement": "Power Blox can be powered via a USB cable when the 9V battery is low.", "correction_fact_id": "F-PWR-002"}
  ]
}
```

### 3.3 Sample Record 2 — Classroom Hardware Fault (`FLT-WEAK-9V`, Updated for A2, A5 & A6)
```json
{
  "entity_type": "FAULT",
  "fault_id": "FLT-WEAK-9V",
  "version": 2,
  "status": "VERIFIED",
  "title": "Weak 9V alkaline battery causes motors or servos to stall or behave erratically under load",
  "stages": [1, 2],
  "affected_module_ids": [
    "MOD-POWER-BLOX",
    "MOD-MOTOR-DRIVER-PLUS",
    "MOD-BO-MOTOR",
    "MOD-SERVO-DRIVER",
    "MOD-SERVO-SG90"
  ],
  "symptoms": [
    "BO motor spins slowly and stalls even though the Power Blox red LED is lit",
    "Motor or SG90 servo jitters, starts, and stops unpredictably under mechanical Witbrix load"
  ],
  "facts": [
    {"fact_id": "F-BAT-001", "statement": "A weak 9V alkaline battery causes BO motors and SG90 servos to stall, jitter, or behave erratically under load.", "is_core": true, "is_safety": false, "status": "VERIFIED", "source_ref": "OLL Classroom Sign-Off 2026-12-24"},
    {"fact_id": "F-BAT-002", "statement": "A lit red LED on the Power Blox does not guarantee the 9V battery has enough current capacity left to drive a motor under load.", "is_core": true, "is_safety": false, "status": "VERIFIED", "source_ref": "OLL Hardware Sign-Off 2026-12-24"},
    {"fact_id": "F-BAT-003", "statement": "Swapping in a known-good 9V alkaline battery (not USB, as Power Blox has no USB input) and re-testing under load isolates a weak-battery fault.", "is_core": true, "is_safety": false, "status": "VERIFIED", "source_ref": "OLL Hardware Sign-Off 2026-12-24 (A5/A6)"}
  ],
  "likely_causes": [
    {"rank": 1, "cause": "Depleted or weak 9V alkaline battery dropping under motor load", "fact_ids": ["F-BAT-001", "F-BAT-002"]},
    {"rank": 2, "cause": "Loose, bent, or misordered edge-pin connection or mechanical Witbrix wheel/gear binding", "fact_ids": ["F-CONN-001", "F-FLOW-001"]},
    {"rank": 3, "cause": "Faulty BO motor or Motor Driver+ ('Control Blox') module", "fact_ids": []}
  ],
  "diagnostic_sequence": [
    {"step": 1, "check": "Verify Power Blox switch is fully ON, module order matches Power -> Motor Driver+ ('Control Blox') -> BO Motor, edge-pin joints are seated straight, and Witbrix wheels/axles spin freely.", "if_confirmed": "Re-seat edge pins or free mechanical bind and re-test.", "fact_ids": ["F-PWR-004", "F-CONN-001", "F-FLOW-001"]},
    {"step": 2, "check": "Swap the 9V battery with a tested, known-good 9V alkaline battery and re-test.", "if_confirmed": "Replace depleted 9V battery and set old battery aside for proper recycling/disposal.", "fact_ids": ["F-BAT-003", "F-PWR-002"]},
    {"step": 3, "check": "Swap the BO motor or Motor Driver+ ('Control Blox') against a known-working unit.", "if_confirmed": "Isolate and replace the faulty component.", "fact_ids": []}
  ],
  "fix": "Replace with a fresh 9V alkaline battery and ensure edge-pin joints and Witbrix drive mechanics are cleanly seated.",
  "verify_fix": "Motor runs smoothly under full mechanical Witbrix load.",
  "red_flag_actions": [
    "Suggesting switching Power Blox to USB power (Power Blox has no USB input)",
    "Concluding the 9V battery cannot be weak because the red Power LED is lit",
    "Wiring the 9V battery directly across module pins bypassing Power Blox",
    "Declaring hardware broken without systematic isolation"
  ]
}
```

### 3.4 Sample Record 3 — Trimmed Stage 1 Combined Hands-On Build & Debug Template (`S1-D-BLD-DBG-PWR-01`)
```json
{
  "entity_type": "QUESTION_TEMPLATE",
  "template_id": "S1-D-BLD-DBG-PWR-01",
  "version": 2,
  "status": "APPROVED",
  "stage": 1,
  "block_type": "HANDS_ON_BUILD_DEBUG",
  "criteria": ["PS1", "PS2", "TU1", "TU2", "CT4"],
  "vkb_refs": {
    "modules": ["MOD-POWER-BLOX", "MOD-MOTOR-DRIVER-PLUS", "MOD-BO-MOTOR"],
    "faults": ["FLT-WEAK-9V"]
  },
  "slots": {
    "symptom": ["spins weakly for a second and stalls", "starts and stops erratically as soon as the wheels touch the desk"]
  },
  "prompt_template": "Build a working Grade 3 Project #4 motorized Witbrix mini-chassis on camera using Mechanical Witbrix, Power Blox, Control Blox (Motor Driver+ Blox), and a BO Motor. Show it running. Then demonstrate step-by-step on your build how you would diagnose a student group's chassis whose motor {symptom} even though the red LED on their Power Blox is lit.",
  "timing": {
    "prep_seconds": 45,
    "min_record_seconds": 90,
    "max_record_seconds": 210,
    "twist_reveal_at_seconds": 90,
    "nonce": "6-digit code displayed on recording start; must be spoken first"
  },
  "camera_requirements": ["Educator face visible", "Hands, Witbrix chassis, and edge-pin connections clearly visible"],
  "must_cover": [
    {"key": "MC1", "text": "Assembles a working mechanical Witbrix + electronic Power -> Motor Driver+ ('Control Blox') -> BO Motor build and demonstrates output", "fact_ids": ["F-FLOW-001", "F-CONN-001"], "criterion": "PS1"},
    {"key": "MC2", "text": "Traces signal and power flow accurately (9V battery -> Power Blox 5V regulated output -> Control Blox / Motor Driver+ -> BO Motor)", "fact_ids": ["F-PWR-002", "F-PWR-003", "F-FLOW-001"], "criterion": "TU2"},
    {"key": "MC3", "text": "Explains that a lit red Power LED does not prove the 9V battery can supply motor load current", "fact_ids": ["F-BAT-001", "F-BAT-002"], "criterion": "TU1"},
    {"key": "MC4", "text": "Demonstrates ordered isolation: checks switch, edge-pin seating & Witbrix wheel friction, swaps in a known-good 9V alkaline battery, and re-tests", "fact_ids": ["F-PWR-004", "F-CONN-001", "F-BAT-003"], "criterion": "PS2"}
  ],
  "red_flags": [
    {"key": "RF1", "claim": "Tells students to plug a USB cable into Power Blox instead of the 9V battery", "contradicts": "F-PWR-002", "severity": "VETO", "veto_code": "V-CORE"},
    {"key": "RF2", "claim": "States Power Blox sends 9V straight to the Control Blox / other modules", "contradicts": "F-PWR-003", "severity": "VETO", "veto_code": "V-CORE"},
    {"key": "RF3", "claim": "Rules out the battery solely because the red LED is on", "contradicts": "F-BAT-002", "severity": "MAJOR", "effect": "TU1 <= 1"},
    {"key": "RF4", "claim": "Connects 9V battery leads directly to motor/driver pins bypassing Power Blox", "contradicts": "F-FLOW-001", "severity": "VETO", "veto_code": "V-SAFE"}
  ],
  "twist_pool": [
    {"node": "T1", "text": "Now modify your build live: insert a Dark Sensor Blox so the motor turns ON only when you cover the sensor in darkness, and show how the sensitivity dial affects it.", "criteria": ["PS1", "TU2", "CT4"]},
    {"node": "T2", "text": "You swapped in a brand-new 9V battery and the student's motor still stalls. Show on your kit the exact next two checks you perform to isolate whether the fault is mechanical Witbrix binding, edge pins, Control Blox, or the BO motor.", "criteria": ["PS2", "CT4"]}
  ],
  "adaptive_probes": [
    {"node": "A1", "priority": 1, "trigger": "RF3 hit OR MC3 = MISSING", "text": "A Grade 3 student asks you: 'Teacher, the red light on Power Blox is bright—how can the battery be weak?' Explain it the way you would to an 8-year-old.", "criteria": ["TU1", "CT1"]},
    {"node": "A2", "priority": 2, "trigger": "MC4 = MISSING", "text": "Walk through your exact 1-2-3 check order when a motorized Witbrix build stalls, explaining why you check each item in that order.", "criteria": ["PS2", "TU2"]}
  ],
  "probe_policy": "At most 1 adaptive probe per stage, chosen by highest priority trigger across Videos 1-3; max 90 s; no re-record."
}
```

---

## 4. Lean Normalized Database Schema & Migration Strategy

### 4.1 Schema Design Principles (Avoiding 30-Table Bloat)
1. **Single Immutable `content_snapshots` Table Instead of 10+ CMS Tables:** All Git-versioned VKB entities (`modules`, `faults`, `scenarios`), atomic `facts`, `question_templates`, `rubrics`, `policies`, `blueprints`, `prompts`, and the `statement_library` are validated in CI/import and stored as one immutable versioned JSONB snapshot per content release (`snapshot_hash` + `payload`). No multi-table CMS joins are created until a live admin content editor UI is needed.
2. **Normalized Core Operational & Evaluative Tables (~20 Lean Tables):** Anything queried, locked, audited, or aggregated across educators—identity, sessions, media, job leases, quoted claims, VKB claim checks, criterion ratings, rule traces, reviews, disputes, certificates, and audit logs—lives in normalized relational columns with explicit foreign keys and ` content_snapshot_id` provenance.

### 4.2 Target Normalized Schema Overview

#### A. Content Snapshot (1 Table — Replaces 12 CMS Tables)
| Table | Key Columns & Constraints |
|---|---|
| `content_snapshots` | `id` (UUID PK), `snapshot_hash` (TEXT UNIQUE NOT NULL), `git_commit` (TEXT), `version_label` (TEXT NOT NULL), `payload` (JSONB NOT NULL: validated `facts`, `modules`, `faults`, `scenarios`, `templates`, `rubric`, `policy`, `blueprints`, `prompts`, `statement_library`), `is_active` (BOOLEAN NOT NULL DEFAULT FALSE), `imported_by` (UUID FK `admins`), `created_at` (TIMESTAMPTZ NOT NULL) |

#### B. Identity, Roster & Access Control (5 Tables)
| Table | Key Columns & Constraints |
|---|---|
| `cohorts` | `id` (UUID PK), `name` (TEXT UNIQUE NOT NULL), `training_completed_at` (TIMESTAMPTZ), `created_at` (TIMESTAMPTZ) |
| `educators` | `id` (UUID PK), `employee_code` (TEXT UNIQUE NOT NULL), `full_name` (TEXT NOT NULL), `email` (TEXT UNIQUE NOT NULL), `phone` (TEXT), `status` (`INVITED`, `ACTIVE`, `SUSPENDED`, `ARCHIVED`), `first_time_educator` (BOOLEAN NOT NULL DEFAULT FALSE), `onboarding_classes_completed` (INTEGER NOT NULL DEFAULT 0 CHECK `0..3`), `cohort_id` (UUID FK `cohorts`), `suspended_at` (TIMESTAMPTZ), `suspension_reason` (TEXT), `created_at` (TIMESTAMPTZ) |
| `admins` | `id` (UUID PK), `email` (TEXT UNIQUE NOT NULL), `full_name` (TEXT NOT NULL), `role` (`REVIEWER`, `SENIOR_REVIEWER`, `CONTENT_EDITOR`, `SUPERADMIN`), `status` (`ACTIVE`, `DISABLED`), `created_at` (TIMESTAMPTZ) |
| `auth_tokens` | `id` (UUID PK), `subject_type` (`EDUCATOR`, `ADMIN`), `subject_id` (UUID NOT NULL), `purpose` (`MAGIC_LINK`, `OTP`), `token_hash` (TEXT UNIQUE NOT NULL), `expires_at` (TIMESTAMPTZ NOT NULL), `consumed_at` (TIMESTAMPTZ), `attempts` (INTEGER NOT NULL DEFAULT 0) |
| `auth_sessions` | `id` (UUID PK), `subject_type` (`EDUCATOR`, `ADMIN`), `subject_id` (UUID NOT NULL), `session_token_hash` (TEXT UNIQUE NOT NULL), `created_at` (TIMESTAMPTZ), `expires_at` (TIMESTAMPTZ NOT NULL), `revoked_at` (TIMESTAMPTZ), `ip_address` (TEXT), `user_agent` (TEXT) |

#### C. Assessment Delivery & Media Storage (5 Tables)
| Table | Key Columns & Constraints |
|---|---|
| `assessments` | `id` (UUID PK), `public_ref` (TEXT UNIQUE NOT NULL), `educator_id` (UUID FK `educators`), `content_snapshot_id` (UUID FK `content_snapshots`), `mode` (`CERTIFICATION`, `PRACTICE`), `status` (`IN_PROGRESS`, `AWAITING_REVIEW`, `COMPLETED`, `ABANDONED`, `HELD`), `attempt_no` (INTEGER NOT NULL), `excluded_from_limit` (BOOLEAN DEFAULT FALSE), `started_at` (TIMESTAMPTZ), `completed_at` (TIMESTAMPTZ) — partial unique index enforcing max 1 `IN_PROGRESS` certification per educator |
| `assessment_stages` | `id` (UUID PK), `assessment_id` (UUID FK `assessments`), `stage_no` (SMALLINT CHECK `1..4`), `status`, `kc_score_pct` (NUMERIC(5,2)), `provisional_tier`, `final_tier`, `live_call_completed` (BOOLEAN DEFAULT FALSE), UNIQUE (`assessment_id`, `stage_no`) |
| `assessment_items` | `id` (UUID PK), `stage_id` (UUID FK `assessment_stages`), `seq` (SMALLINT NOT NULL), `template_id` (TEXT NOT NULL), `block_type` (TEXT NOT NULL), `slot_values` (JSONB), `rendered_prompt` (TEXT NOT NULL), `parent_item_id` (UUID FK `assessment_items`), `twist_node` (TEXT), `probe_node` (TEXT), `nonce_code_hash` (TEXT), `status`, `presented_at` (TIMESTAMPTZ), `recording_started_at` (TIMESTAMPTZ), `deadline_at` (TIMESTAMPTZ) |
| `media_objects` | `id` (UUID PK), `backend` (`LOCAL`, `R2`), `storage_key` (TEXT UNIQUE NOT NULL), `content_type` (TEXT NOT NULL), `size_bytes` (BIGINT), `sha256` (TEXT NOT NULL, indexed), `duration_seconds` (DOUBLE PRECISION, ffprobe-measured), `recorded_via` (`BROWSER_CAPTURE`, `FALLBACK_UPLOAD`, `SYSTEM_PDF`, `DISPUTE_ATTACHMENT`), `retention_class` (`CERTIFICATION_12M`, `PRACTICE_7D`, `PERMANENT_CERT`), `delete_after` (TIMESTAMPTZ), `deleted_at` (TIMESTAMPTZ), `legal_hold` (BOOLEAN DEFAULT FALSE) |
| `item_responses` | `id` (UUID PK), `item_id` (UUID UNIQUE FK `assessment_items`), `kind` (`VIDEO`, `MCQ`, `MEDIA_DIAGNOSIS`), `response_payload` (JSONB), `media_id` (UUID FK `media_objects`), `is_fallback_upload` (BOOLEAN DEFAULT FALSE), `is_correct` (BOOLEAN), `transcript_text` (TEXT), `transcript_word_count` (INTEGER, code-computed), `moderation_severity` (`NONE`, `LOW`, `MEDIUM`, `HIGH`, `CRITICAL`), `moderation_detail` (JSONB), `submitted_at` (TIMESTAMPTZ) *(Consolidates 1:1 `transcripts` and `moderation_results` cleanly onto `item_responses` while keeping full relational queryability)* |

#### D. Worker Leases, AI Evidence & Deterministic Grading (6 Tables)
| Table | Key Columns & Constraints |
|---|---|
| `processing_jobs` | `id` (UUID PK), `item_id` (UUID FK `assessment_items`), `job_type` (TEXT NOT NULL), `status` (`QUEUED`, `RUNNING`, `SUCCEEDED`, `FAILED`, `CANCELLED`), `idempotency_key` (TEXT UNIQUE NOT NULL), `lease_owner` (TEXT), `lease_expires_at` (TIMESTAMPTZ), `attempt` (INTEGER NOT NULL DEFAULT 1), `error_kind` (TEXT), `error_detail` (TEXT) — prevents duplicate concurrent worker races (`C4`) |
| `model_calls` | `id` (UUID PK), `job_id` (UUID FK `processing_jobs`), `purpose` (TEXT NOT NULL), `model_name` (TEXT NOT NULL), `prompt_key` (TEXT NOT NULL), `input_hash` (TEXT), `output_json` (JSONB), `latency_ms` (INTEGER), `input_tokens` (INTEGER), `output_tokens` (INTEGER), `outcome` (TEXT), `created_at` (TIMESTAMPTZ) |
| `claims` | `id` (UUID PK), `response_id` (UUID FK `item_responses`), `claim_text` (TEXT NOT NULL), `verbatim_quote` (TEXT NOT NULL), `char_start` (INTEGER), `char_end` (INTEGER), `quote_verified` (BOOLEAN NOT NULL — deterministic Python substring/fuzzy-exact check), `claim_ checks` (JSONB / linked via `claim_checks`) |
| `claim_checks` | `id` (UUID PK), `claim_id` (UUID FK `claims`), `fact_id` (TEXT NOT NULL — references `content_snapshots`), `ai_verdict` (`SUPPORTED`, `CONTRADICTED`, `NOT_IN_KB`), `human_verdict` (`SUPPORTED`, `CONTRADICTED`, `NOT_IN_KB`), `key_mapping_kind` (`MUST_COVER`, `RED_FLAG`, NULL), `key_mapping_id` (TEXT), `overridden_by` (UUID FK `admins`), `override_reason` (TEXT) *(Cleanly unifies fact checks with `must_cover` / `red_flag` hits)* |
| `criterion_ratings` | `id` (UUID PK), `stage_id` (UUID FK `assessment_stages`), `item_id` (UUID FK `assessment_items`), `criterion_id` (TEXT NOT NULL), `rater_type` (`AI`, `HUMAN`), `rater_id` (UUID FK `admins`), `rating` (SMALLINT CHECK `0..3`), `evidence_claim_ids` (UUID[]), `rationale` (TEXT), `is_blind` (BOOLEAN NOT NULL DEFAULT FALSE), `superseded_by` (UUID FK `criterion_ratings`), `created_at` (TIMESTAMPTZ) |
| `integrity_signals` | `id` (UUID PK), `assessment_id` (UUID FK `assessments`), `item_id` (UUID FK `assessment_items`), `signal_type` (`NONCE_CHECK`, `DURATION_BOUNDS`, `SHA256_DUP`, `TAB_HIDDEN`, `SECOND_VOICE`, `FALLBACK_UPLOAD`), `severity` (`INFO`, `REVIEW`, `HOLD`), `signal_data` (JSONB), `resolved_by` (UUID FK `admins`), `resolution_note` (TEXT), `created_at` (TIMESTAMPTZ) |

#### E. Stage Decisions, Reviews, Certificates, Calibration & Audit (5 Tables)
| Table | Key Columns & Constraints |
|---|---|
| `stage_decisions` | `id` (UUID PK), `stage_id` (UUID FK `assessment_stages`), `source` (`RULES_ON_AI`, `RULES_ON_HUMAN`, `POLICY_EXCEPTION`), `tier` (`HOLD`, `INCOMPLETE`, `NOT_YET`, `SUPPORT`, `INDEPENDENT_ONBOARDING`, `INDEPENDENT`), `vetoes` (TEXT[]), `rule_trace` (JSONB NOT NULL), `content_snapshot_id` (UUID FK `content_snapshots`), `decided_by` (UUID FK `admins`), `created_at` (TIMESTAMPTZ) |
| `reviews` | `id` (UUID PK), `assessment_id` (UUID FK `assessments`), `reviewer_id` (UUID FK `admins`), `review_type` (`COSIGN`, `INTEGRITY_HOLD`, `CONDUCT_HOLD`, `SECOND_OPINION`), `status` (`OPEN`, `CLAIMED`, `COMPLETED`), `claimed_at` (TIMESTAMPTZ), `completed_at` (TIMESTAMPTZ), `note_to_educator` (TEXT), `internal_note` (TEXT) |
| `disputes` | `id` (UUID PK), `assessment_id` (UUID FK `assessments`), `educator_id` (UUID FK `educators`), `category` (TEXT NOT NULL), `details` (TEXT NOT NULL), `attachment_media_ids` (UUID[]), `status` (`OPEN`, `RESOLVED`), `resolution_note` (TEXT), `resolved_by` (UUID FK `admins`), `created_at` (TIMESTAMPTZ), `resolved_at` (TIMESTAMPTZ) |
| `certificates` | `id` (UUID PK), `certificate_no` (TEXT UNIQUE NOT NULL), `educator_id` (UUID FK `educators`), `assessment_id` (UUID FK `assessments`), `content_snapshot_id` (UUID FK `content_snapshots`), `headline` (TEXT NOT NULL), `stage_tiers` (JSONB NOT NULL + normalized lookup index: per-stage `tier`, `derived_grades`, `support_statement_ids`), `status` (`ACTIVE`, `SUPERSEDED`, `REVOKED`, `EXPIRED`), `cosigned_by` (UUID FK `admins`), `pdf_media_id` (UUID FK `media_objects`), `pdf_sha256` (TEXT NOT NULL), `verify_token_hash` (TEXT UNIQUE NOT NULL), `issued_at` (TIMESTAMPTZ NOT NULL), `expires_at` (TIMESTAMPTZ NOT NULL), `revoke_reason` (TEXT) — max 1 `ACTIVE` certificate per educator |
| `calibration_and_audit` | **`admin_audit_log`** (`id` BIGSERIAL PK, `admin_id` UUID FK `admins`, `action` TEXT NOT NULL, `target_type` TEXT, `target_id` TEXT, `before_state` JSONB, `after_state` JSONB, `reason` TEXT, `ip_address` TEXT, `created_at` TIMESTAMPTZ — append-only, includes video view events and onboarding class completions) + **`stage_calibration`** (`stage_no` SMALLINT PK, `gold_case_count` INTEGER, `exact_agreement_pct` NUMERIC, `dangerous_miss_count_last_50` INTEGER, `auto_cert_enabled` BOOLEAN DEFAULT FALSE, `sample_rate` NUMERIC DEFAULT 1.0, `updated_by` UUID FK `admins`, `metrics_snapshot` JSONB) |

*(Total target schema: **23 lean tables** including `content_snapshots`, replacing 35+ tables while keeping every evaluative, security, and audit invariant normalized.)*

```mermaid
erDiagram
    CONTENT_SNAPSHOTS ||--o{ ASSESSMENTS : versions
    COHORTS ||--o{ EDUCATORS : groups
    EDUCATORS ||--o{ ASSESSMENTS : takes
    ASSESSMENTS ||--o{ ASSESSMENT_STAGES : contains
    ASSESSMENT_STAGES ||--o{ ASSESSMENT_ITEMS : presents
    ASSESSMENT_ITEMS ||--o| ITEM_RESPONSES : captures
    MEDIA_OBJECTS ||--o| ITEM_RESPONSES : stores_video
    ASSESSMENT_ITEMS ||--o{ PROCESSING_JOBS : schedules
    PROCESSING_JOBS ||--o{ MODEL_CALLS : logs
    ITEM_RESPONSES ||--o{ CLAIMS : extracts
    CLAIMS ||--o{ CLAIM_CHECKS : verifies_against_snapshot
    ASSESSMENT_STAGES ||--o{ CRITERION_RATINGS : rated_by
    ASSESSMENT_STAGES ||--o{ STAGE_DECISIONS : decided_by
    ASSESSMENTS ||--o{ INTEGRITY_SIGNALS : records
    ASSESSMENTS ||--o{ REVIEWS : reviewed_in
    ASSESSMENTS ||--o{ DISPUTES : disputed_via
    ASSESSMENTS ||--o| CERTIFICATES : issues
    ADMINS ||--o{ ADMIN_AUDIT_LOG : appends
```

### 4.3 Safe Migration Strategy
1. **Phase 0.1 (Baseline & Fail-Fast Check):** Introduce **Alembic**, capture the exact existing 7-table schema (`educators`, `evaluation_sessions`, `submissions`, `evaluation_flags`, `processing_events`, `admin_audit_log`, `admin_claims`) as revision `0001_initial_baseline`, stamp existing environments non-destructively, and replace `init_db()` on Streamlit page reruns with a lightweight startup revision check that fails fast if `alembic_version` does not match `head`.
2. **Phase 0.2–0.5 (Additive Foundation Tables):** Add `admins`, `auth_tokens`, `auth_sessions`, `media_objects`, and `processing_jobs` via forward Alembic migrations while fixing Critical bugs `C1`–`C5` on the existing flow.
3. **Phase 1 (Progressive Ladder Tables):** Add `content_snapshots` and the normalized `assessments` tree via Alembic migrations.
4. **Legacy Preservation:** Move legacy `evaluation_sessions`, `submissions`, and `evaluation_flags` into a read-only `legacy` view/archive once Phase 1–2 cut over; never fabricate normalized 0–3 ratings from legacy free-text JSON, and do not auto-convert legacy `CERTIFIED` rows into new certificates. Retire the unused `data/evaluations.db` SQLite file to offline archive.

---

## 5. School-Shareable PDFs & FastAPI Verification / Upload Sidecar

### 5.1 Educator Readiness Profile PDF (2 Pages, A4 — Template-Driven, Zero Free LLM Text)
**Page 1 — Readiness & Derived Grade Eligibility:**
1. **Header:** OLL branding, *"Educator Readiness Profile"*, Certificate Number (`CERT-YYYY-XXXXXX-C`).
2. **Educator Metadata:** Full Name, Educator Code, Assessment Date, Issue Date, Valid Until (`+12 months`).
3. **4-Stage Readiness Ladder Visual (Skills -> Derived Grades per A1):**
   - **Stage 1 — Grades 1–4 Robotics** *(Foundations, Mechanical Witbrix & Basic Electronic Blox)*
   - **Stage 2 — Grades 5–6 Robotics & Grades 7–9 Snap Robotics** *(Sensors, Invert Logic, IR/Toggle Control, Servos & Autonomous Robots)*
   - **Stage 3 — Grades 7–8 Coding & IoT** *(Witpro Blockly/Arduino Coding, Analog Sensors & Serial IoT)*
   - **Stage 4 — Grades 9–10 AI Vision & IoT** *(AI Vision Classification & Smart Actuation)*
   - **Tier Badges:**
     - `● Ready to Teach Independently` (`INDEPENDENT`)
     - `● Ready to Teach Independently — following 3 co-taught onboarding classes` (`INDEPENDENT_ONBOARDING`, auto-updates to full `Ready to Teach Independently` online and re-renders PDF once 3 onboarding classes are logged by an OLL admin)
     - `◐ Ready with Support` (`SUPPORT`)
     - `○ Not Yet Certified` (used uniformly for unattempted and uncleared stages)
4. **Plain-Language Headline & Recommended School Support:** Deterministic sentences pulled from `statement_library` (e.g., co-teaching onboarding recommendation when `INDEPENDENT_ONBOARDING` or `SUPPORT`).
5. **Authoritative QR Verification Block & Master Trainer Co-Signature:** QR code + clean public verification URL + named Master Trainer co-signatory and date.

**Page 2 — Pillar Capabilities & Scope Boundaries:**
- Per certified stage: 2–3 *"Can do"* statements across **Technical Understanding**, **Practical Build & Troubleshooting**, and **Classroom Communication & EQ** (plus 1 *"Growth focus"* statement on any `SUPPORT` pillar).
- Assessment methodology summary (roster identity, spoken code, timed knowledge & fault diagnosis, live on-camera Witbrix + WitBlox build/debug, surprise mid-recording twists, Master Trainer review).
- Explicit scope exclusions (uncertified stages, non-WitBlox curricula, school statutory background checks) + concern-reporting contact + SHA-256 PDF integrity hash stored in `certificates`.
- **Strictly Excluded:** Numeric scores, test prompts, transcripts, moderation outputs, and internal integrity flags.

### 5.2 School Certification Guide PDF (~8 Pages, Versioned Static Companion)
Covers: (1) Cover & version, (2) One-page executive summary, (3) 4-Stage hardware-to-grade-track mapping table, (4) Tier definitions (`Ready to Teach Independently`, `Independent following 3 co-taught onboarding classes`, `Ready with Support`) and school onboarding guidance, (5) Three evaluation pillars, (6) Integrity & Master Trainer co-sign process, (7) QR/URL verification status guide (`Active`, `Expired`, `Superseded`, `Revoked`), and (8) 12-month validity, re-certification, concern reporting, and privacy notice.

### 5.3 Lightweight FastAPI Sidecar (Behind Caddy)
To avoid stretching Streamlit into serving public REST endpoints or proxying video uploads:
- Runs as a small **FastAPI (`uvicorn`) sidecar process** behind Caddy on the same VPS, importing `core.config` / `core.database`:
  1. **`GET /verify/{verify_token}` & `GET /verify` (Rate-Limited Public QR Verification):** Renders a clean, fast, read-only HTML/JSON certificate verification page showing live certificate status (including automatic `INDEPENDENT_ONBOARDING` -> `INDEPENDENT` promotion after 3 logged onboarding classes).
  2. **`POST /api/uploads/presign` (Authenticated Direct-to-R2 Upload Minting):** Validates the educator's active `auth_session` and `assessment_item` window and returns a short-lived Cloudflare R2 pre-signed `PUT` URL so the browser webcam component uploads video directly to R2 without sending video bytes through Streamlit or the VPS.

---

## 6. Phased Implementation Roadmap & Lean Hosting

### Phase 0 — Foundation Hardening (Current Codebase Stabilization)
| Milestone | Scope | Exit Criterion |
|---|---|---|
| **Phase 0.1** *(Authorized Now)* | Introduce **Alembic**; create `0001_initial_baseline` capturing exact current 7-table PostgreSQL schema; stamp existing DB without data loss; remove `init_db()` from `app.py` reruns and replace with fail-fast startup schema-version check. | App starts only when DB revision matches `head`; zero DDL on Streamlit reruns; all existing data & flows intact. |
| **Phase 0.2** | Fix Critical bugs on legacy flow: **`C1`** (`ESCALATED_CONDUCT` admin queue crash, resolution actions, educator unlock, `conduct_flag` UI), **`C2`** (follow-up retry `task_type` bug), **`C4`** (`processing_jobs` leases, idempotency, late acks, button locking), **`C5`** (fallback-model warning & `system_note` display). | Reproduction + automated regression test passing for `C1`, `C2`, `C4`, `C5`. |
| **Phase 0.3** | Named `admins` accounts with roles (`REVIEWER`, `SENIOR_REVIEWER`, `SUPERADMIN`) + append-only `admin_audit_log` writes on every action. | Zero anonymous admin actions. |
| **Phase 0.4** | Fix **`C3`**: Pre-registered `educators` roster import, email magic-link / OTP authentication (`auth_tokens`, `auth_sessions`), and login suspension enforcement. | Self-asserted ID login eliminated. |
| **Phase 0.5** | Storage abstraction (`media_objects` with `LOCAL` and `R2` backends), 12-month/7-day retention lifecycle job, `ffprobe` duration/codec inspection, original extension preservation, `VIDEO_REQUEST_TIMEOUT_MS` fix. | Celery worker requires no shared local temp path with Streamlit. |
| **Phase 0.6** | Remove `unsafe_allow_html` injection surfaces, pin `requirements.txt`, switch default log level to `INFO`, remove dead config constants, nightly `pg_dump` to R2, require human co-sign on legacy `CERTIFIED` outcomes (`D2`). | Clean security & operational baseline. |

### Phase 1 — VKB Snapshot Loader, Stages 1–2 Engine & In-Browser Recorder
- **1.1:** Git VKB JSON schemas + `content_snapshots` CLI importer (validating `VERIFIED` fact references; zero 4-in-1 Logic Blox; verified Power Blox 9V-only & edge-pin facts).
- **1.2:** Alembic migration adding `content_snapshots` and normalized `assessments` / grading tables.
- **1.3:** Pure-Python deterministic stage gate rules engine (`R1`–`R6`, `V-*`, `H-*`, updated `C1` `INDEPENDENT_ONBOARDING`, `C2`, `C3`) with exhaustive decision-table unit tests.
- **1.4:** VKB-grounded Celery grading pipeline (audio extraction via `ffmpeg` for transcription, nonce check, moderation, quoted claim extraction, deterministic Python quote verification, VKB fact check, provisional criterion ratings).
- **1.5:** Stage 1–2 exam runner (trimmed 3-video + KC + Media Diagnosis + max-1-probe blueprint, timers, exposure limits).
- **1.6:** Custom Streamlit in-browser webcam recorder + **FastAPI sidecar** minting short-lived R2 signed upload URLs.
- **1.7–1.8:** Author & verify Stage 1–2 VKB + question bank + faulty-build media; run 10–15 trainer dry run followed by 20–30 educator pilot cohort.

### Phase 2 — Co-Sign Dashboard, Readiness PDFs, Public Verification & Practice Mode
- **2.1:** Blind-first Master Trainer co-sign UI (side-by-side R2 video + quote-highlighted transcript, VKB claim checks, rating override with reason, onboarding co-taught class counter `0 -> 3` triggering automatic `INDEPENDENT_ONBOARDING` -> `INDEPENDENT` promotion).
- **2.2:** Server-side HTML-to-PDF generator for Educator Readiness Profile PDF & School Certification Guide PDF + **FastAPI public QR verification endpoint** behind Caddy.
- **2.3–2.5:** VKB-grounded Practice Mode (7-day video auto-delete, daily cap), Calibration & Gold Set dashboard with kill switch, Disputes v2, and 14-day retake cooldown enforcement.

### Phase 3 — Stages 3–4 Expansion
- Author Stage 3 (Witpro Blockly/Arduino, Microcontroller vs. Microprocessor, Moisture Sensor, analog/serial IoT) and Stage 4 (White AI Vision Blox + Witpro/Servo) VKB snapshots, live-call scheduling (`C3`), and per-stage auto-certification evaluation.

### 6.2 Cost-Optimized Hosting Baseline
- **Single VPS (~4 vCPU / 8 GB RAM, ~USD 15–40/mo):** Runs PostgreSQL 16, Redis, Streamlit, Celery worker (`concurrency=2..3`), lightweight FastAPI sidecar (public QR verify + R2 upload presigning), and Caddy (automatic HTTPS + routing `/verify/*` and `/api/uploads/*` to FastAPI, `/` to Streamlit).
- **Cloudflare R2 (~USD 1–2/mo at 100 educators/mo):** Zero egress fees; ~4 MB/min bitrate-capped browser capture (~35–45 MB per trimmed 3–4 video stage); R2 lifecycle rule enforcing 7-day deletion on `practice/` prefix as a backstop behind the app's daily cleanup job.
- **Reviewer Capacity with Trimmed Blueprint:** At **~12–15 min/stage**, 100 educators × 2 stages/month requires **~40–50 reviewer hours/month** (~10–12 hours/week across the Master Trainer team).
