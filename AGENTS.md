# ALCUB3 Impact — Repository Guidelines (`AGENTS.md`)

AI-native public water intelligence platform (`Water Pulse` Next.js app, MIT-licensed `BasinKit` Python toolkit in `waterwatch/`, `Observatory` geospatial labs, and Water Intelligence API specs).

## Execution & Zero-Rot Workflow
- **Spawn fresh:** Start each fix/feature PR on a clean ephemeral worktree off `origin/main` (or the active feature branch only when explicitly targeted).
- **Shared skills:** Compose `~/.copilot/skills/` (`neris-red-team-audit`, `proof-harvest`, `repo-bloat-hygiene`, `aaron-executive-style`).

## Product & Trust Boundaries (Non-Negotiable)
1. **Fail-Closed Data Scoring:** Never invent synthetic scores or silently swallow upstream EPA ECHO / USGS / NOAA / USDM errors as healthy grades. Missing or failed federal data must abstain (`null` / `unavailable`) cleanly.
2. **Honest Provenance Labeling:** Experimental `Observatory` cards or modeled PFAS/groundwater layers MUST be labeled explicitly as **illustrative / modeled** until bound to live verified satellite raster outputs.
3. **Public vs. Hosted Firewall:** Keep `Alcub3-Impact` strictly free of private tenant credentials, GCP service accounts, or `alcub3-impact-internal` commercial billing secrets.
4. **Source Attribution:** Keep live external API attributions accurate (e.g., `Zippopotam.us`, live EPA REST endpoints, NOAA/USDMA).

## Build, Test & Verification Commands
```bash
# Python BasinKit tests
python3 -m pytest -q waterwatch/tests

# Next.js Water Pulse app
cd app && npm ci && npm run lint && npm run build
```

## Hard Approval Gates
Never push to `main`, deploy to live hosting, commit secrets, or relax fail-closed abstention logic without Aaron's explicit approval.
