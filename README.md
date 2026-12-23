# AISX MediaForensicsIQ v2.0.0
**Enterprise production-oriented release candidate | Multimodal AI forensics and investigations**

Working end-to-end platform with a tested production authentication and job execution path, local demo, four trained neural classifiers, research benchmark evidence, case workflow, encrypted original-evidence vault and private decoder service. **Model classification remains research-only.** Production fraud or forensic use is not approved: no real-media domain validation, cloud security assessment, PostgreSQL runtime test or registered external identity provider was available in the authoring environment.

The v1 research record remains in docs/v1_reference_report.pdf. This is a separate release, not a claim that prior benchmark figures measure real deepfakes.

## Quick start (Windows PowerShell)
Prerequisites: Python 3.12, FFmpeg on PATH, Git (optional). Extract ZIP and open this folder in VS Code.
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
$env:MF_MODE = "demo"
$env:MF_ANALYST_TOKEN = python -c "import secrets; print(secrets.token_urlsafe(32))"
$env:MF_REVIEWER_TOKEN = python -c "import secrets; print(secrets.token_urlsafe(32))"
$env:MF_VAULT_KEY = python -c "import secrets,base64; print(base64.b64encode(secrets.token_bytes(32)).decode())"
$env:MF_AUDIT_KEY = python -c "import secrets,base64; print(base64.b64encode(secrets.token_bytes(32)).decode())"
Write-Host "Analyst: $env:MF_ANALYST_TOKEN"
Write-Host "Reviewer: $env:MF_REVIEWER_TOKEN"
python -m unittest discover -s tests -v
python -m research.demo_assets
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1 --limit-concurrency 24
```
Open http://127.0.0.1:8000. Paste the analyst token; create a case, upload a file from data/demo, review evidence. Switch to reviewer token and export originals or submit a decision. Tokens stay in browser memory and must never be committed. Preserve vault and audit keys in a secure secret store between restarts (loss means originals cannot be decrypted or HMAC audited). For Bash, use export and command substitution. Demo uses synchronous execution through the same worker queue, SQLite database data/v2.sqlite, and stripped-environment local decoder subprocess. Do not expose demo outside localhost or use sensitive real data. Replacing v1 database with v2 is not supported; preserve v1 records, start new DB.

## Architecture
```mermaid
flowchart TD
  A[Analyst / reviewer UI] --> B[FastAPI with pinned JWT JWKS]
  B --> C[Case / human workflow]
  B --> D[Encrypted job queue + evidence vault]
  C --> E[(PostgreSQL or local SQLite)]
  D --> E
  E --> F[Leased worker - retry fencing]
  F -->|Bounded raw bytes| G[Private decoder service]
  G --> H[FFmpeg / Pillow / optional CNN + C2PA]
  H --> F
  F --> I[Hash-pinned neural models]
  I --> E
  E --> J[Tenant-scoped audit commitments]
  C --> K[JSON report / authorized original export]
  J --> L[External checkpoint retention]
  M[Explicit train / calibration / threshold / test splits] --> I
```

## Core features
- Image residual/seam/spectrum, sampled video temporal motion, audio spectral/envelope, behavior classifiers, optional deep tensor CNN. Result is research signal, not proof or fraud probability.
- Server-issued one-use case challenge, external presentation assertions; **not biometric verification or liveness**.
- Optional c2patool output (disabled by default); independent signature/trust validation required.
- Per-subject RS256 OAuth access-token validation with pinned issuer, audience and local JWKS. Tenant enforced in every case/job query. Separation of creator and reviewer.
- Durable encrypted job payloads, idempotent submission, lease expiration and retry fencing, 3-attempt maximum, bounded queue/storage quotas. Reviewer-only binary export and closed-case purge. Crypto keys independent.
- Audit HMAC commits case state and derived evidence; checkpoints verified against locally saved prior heads. Privileged key holder can recompute; store checkpoints independently.
- Research pipeline: sklearn MLP 32/16 hidden layers, logistic comparator, disjoint calibration and threshold validation groups, test predictions, Brier/EER, grouped bootstrap AUROC interval, SHA-256 registry.
- Optional real licensed media training using PyTorch tensor CNN with DDP and safetensors, decoder inference from operator-pinned local artifact; unexecuted here. No remote model code.
- PostgreSQL, container staging topology, CI, health/readiness, tenant aggregate operational metrics. PostgreSQL/Compose/GitHub-hosted tests not run here.

## Validation evidence
```bash
python -m unittest discover -s tests -v
python -m research.live_validation
python -m research.v2_train --output /tmp/retrained
python -m research.stress --seed 993 --output /tmp/stress.json
```
Executed results in research/v2/. The local live validator runs independent API, worker, decoder processes, ephemeral signed JWTs and a SQLite store, uploads PNG/WAV/MP4, polls jobs, exports exact originals, checks rejection from another tenant, runs 24 concurrent-workload requests and closes case. No cloud or external IdP used.
The bundled release manifest pins model and benchmark bytes. Calculate SHA-256:
```bash
python -c "import hashlib; print(hashlib.sha256(open('models/v2/release.json','rb').read()).hexdigest())"
```
Production mode requires MF_MODEL_MANIFEST_SHA256 and refuses mismatched files. All shipped scores remain research-only; no automated adverse decisions permitted.

## Real-data training
Prepare a licensed manifest with columns modality,path,group,label,split,sha256,dataset,license. Valid splits train,validation,test; group by source video/person/speaker/session; all derivatives stay in same split; duplicate exact bytes and group leaks rejected. Separate datasets/generators for independent holdout. Use `python -m research.v2_train --manifest dataset/manifest.csv --output candidate` or add `--backend torch --device cuda --mlflow`. Real-data output is unverified and not automatically promoted. Default uses CPU sklearn; no GPU or real data required for demo.

For raw tensor CNN, install requirements-research.txt and run:
```bash
python -m research.deep_media --manifest dataset/manifest.csv --modality image --output deep/image --epochs 10 --device cuda
# Multi-GPU (Linux with CUDA/DDP configured):
torchrun --nproc-per-node=2 -m research.deep_media --manifest dataset/manifest.csv --modality image --output deep/image --epochs 10 --device cuda
```
Repeat for audio/video. Decoder needs torch+safetensors and mounted deep artifacts; configure MF_DEEP_MODEL_DIR and MF_DEEP_IMAGE_MANIFEST_SHA256 etc. Unexecuted optional path; no claims about results. Hugging Face pretrained encoders, facial tracking, official challenge metrics, real demographic/codec slices are further research work.

## Deployment / operations / research
- docs/DEPLOYMENT.md: architecture, secrets, production Compose, security boundary and release gates.
- docs/OPERATIONS.md: case workflow, queue, evidence, audit, troubleshooting, recovery and API.
- docs/RESEARCH.md: dataset methodology, limitations, reproduction and real-data requirements.
- deploy/README.md: private staging configuration.
- docs/AISX_MediaForensicsIQ_v2_Validation_Report.pdf: report with actual executed results.
- docs/v1_reference_report.pdf: previous version report.
