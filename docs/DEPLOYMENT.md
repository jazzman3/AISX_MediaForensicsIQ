# Deployment manual — v2.0.0

## Profiles
Workstation demo: Python 3.12, FFmpeg, 2 CPU cores, 1 GB memory per process suggested minimum for small fixtures. Follow README. Default SQLite WAL and local child decoder, no cloud or enterprise IdP required. Demo credentials rejected in MF_MODE=production.

Private staging: API + worker + decoder + PostgreSQL, separate networks. Compose production configuration ships but was not built/run here. Verify image digest and dependencies, optional SBOM/vulnerability scan, run CI with disposable database before deployment. Use approved secrets manager, encrypted storage/backups, TLS ingress, restricted CORS (same origin here), request size & timeout limits, per-IP abuse prevention and tenant quotas. No external internet ingress to worker/decoder/database. Do not expose app's raw loopback port publicly. Real production approval requires independent security validation.

## Installation
1. Install Python 3.12 or Docker Engine/Compose on Linux host. Install FFmpeg for local.
2. Create private project and nonroot service account. Do not mix v1 database with v2; export and preserve old investigations separately.
3. pip install -r requirements-production.txt for PostgreSQL support. For demo use requirements-dev.
4. Generate separate 32-byte AES and audit HMAC keys with Python secrets. Base64 encode each, preserve securely. Never use demo token-derived keys in production. Key rotation requires decrypt/re-encrypt and re-sign migration under dual control, not implemented live.
5. Configure identity provider API access tokens: issuer HTTPS, audience, RS256 2048+ bit, pinned public JWKS with kid, typ at+jwt, tenant_id claim, role analyst/reviewer, sub, exp/iat <=1h. No discovery or browser SSO redirect; obtain token from trusted IdP and paste for local analyst UI. Use secure SSO gateway in real deployment. Validate target provider claims and key rotation.
6. Pin model release manifest hash (README). Production startup verifies all four models and benchmark. Only research classification permitted. No remote model download.
7. Configure private decoder service shared token >=32 chars. In prod only worker calls private decoder; decoder receives bytes, modality and extension, does not receive DB credentials. Restrict egress, filesystem, memory/CPU and duration. Validate FFmpeg security patches and C2PA trust before enabling.
8. Set PostgreSQL URL, password, backups, TLS for managed DB. For private Compose, read deploy/README.md, supply deploy/jwks.json (public keys only), environment values and run docker compose -f compose.production.yaml up --build -d. Check docker compose ps/logs, API /ready, decoder /health internally and worker queue processing. Validate localhost ingress. Compose has local ports/internal networks and resource limits; networking must be verified on target runtime.
9. Run a real three-modal fixture job and audit checkpoint verification; verify raw file digest. Test two tenants, analyst/reviewer, expired token, retry lease, export and purge.
10. Run CI integration, verify model benchmark hashes, dependency scan, PostgreSQL scenario, restore backup, incident response, load test with representative codecs, legitimate and manipulated media. Independent review before field use.

## Environment
MF_MODE demo or production; MF_DB local DB file; MF_DATABASE_URL optional PostgreSQL connection; MF_ANALYST_TOKEN/MF_REVIEWER_TOKEN demo only; MF_VAULT_KEY/MF_AUDIT_KEY 32-byte base64; MF_JWT_ISSUER, MF_JWT_AUDIENCE, MF_JWKS_FILE production; MF_DECODER_URL and MF_DECODER_TOKEN production worker; MF_MODEL_DIR default models/v2; MF_MODEL_MANIFEST_SHA256 production pinned; MF_MAX_PENDING default 30 per tenant, MF_MAX_VAULT_BYTES default 256 MiB; MF_ENABLE_C2PA default 0; optional MF_DEEP_MODEL_DIR, MF_DEEP_{IMAGE,VIDEO,AUDIO}_MANIFEST_SHA256.

## Release and rollback
Use immutable images, read-only model volumes, tested schema. Staged version upgrade with backups and restore drill; stop ingestion, drain queue, back up DB and external checkpoints, deploy candidate, verify startup and representative jobs. Roll back by restoring previous image and compatible DB backup; replay only separately authorized cases. Never silently overwrite old audit records. Preserve old keys and model artifact hashes. PostgreSQL migration tooling and automated rotation remain future work.

## Security boundaries
AES-GCM protects originals against disclosure/alteration without key (metadata, derived features and notes not application encrypted; use storage encryption). Audit HMAC protects committed case/evidence rows against modification without audit key, not administrator with both DB and key; retain independent signed checkpoint securely. DB advisory lock serializes PostgreSQL mutations; current design not proven high-scale. Decoder container internal network, resource caps and stripped env are defense in depth, not hardened hostile-code sandbox. Use independent decoder host/VM and deny egress for untrusted high-risk media. Content labels, model calibration, reference dataset rights and source identity need analyst verification. Production readiness cannot be conferred by local software tests alone.
 
## Readiness checklist
Local tests + live process test, PostgreSQL/CI completed, ingress/IdP integration, secret manager and encrypted volumes, decoder isolated and patched, monitoring and quotas, audit checkpoints protected, evidence retention approved, backup recovery, real external dataset validation plus fairness/calibration analysis, independent security review. Unmet items block live sensitive use. Demonstration only until approved.
