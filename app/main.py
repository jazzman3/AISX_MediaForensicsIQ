import asyncio, hashlib, hmac, json, os, tempfile, uuid
from pathlib import Path
from contextlib import asynccontextmanager
from typing import Literal
import numpy as np
from fastapi import FastAPI, Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ConfigDict
from starlette.concurrency import run_in_threadpool
from . import store, models, provenance, worker
from .security import authenticate, settings, mode, Principal
from cryptography.exceptions import InvalidTag
from .features import extract, EXTENSIONS, FEATURES
MAX_UPLOAD=25*1024*1024
MAX_JSON=64*1024
GATE=asyncio.Semaphore(2)
STATIC=Path(__file__).parent/"static"
@asynccontextmanager
async def lifespan(app):
    settings()
    from .registry import validate
    validate(models.MODEL_DIR,mode()=="production")
    store.init()
    yield
app=FastAPI(title="AISX MediaForensicsIQ",version="2.0.0",lifespan=lifespan)
app.mount("/static",StaticFiles(directory=STATIC),name="assets")
@app.middleware("http")
async def guards(request,call_next):
    size=request.headers.get("content-length")
    limit=MAX_UPLOAD if request.url.path.endswith("/media") else MAX_JSON
    if size:
        try:
            if not 0<=int(size)<=limit: return JSONResponse({"detail":"Request too large"},413)
        except ValueError: return JSONResponse({"detail":"Invalid Content-Length"},400)
    if request.method in ("POST","PUT","PATCH") and not request.url.path.endswith("/media"):
        body=bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body)>limit: return JSONResponse({"detail":"Request too large"},413)
        # Starlette caches the bounded body before routing.
        request._body=bytes(body)
    response=await call_next(request)
    response.headers["X-Content-Type-Options"]="nosniff"
    response.headers["X-Frame-Options"]="DENY"
    response.headers["Cache-Control"]="no-store"
    response.headers["Content-Security-Policy"]="default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'"
    return response
auth=authenticate
def analyst(role=Depends(auth)):
    if role.role!="analyst": raise HTTPException(403,"Analyst role required")
    return role
def reviewer(role=Depends(auth)):
    if role.role!="reviewer": raise HTTPException(403,"Reviewer role required")
    return role
class Input(BaseModel):
    model_config=ConfigDict(extra="forbid",allow_inf_nan=False)
class CaseIn(Input):
    title:str=Field(min_length=3,max_length=120)
class BehaviorIn(Input):
    attempts:int=Field(ge=0,le=10000)
    device_changes:int=Field(ge=0,le=10000)
    failed_challenges:int=Field(ge=0,le=10000)
    session_seconds:float=Field(gt=0,le=86400)
    event_gap_cv:float=Field(ge=0,le=100)
    velocity:float=Field(ge=0,le=10000,description="Events per minute, supplied by authorized telemetry source")
class IdentityIn(Input):
    expected_challenge_id:str=Field(min_length=8,max_length=128)
    observed_challenge_id:str=Field(min_length=8,max_length=128)
    challenge_age_seconds:float=Field(ge=0,le=86400)
    presentation_checks:Literal["passed","failed","not_performed"]
    server_challenge:bool=False
    source:str=Field(min_length=3,max_length=120,description="Authorized external verification provider or analyst")
class ReviewIn(Input):
    decision:Literal["escalate","inconclusive","dismiss","confirmed_by_human"]
    note:str=Field(min_length=10,max_length=2000)
