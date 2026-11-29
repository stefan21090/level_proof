# Level Proof — Incident Reports

Local hackathon demonstration. No external transmissions, APIs, AI or cloud services. All exports and receipts are **demo only**. Do not deploy the development server publicly or feed it confidential data.

## Start on Windows (PowerShell)

Extract the archive; open PowerShell in the `levelproof_incidents` directory.

```powershell
py -m pip install -r requirements.txt
py server.py
```

Visit http://127.0.0.1:8765/incident-reports. Click **Run synthetic demo** then **View**. The early warning is simulated automatically when both upstream flags are true. Download PDF and JSON. Later stages are simulated using the workflow buttons. Use Ctrl+C to stop. Reports persist in `incidents.sqlite3`, which should not be committed. Run `py -m unittest -v` to test. On Linux/macOS substitute `python3` for `py`.

## Integrate with your existing Git repository

The source repository was not provided: the adapter must be wired to your actual event schema and dashboard router. Copy this directory into the repository (or use its own local process). If the existing backend is Python, import `IncidentStore` and instantiate once with a writable database path. Call `record_event` immediately after your existing Event Log persists each ERROR or CRITICAL. Catch and log reporting failures separately so monitoring is never interrupted. If the backend is another language, POST the same JSON object from the backend to `http://127.0.0.1:8765/api/events`. Use a stable event ID on retry; repeat IDs are idempotent. Distinct errors get distinct reports. Add a navigation entry to `/incident-reports` on the local demo server; to embed natively, migrate the provided HTML and API routes into your existing stack and adapt styling. Cross-origin browser requests are deliberately blocked; do not disable the restriction. This is a local-only demo with no authentication; a production integration needs authentication, authorisation, HTTPS, audit controls, redaction, retention and review by the responsible organisation.

Python example:

```python
from incident_reports import IncidentStore
store = IncidentStore()
report = store.record_event({
    "event_id": "example-unique-event-001",
    "level": "ERROR",
    "category": "Missing Sensor Data",
    "message": "Sensor reading unavailable.",
    "detected_at": "2026-11-29T09:00:00Z",
    "country": "IT",
    "infrastructure": "Demo station",
    "synthetic": True
})
```

See `example_event.json` for full comparison payload and test flags. To send it on Windows:

```powershell
Invoke-RestMethod -Uri http://127.0.0.1:8765/api/events -Method Post -ContentType 'application/json' -InFile example_event.json
```

### API
- GET `/api/reports` — history, newest inserted first
- POST `/api/events` — record an error; ignores INFO, WARNING, DEBUG
- POST `/api/demo` with `{}` — synthetic example
- GET `/api/reports/{id}` — current report
- GET `/api/reports/{id}/pdf`, `/json`, `/versions` — exports and history
- POST `/api/reports/{id}/update` — `{"action":"status","value":"INVESTIGATING"}` or `{"action":"simulate","value":"Incident Notification"}`

### Data contract
Required: `event_id`, `level`. Optional fields in `example_event.json`. Use timezone-aware ISO timestamps; `occurred_at` and `awareness_at` are unknown unless supplied. `measurements_comparable` must only be true after upstream confirms unit, alignment and datum; provide sources, unit, vertical reference. Missing readings are null; unconfirmed alignment suppresses comparison. Only measurements expressed in metres use example deviation thresholds. `cyber_relevance` and `significant_impact` must reflect upstream assessment, not assumptions derived from a discrepancy. The software never proves a cyberattack. In the synthetic demo, flags are hypothetical. Operational severity and preliminary NIS2 assessment are separate. The program does not control any infrastructure. All source content should be sanitised and in English before ingestion. Event IDs are immutable; changing an existing event ID's payload does not update the report. Original Event Log remains the source of truth. No automatic correlation of distinct IDs; add this in the host if necessary.

### Configuration and limits
`config.json`: demo severity thresholds in metres; country authority metadata keyed by ISO two-letter country code; mock failure toggle. Italy is the only preconfigured country. Restart after config changes; existing reports retain their authority snapshot. No actual authority endpoints are used. Unknown countries require configuration before simulation (existing reports need migration or regeneration). Automatic submission applies to Early Warning only; later stages use explicit workflow buttons. Deadline hints follow general Article 23 timing from supplied awareness and simulated incident notification timestamps; no official compliance claim. For ongoing incidents, use Progress Report; final report timing after handling must be reviewed by a person (not fully implemented). Intermediate/final report buttons log simulated stage receipts; all exports represent the current incident report, not separate official stage-specific forms. No scheduler or legal decision engine. SQLite version history is local and editable by the machine owner, not tamper-proof. PDF is generated on download, from the same persisted JSON. No real data or credentials are bundled.

References: EU Directive 2022/2555 Art. 23 https://eur-lex.europa.eu/eli/dir/2022/2555/oj/eng ; European Commission Italy country profile https://digital-strategy.ec.europa.eu/en/policies/nis2-directive-italy . Verify current national requirements before any real-world use.

## Files
- `incident_reports.py`: logic, SQLite, classification, mock receipts, PDF
- `server.py`: local HTTP adapter
- `dashboard.html`: English dashboard, SVG chart, filters and report viewer
- `config.json`: demo parameters and country routing
- `example_event.json`: synthetic integration input
- `example_report.pdf`, `example_report.json`: example exports
- `test_incidents.py`: automated tests
