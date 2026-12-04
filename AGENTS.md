# `Alcub3-Impact` — Repository Guidelines (`AGENTS.md`)

> **Corporate Engineering Spine (`3-Model Blueprint`):** Reports into **Ravi Anand (`L11 CTO`) → Dr. Aisha Okafor (`L10 SVP Data, AI & Geo`)** in `aaron-life-os` (with Product alignment to **Jordan Vale `L10 SVP Product`**). Strictly isolated from Microsoft repos and private `alcub3-impact-internal` secrets.

## True North Impact Mission
Real-time AI, SAM, and satellite operational intelligence for **desalination plants & water availability in underserved arid regions (MENA/Middle East, Sudan, Congo)** — strictly enforcing **fail-closed / modeled-vs-measured prototype honesty** (never fake letter grades or unverified claims).

## Agent Roster (`.github/agents/` — `3` Core Picker + `3` Hidden `L6` Workers)
- **Core Picker (`user-invocable: true`, 2-file `.github/agent-resources/profiles/`):**
  - `henrik-lindholm-impact-platform` (`L9` Scarce Principal, Impact & Tidemark Shared Platform — spans public & internal)
  - `sanaa-ishikawa-basinkit-ndwi` (`L8` Staff Engineer — BasinKit/WaterWatch SDK & NDWI Hydrology)
  - `darius-cho-pulse-app` (`L8` Staff Engineer — Water Pulse OpenNext App & Open API)
- **Hidden Playbook Workers (`user-invocable: false`, `mai-code-2-flash`):** `basinkit-pytest-worker`, `ndwi-imagery-fixture-worker`, `open-next-build-worker`.

## Verification & Firewall Rules
- Baseline: `pytest -q` (`27/27` in `waterwatch/tests/`).
- Preserve active `fix/*` Neris worktrees on main checkout; never push/deploy without explicit Aaron approval.
