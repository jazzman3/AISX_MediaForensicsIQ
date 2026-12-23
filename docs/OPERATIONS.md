# Operations manual — v2.0.0
## Roles
Analyst: create and view tenant case, add media/behavior/identity checks; obtain job status. Reviewer: view same tenant, export original and report, escalate/dismiss/inconclusive/confirmed-by-human, verify audit/checkpoints, purge originals only after closed completed case. Creator subject cannot review same case even if token role changes. Tenant claims are trusted only from configured JWT issuer; no tenant input from request.

## Workflow
```mermaid
flowchart LR
 A[Authorized original] --> B[Create investigation]
 B --> C[Hash and encrypt upload]
 C --> D[Durable queue]
 D --> E[Worker claims lease]
 E --> F[Private decoder]
 F --> G[Research classifier + evidence]
 G --> H[Case review]
 H --> I[Export report and checkpoint]
 H --> J[Escalate with independent evidence]
```
Submit authorized file up to 25 MiB (PNG/JPEG/WebP, MP4/MOV/WebM/MKV, WAV/FLAC/MP3/M4A/OGG). Filename suffix only, no paths. Prod returns 202 with ID; browser reload case to see jobs; GET /api/jobs/{id}. Job queued/running/succeeded/failed, 120s lease, up to 3 attempts on retryable dependency failure, fenced completion prevents stale job overwrite. Invalid decoder payload terminally fails; original retained until closed case purge. A pending job prevents review closure; failed jobs can be re-submitted with distinct key. Same key + same digest/modality/suffix returns existing job; conflict rejected. User must compare source digest, review metadata, and retain approved independent source context. Decoder samples first 15 seconds, 24 video frames (2 fps), audio 16 kHz mono; model blind to anything outside window. Optional tensor CNN audio first 4s, video up to 16 frames, fixed 8 sampled channels of frames. Do not infer complete recording was reviewed.

Identity: issue random case-bound challenge, send via authorized independent workflow; report observed ID and externally performed presentation check. Expiry/replay checked. Not identity recognition or biometric liveness. Behavior features must be supplied by authorized telemetry, no automated fraud decision.

## Use cases
- Suspected image manipulation: compare original SHA-256, feature score, provenance and source; independently confirm context, use inconclusive if uncertain.
- Audio/video impersonation: compare to verified communication channel, preserve original, examine limited sample; a model flag alone cannot establish impersonation.
- Fraud operations: review unusual session counts and timing along with independent account evidence; no automated denial.
- Research demonstration: use procedural pairs from research/demo_assets.py; show model hash and grouped validation, failed compression cases, reviewer decision and audit checkpoint.

## Audit and recovery
GET /api/audit/verify (reviewer) produces tenant, count, head, checkpoint_mac. Preserve those four fields outside DB in approved immutable storage. POST /api/audit/checkpoint/verify with same fields validates prefix and current chain. Checkpoint only proves continuity relative to saved authenticated head; an actor with key can forge. If invalid, halt writes and preserve logs, DB and backups. Case/derived result HMAC; original validated by AES-GCM + SHA-256 at export/processing. Reviewer may delete ciphertext in closed completed case; metadata retained. Deletion is logical, not secure erasure of historical backups, WAL or snapshots.
Local SQLite backup: stop or online backup API, store encrypted. PostgreSQL use approved pg_dump/managed snapshots and restore to restricted staging; verify tenant counts, checkpoints, original export and pending jobs before reopening. Do not change vault or audit key without migration.
 
## Monitoring / troubleshooting
/health liveness, /ready model/DB readiness, /api/metrics reviewer tenant aggregate job/case counts. Track queued/running/failed, lease expiries, worker logs, decode error, latency, ingress saturation, database locks and storage. SLOs require target-environment measurement. 401 bad/expired bearer; 403 role; 404 missing/other tenant; 409 closed or evidence crypto error; 413 too large; 415 suffix; 422 invalid state/quota/idempotency/missing checks; 503 capacity. If worker cannot connect to decoder, inspect private service health, token and network, retry policy. No secrets in logs. When job stuck, wait for lease expiry; never manually tamper DB state. Restart worker safely.

## REST example (local demo)
curl -H "Authorization: Bearer $MF_ANALYST_TOKEN" -H "Content-Type: application/json" -d '{"title":"Investigation"}' http://127.0.0.1:8000/api/cases
curl -H "Authorization: Bearer $MF_ANALYST_TOKEN" -H "Idempotency-Key: file1" --data-binary @sample.png "http://127.0.0.1:8000/api/cases/CASE_ID/media?modality=image&filename=sample.png"
curl -H "Authorization: Bearer $MF_REVIEWER_TOKEN" http://127.0.0.1:8000/api/cases/CASE_ID/report
Production use OAuth bearer not demo tokens. Keep raw originals and case reports restricted, not in GitHub.
