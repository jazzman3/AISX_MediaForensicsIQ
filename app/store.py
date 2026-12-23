"""Durable single-node SQLite or PostgreSQL store; tenant predicate in each case/job access.
New v2 database schema; do not point at a v1 database. PostgreSQL path requires psycopg.
"""
import os, sqlite3, json, uuid, hashlib, datetime, time, secrets, hmac
from pathlib import Path
from contextlib import contextmanager
from .security import Principal, sign, seal, unseal
DB=Path(os.getenv("MF_DB","data/v2.sqlite"))
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat()
def canonical(v): return json.dumps(v,sort_keys=True,separators=(",",":"),allow_nan=False)
def principal(actor):
    return actor if isinstance(actor,Principal) else Principal("demo",str(actor),str(actor))
def postgres(): return bool(os.getenv("MF_DATABASE_URL"))
class Conn:
    def __init__(self,c): self.c=c
    def execute(self,q,args=()):
        return self.c.execute(q.replace("?","%s") if postgres() else q,args)
@contextmanager
def db(write=False):
    if postgres():
        import psycopg
        from psycopg.rows import dict_row
        c=psycopg.connect(os.environ["MF_DATABASE_URL"],row_factory=dict_row)
    else:
        DB.parent.mkdir(parents=True,exist_ok=True);c=sqlite3.connect(DB,timeout=15);c.row_factory=sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON");c.execute("PRAGMA journal_mode=WAL")
    cx=Conn(c)
    try:
        if write:
            if postgres(): cx.execute("SELECT pg_advisory_xact_lock(71203102)")
            else: cx.execute("BEGIN IMMEDIATE")
        else:
            if postgres():cx.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            else:cx.execute("BEGIN")
        yield cx;c.commit()
    except Exception:c.rollback();raise
    finally:c.close()
def init():
    blob="BYTEA" if postgres() else "BLOB"
    with db(True) as c:
        # Refuse v1 rather than mutating existing investigations silently.
        if not postgres():
            cols=c.execute("PRAGMA table_info(cases)").fetchall()
            if cols and "tenant" not in [r["name"] for r in cols]: raise RuntimeError("v1 DB detected; use a new v2 DB and preserve v1 reports")
        statements=[
        "CREATE TABLE IF NOT EXISTS cases(id TEXT PRIMARY KEY,tenant TEXT NOT NULL,title TEXT NOT NULL,created TEXT NOT NULL,created_by TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'open',resolution TEXT,note TEXT)",
        "CREATE TABLE IF NOT EXISTS evidence(id TEXT PRIMARY KEY,case_id TEXT NOT NULL REFERENCES cases(id),tenant TEXT NOT NULL,modality TEXT NOT NULL,digest TEXT NOT NULL,created TEXT NOT NULL,result TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS challenges(id TEXT PRIMARY KEY,case_id TEXT NOT NULL REFERENCES cases(id),tenant TEXT NOT NULL,created TEXT NOT NULL,used INTEGER NOT NULL DEFAULT 0)",
        "CREATE TABLE IF NOT EXISTS audit(tenant TEXT NOT NULL,seq INTEGER NOT NULL,ts TEXT NOT NULL,actor TEXT NOT NULL,action TEXT NOT NULL,case_id TEXT NOT NULL,payload TEXT NOT NULL,prev TEXT NOT NULL,digest TEXT NOT NULL,PRIMARY KEY(tenant,seq))",
        f"CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,tenant TEXT NOT NULL,case_id TEXT NOT NULL REFERENCES cases(id),actor TEXT NOT NULL,modality TEXT NOT NULL,suffix TEXT NOT NULL,digest TEXT NOT NULL,size INTEGER NOT NULL,payload {blob},created TEXT NOT NULL,state TEXT NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,lease_until DOUBLE PRECISION,lease_token TEXT,error TEXT,evidence_id TEXT,idempotency TEXT NOT NULL,UNIQUE(tenant,case_id,idempotency))",
        "CREATE INDEX IF NOT EXISTS cases_tenant_idx ON cases(tenant,created)",
        "CREATE INDEX IF NOT EXISTS jobs_state_idx ON jobs(state,lease_until,created)",
        "CREATE INDEX IF NOT EXISTS evidence_case_idx ON evidence(tenant,case_id,created)"]
        for s in statements:c.execute(s)