@app.exception_handler(KeyError)
async def not_found(request,e): return JSONResponse({"detail":"Case not found"},404)
@app.exception_handler(InvalidTag)
async def integrity_error(request,e): return JSONResponse({"detail":"Evidence integrity check failed"},409)
@app.exception_handler(ValueError)
async def invalid(request,e): return JSONResponse({"detail":"Invalid input or state; consult API constraints"},422)
@app.get("/",include_in_schema=False)
def index(): return FileResponse(STATIC/"index.html")
@app.get("/health")
def health(): return {"status":"ok","mode":mode(),"model_classification":"research_only"}
@app.get("/api/session")
def session(role=Depends(auth)): return {"role":role.role,"subject":role.subject,"tenant":role.tenant}
@app.get("/api/cases")
def cases(role=Depends(auth)): return store.list_cases(role)
@app.post("/api/cases",status_code=201)
def create(value:CaseIn,role=Depends(analyst)): return store.create(value.title,role)
def fusion(case):
    # Deduplicate byte-identical evidence so repeat submissions cannot inflate risk.
    seen=set(); modality_scores={}; issues=[]
    for e in case["evidence"]:
        key=(e["modality"],e["digest"])
        if key in seen: continue
        seen.add(key); r=e["result"]
        if r.get("score") is not None:
            modality_scores[e["modality"]]=max(modality_scores.get(e["modality"],0),r["score"])
        if r.get("flag"): issues.append(e["modality"])
    return {"status":"review_required" if issues else "inconclusive","flagged_modalities":sorted(set(issues)),"max_experimental_score":max(modality_scores.values(),default=None),"modality_scores":modality_scores,"coverage":len(modality_scores),"limitations":"Max score is a prioritization signal, not a calibrated probability. No automated fraud determination; missing modalities are not negative evidence."}
@app.get("/api/cases/{cid}")
def detail(cid:str,role=Depends(auth)):
    c=store.get(cid,role); return {**c,"fusion":fusion(c)}
@app.post("/api/cases/{cid}/media")
async def media(cid:str,request:Request,modality:Literal["image","video","audio"],filename:str,role=Depends(analyst),idempotency_key:str|None=Header(default=None)):
    if store.get(cid,role)["state"] not in ("open","escalated"):raise HTTPException(409,"Case not open")
    suffix=Path(filename).suffix.lower()
    if suffix not in EXTENSIONS[modality]:raise HTTPException(415,"Unsupported extension")
    if mode()=="production" and not idempotency_key:raise HTTPException(400,"Idempotency-Key required")
    idem=idempotency_key or str(uuid.uuid4())
    if not 1<=len(idem)<=128:raise HTTPException(400,"Invalid Idempotency-Key")
    try:await asyncio.wait_for(GATE.acquire(),2)
    except TimeoutError:raise HTTPException(503,"Capacity busy")
    try:
        raw=bytearray()
        async for block in request.stream():
            if len(raw)+len(block)>MAX_UPLOAD:raise HTTPException(413,"Media exceeds 25 MiB")
            raw.extend(block)
        if not raw:raise HTTPException(400,"Empty upload")
        j=await run_in_threadpool(store.submit,cid,modality,suffix,hashlib.sha256(raw).hexdigest(),bytes(raw),idem,role)
        if mode()=="production":
            return JSONResponse(j,202)
        # Backwards-compatible synchronous demo, same durable queue and worker pipeline.
        if j["state"]=="queued":await run_in_threadpool(worker.run_one,j["id"])
        j=store.job(j["id"],role)
        if j["state"]=="failed":raise HTTPException(422,j["error"])
        if j["state"]!="succeeded":return JSONResponse(j,202)
        return store.get(cid,role)
    finally:GATE.release()
@app.get("/api/cases/{cid}/jobs")
def jobs(cid:str,role=Depends(auth)):return store.list_jobs(cid,role)
@app.get("/api/jobs/{jid}")
def job(jid:str,role=Depends(auth)):return store.job(jid,role)
@app.get("/api/jobs/{jid}/original")
def original(jid:str,role=Depends(reviewer)):
    raw,suffix,digest=store.original(jid,role)
    return Response(raw,media_type="application/octet-stream",headers={"Content-Disposition":f"attachment; filename=evidence-{jid}{suffix}","X-Evidence-SHA256":digest})
@app.delete("/api/jobs/{jid}/original")
def purge(jid:str,role=Depends(reviewer)):return store.purge(jid,role)
@app.get("/ready")
def ready():
    from . import models
    with store.db() as c:c.execute("SELECT 1").fetchone()
    ok=all((models.MODEL_DIR/(m+".json")).is_file() for m in FEATURES)
    return JSONResponse({"ready":ok},200 if ok else 503)