def event(c,p,action,cid,payload):
    row=c.execute("SELECT seq,digest FROM audit WHERE tenant=? ORDER BY seq DESC LIMIT 1",(p.tenant,)).fetchone();prev=row["digest"] if row else "0"*64;seq=row["seq"]+1 if row else 1
    ts=now();body=canonical(payload);digest=sign(canonical([p.tenant,seq,ts,p.subject,action,cid,body,prev]))
    c.execute("INSERT INTO audit VALUES(?,?,?,?,?,?,?,?,?)",(p.tenant,seq,ts,p.subject,action,cid,body,prev,digest))
def case_row(c,cid,p,open_only=False):
    row=c.execute("SELECT * FROM cases WHERE id=? AND tenant=?",(cid,p.tenant)).fetchone()
    if not row:raise KeyError(cid)
    if open_only and row["state"] not in ("open","escalated"):raise ValueError("Case closed")
    return row
def create(title,actor):
    p=principal(actor);cid=str(uuid.uuid4())
    with db(True) as c:
        c.execute("INSERT INTO cases(id,tenant,title,created,created_by) VALUES(?,?,?,?,?)",(cid,p.tenant,title,now(),p.subject));event(c,p,"case_created",cid,{"title":title})
    return get(cid,p)
def get(cid,actor="analyst"):
    p=principal(actor)
    with db() as c:
        row=case_row(c,cid,p)
        es=[dict(r) for r in c.execute("SELECT * FROM evidence WHERE case_id=? AND tenant=? ORDER BY created,id",(cid,p.tenant)).fetchall()]
    for e in es:e["result"]=json.loads(e["result"])
    return {**dict(row),"evidence":es}
def list_cases(actor="analyst"):
    p=principal(actor)
    with db() as c:return [dict(r) for r in c.execute("SELECT id,title,created,state,resolution FROM cases WHERE tenant=? ORDER BY created DESC LIMIT 200",(p.tenant,)).fetchall()]
def _record(c,cid,modality,digest,result,p):
    eid=str(uuid.uuid4());body=canonical(result)
    c.execute("INSERT INTO evidence VALUES(?,?,?,?,?,?,?)",(eid,cid,p.tenant,modality,digest,now(),body));event(c,p,"evidence_added",cid,{"id":eid,"modality":modality,"sha256":digest,"result_sha256":hashlib.sha256(body.encode()).hexdigest()});return eid
def record(cid,modality,digest,result,actor,challenge=None):
    p=principal(actor)
    with db(True) as c:
        case_row(c,cid,p,True)
        if challenge:
            ch=c.execute("SELECT * FROM challenges WHERE id=? AND case_id=? AND tenant=?",(challenge,cid,p.tenant)).fetchone()
            if not ch or ch["used"]:raise ValueError("Challenge invalid or used")
            age=(datetime.datetime.now(datetime.timezone.utc)-datetime.datetime.fromisoformat(ch["created"])).total_seconds()
            if age>120:result["flag"]=True;result["status"]="review_required";result["reasons"].append("Server-issued challenge expired")
            c.execute("UPDATE challenges SET used=1 WHERE id=?",(challenge,))
        _record(c,cid,modality,digest,result,p)
    return get(cid,p)
def issue_challenge(cid,actor):
    p=principal(actor);nonce=secrets.token_urlsafe(24)
    with db(True) as c:
        case_row(c,cid,p,True);c.execute("INSERT INTO challenges(id,case_id,tenant,created) VALUES(?,?,?,?)",(nonce,cid,p.tenant,now()));event(c,p,"challenge_created",cid,{"challenge_hash":hashlib.sha256(nonce.encode()).hexdigest()})
    return {"challenge_id":nonce,"expires_seconds":120}
def review(cid,decision,note,actor):
    p=principal(actor)
    with db(True) as c:
        row=case_row(c,cid,p,True)
        if row["created_by"]==p.subject:raise ValueError("Case creator cannot review own case")
        if not c.execute("SELECT 1 FROM evidence WHERE case_id=? AND tenant=?",(cid,p.tenant)).fetchone():raise ValueError("Review requires evidence")
        if c.execute("SELECT 1 FROM jobs WHERE tenant=? AND case_id=? AND state IN ('queued','running')",(p.tenant,cid)).fetchone():raise ValueError("Pending jobs")
        state="escalated" if decision=="escalate" else "closed"
        c.execute("UPDATE cases SET state=?,resolution=?,note=? WHERE id=? AND tenant=?",(state,decision,note,cid,p.tenant));event(c,p,"review",cid,{"state":state,"decision":decision,"note":note})
    return get(cid,p)
def verify(actor="reviewer"):
    p=principal(actor)
    with db() as c:
        rows=c.execute("SELECT * FROM audit WHERE tenant=? ORDER BY seq",(p.tenant,)).fetchall()
        evidence={r["id"]:dict(r) for r in c.execute("SELECT * FROM evidence WHERE tenant=?",(p.tenant,)).fetchall()}
        cases={r["id"]:dict(r) for r in c.execute("SELECT * FROM cases WHERE tenant=?",(p.tenant,)).fetchall()}
    matched=set();states={};prev="0"*64
    for i,r in enumerate(rows,1):
        h=sign(canonical([p.tenant,i,r["ts"],r["actor"],r["action"],r["case_id"],r["payload"],prev]))
        if r["seq"]!=i or r["prev"]!=prev or not hmac.compare_digest(r["digest"],h):return {"valid":False,"first_invalid":r["seq"]}
        payload=json.loads(r["payload"]);cid=r["case_id"]
        if r["action"]=="case_created":states[cid]={"title":payload["title"],"state":"open","resolution":None,"note":None,"created_by":r["actor"]}
        if r["action"]=="review":
            if cid not in states:return {"valid":False,"reason":"Uncommitted case"}
            states[cid].update(state=payload["state"],resolution=payload["decision"],note=payload["note"])
        if r["action"]=="evidence_added":
            e=evidence.get(payload["id"])
            if not e or e["case_id"]!=cid or e["digest"]!=payload["sha256"] or e["modality"]!=payload["modality"] or hashlib.sha256(e["result"].encode()).hexdigest()!=payload["result_sha256"]:return {"valid":False,"reason":"Evidence commitment mismatch"}
            matched.add(e["id"])
        prev=h
    if matched!=set(evidence) or set(states)!=set(cases) or any(any(cases[cid][k]!=v for k,v in state.items()) for cid,state in states.items()):return {"valid":False,"reason":"Case or evidence commitment mismatch"}
    return {"valid":True,"events":len(rows),"head":prev,"tenant":p.tenant,"checkpoint_mac":sign(canonical([p.tenant,len(rows),prev]))}
def aad(tenant,cid,jid,digest,modality,suffix):return canonical([tenant,cid,jid,digest,modality,suffix])
def submit(cid,modality,suffix,digest,raw,idem,actor):
    p=principal(actor);jid=str(uuid.uuid4())
    if hashlib.sha256(raw).hexdigest()!=digest:raise ValueError("Digest mismatch")
    encrypted=seal(raw,aad(p.tenant,cid,jid,digest,modality,suffix))
    with db(True) as c:
        case_row(c,cid,p,True)
        old=c.execute("SELECT id,digest,modality,suffix FROM jobs WHERE tenant=? AND case_id=? AND idempotency=?",(p.tenant,cid,idem)).fetchone()
        if old:
            if old["digest"]!=digest or old["modality"]!=modality or old["suffix"]!=suffix:raise ValueError("Idempotency conflict")
            return job(old["id"],p,c)
        count=c.execute("SELECT COUNT(*) AS n FROM jobs WHERE tenant=? AND state IN ('queued','running')",(p.tenant,)).fetchone()["n"]
        storage=c.execute("SELECT COALESCE(SUM(size),0) AS n FROM jobs WHERE tenant=? AND payload IS NOT NULL",(p.tenant,)).fetchone()["n"]
        if count>=int(os.getenv("MF_MAX_PENDING","30")) or storage+len(raw)>int(os.getenv("MF_MAX_VAULT_BYTES","268435456")):raise ValueError("Tenant queue or vault quota exceeded")
        c.execute("INSERT INTO jobs(id,tenant,case_id,actor,modality,suffix,digest,size,payload,created,state,idempotency) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",(jid,p.tenant,cid,p.subject,modality,suffix,digest,len(raw),encrypted,now(),"queued",idem))
        event(c,p,"job_submitted",cid,{"job_id":jid,"digest":digest,"modality":modality,"suffix":suffix,"bytes":len(raw)})
        return job(jid,p,c)
def job(jid,actor,c=None):
    p=principal(actor)
    if c is None:
        with db() as cx:return job(jid,p,cx)
    row=c.execute("SELECT id,case_id,modality,digest,size,created,state,attempts,error,evidence_id FROM jobs WHERE id=? AND tenant=?",(jid,p.tenant)).fetchone()
    if not row:raise KeyError(jid)
    return dict(row)