@app.post("/api/cases/{cid}/behavior")
def behavior(cid:str,value:BehaviorIn,role=Depends(analyst)):
    d=value.model_dump(); result=models.score("behavior",[d[k] for k in FEATURES["behavior"]]); result["input_source"]="Analyst supplied, not independently authenticated"
    return store.record(cid,"behavior",hashlib.sha256(store.canonical(d).encode()).hexdigest(),result,role)
@app.post("/api/cases/{cid}/challenge")
def challenge(cid:str,role=Depends(analyst)): return store.issue_challenge(cid,role)
@app.post("/api/cases/{cid}/identity")
def identity(cid:str,value:IdentityIn,role=Depends(analyst)):
    mismatch=not hmac.compare_digest(value.expected_challenge_id.encode(),value.observed_challenge_id.encode())
    reasons=[]
    if mismatch: reasons.append("Challenge identifiers mismatch")
    if value.challenge_age_seconds>120: reasons.append("Challenge is stale (>120s policy)")
    if value.presentation_checks=="failed": reasons.append("External presentation check reported failure")
    if value.presentation_checks=="not_performed": reasons.append("Presentation check not performed")
    result={"status":"review_required" if reasons else "inconclusive","flag":bool(reasons),"score":None,"reasons":reasons,"source":value.source,"challenge_mode":"server_issued" if value.server_challenge else "external_assertion","limitation":"Checks challenge consistency and analyst/provider assertions; does not bind identity, verify liveness or authenticate the source. No biometric identification."}
    return store.record(cid,"identity",hashlib.sha256(store.canonical(value.model_dump()).encode()).hexdigest(),result,role,challenge=value.expected_challenge_id if value.server_challenge else None)
@app.post("/api/cases/{cid}/review")
def review(cid:str,value:ReviewIn,role=Depends(reviewer)): return store.review(cid,value.decision,value.note,role)
@app.get("/api/cases/{cid}/report")
def report(cid:str,role=Depends(auth)):
    case=store.get(cid,role); payload={"product":"AISX MediaForensicsIQ","report_version":2,"case":case,"fusion":fusion(case),"audit_chain":store.verify(role),"notice":"Research support only; encrypted originals are retained until authorized purge. No automated adverse decisions."}
    return Response(json.dumps(payload,indent=2),media_type="application/json",headers={"Content-Disposition":f'attachment; filename="forensic-{case["id"]}.json"'})
@app.get("/api/audit/verify")
def audit(role=Depends(reviewer)): return store.verify(role)
@app.get("/api/benchmark")
def benchmark(role=Depends(auth)):
    p=models.MODEL_DIR/"benchmark.json"
    if not p.exists(): raise HTTPException(404,"Benchmark not installed")
    return json.loads(p.read_text())

class Checkpoint(Input):
    tenant:str=Field(min_length=1,max_length=128)
    events:int=Field(ge=0)
    head:str=Field(pattern="^[a-f0-9]{64}$")
    checkpoint_mac:str=Field(pattern="^[a-f0-9]{64}$")
@app.post("/api/audit/checkpoint/verify")
def checkpoint(value:Checkpoint,role=Depends(reviewer)):
    return store.verify_checkpoint(value.tenant,value.events,value.head,value.checkpoint_mac,role)

@app.get("/api/metrics")
def metrics(role=Depends(reviewer)):
    with store.db() as c:
        counts={r["state"]:r["n"] for r in c.execute("SELECT state,COUNT(*) AS n FROM jobs WHERE tenant=? GROUP BY state",(role.tenant,)).fetchall()}
        cases={r["state"]:r["n"] for r in c.execute("SELECT state,COUNT(*) AS n FROM cases WHERE tenant=? GROUP BY state",(role.tenant,)).fetchall()}
    return {"jobs":counts,"cases":cases,"classification":"research_only"}