def list_jobs(cid,actor):
    p=principal(actor)
    with db() as c:
        case_row(c,cid,p)
        return [dict(r) for r in c.execute("SELECT id,case_id,modality,digest,size,created,state,attempts,error,evidence_id FROM jobs WHERE tenant=? AND case_id=? ORDER BY created DESC LIMIT 200",(p.tenant,cid)).fetchall()]
def claim(jid=None):
    with db(True) as c:
        now_t=time.time()
        for r in c.execute("SELECT id,tenant,case_id FROM jobs WHERE state='running' AND lease_until<? AND attempts>=3",(now_t,)).fetchall():
            c.execute("UPDATE jobs SET state='failed',error='Retries exhausted',lease_token=NULL WHERE id=?",(r["id"],));event(c,Principal(r["tenant"],"worker","worker"),"job_failed",r["case_id"],{"job_id":r["id"]})
        r=c.execute("SELECT * FROM jobs WHERE attempts<3 AND (state='queued' OR (state='running' AND lease_until<?))"+(" AND id=?" if jid else "")+" ORDER BY created LIMIT 1",(now_t,jid) if jid else (now_t,)).fetchone()
        if not r:return None
        token=secrets.token_urlsafe(24);c.execute("UPDATE jobs SET state='running',attempts=attempts+1,lease_until=?,lease_token=? WHERE id=?",(now_t+120,token,r["id"]))
        return {**dict(r),"lease_token":token,"attempts":r["attempts"]+1}
def complete(j,result=None,error=None,retry=False):
    with db(True) as c:
        r=c.execute("SELECT * FROM jobs WHERE id=? AND state='running' AND lease_token=?",(j["id"],j["lease_token"])).fetchone()
        if not r or r["lease_until"]<time.time():return False
        p=Principal(r["tenant"],r["actor"],"analyst")
        if result is not None:
            case_row(c,r["case_id"],p,True)
            eid=_record(c,r["case_id"],r["modality"],r["digest"],result,p)
            c.execute("UPDATE jobs SET state='succeeded',evidence_id=?,lease_token=NULL,error=NULL WHERE id=?",(eid,r["id"]));event(c,Principal(p.tenant,"worker","worker"),"job_completed",r["case_id"],{"job_id":r["id"],"evidence_id":eid})
        else:
            state="queued" if retry and r["attempts"]<3 else "failed"
            c.execute("UPDATE jobs SET state=?,error=?,lease_token=NULL WHERE id=?",(state,error,r["id"]));event(c,Principal(p.tenant,"worker","worker"),"job_"+state,r["case_id"],{"job_id":r["id"],"error":error})
        return True
def original(jid,actor):
    p=principal(actor)
    with db(True) as c:
        r=c.execute("SELECT * FROM jobs WHERE id=? AND tenant=?",(jid,p.tenant)).fetchone()
        if not r or r["payload"] is None:raise KeyError(jid)
        raw=unseal(bytes(r["payload"]),aad(r["tenant"],r["case_id"],jid,r["digest"],r["modality"],r["suffix"]))
        if hashlib.sha256(raw).hexdigest()!=r["digest"]:raise ValueError("Evidence digest mismatch")
        event(c,p,"original_exported",r["case_id"],{"job_id":jid,"sha256":r["digest"]})
        return raw,r["suffix"],r["digest"]
def purge(jid,actor):
    p=principal(actor)
    with db(True) as c:
        r=c.execute("SELECT * FROM jobs WHERE id=? AND tenant=?",(jid,p.tenant)).fetchone()
        if not r:raise KeyError(jid)
        if case_row(c,r["case_id"],p)["state"]!="closed" or r["state"] not in ("succeeded","failed"):raise ValueError("Only closed, completed cases")
        c.execute("UPDATE jobs SET payload=NULL WHERE id=?",(jid,));event(c,p,"original_purged",r["case_id"],{"job_id":jid,"sha256":r["digest"]})
    return {"purged":True}

def verify_checkpoint(tenant,events,head,mac,actor):
    p=principal(actor)
    if tenant!=p.tenant or events<0 or not hmac.compare_digest(mac,sign(canonical([tenant,events,head]))):return {"valid":False}
    with db() as c:
        row=c.execute("SELECT digest FROM audit WHERE tenant=? AND seq=?",(tenant,events)).fetchone() if events else None
        expected=row["digest"] if row else "0"*64
    return {"valid":bool((events==0 or row is not None) and hmac.compare_digest(expected,head) and verify(p)["valid"])}
