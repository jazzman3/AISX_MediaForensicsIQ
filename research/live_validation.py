"""Live HTTP test with separate API, decoder and durable worker processes, local SQLite.
No cloud, no external data, no real identity provider. Ephemeral keys and ports destroyed.
"""
import os,sys,tempfile,subprocess,time,json,hashlib,base64,socket,contextlib,statistics,concurrent.futures
from pathlib import Path
import httpx,jwt,numpy as np
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from research.demo_assets import run as demo
def port():
    with socket.socket() as s:s.bind(("127.0.0.1",0));return s.getsockname()[1]
def wait(url):
    for _ in range(200):
        try:
            if httpx.get(url,timeout=1,trust_env=False).status_code==200:return
        except httpx.HTTPError:pass
        time.sleep(.1)
    raise RuntimeError("Readiness timeout")
def run():
    started=time.monotonic()
    with tempfile.TemporaryDirectory() as t,contextlib.ExitStack() as stack:
        p=Path(t);key=rsa.generate_private_key(public_exponent=65537,key_size=2048);jwk=json.loads(RSAAlgorithm.to_jwk(key.public_key()));jwk.update(kid="live",use="sig",alg="RS256");(p/"jwks.json").write_text(json.dumps({"keys":[jwk]}))
        pa,pd=port(),port();url=f"http://127.0.0.1:{pa}";du=f"http://127.0.0.1:{pd}";env={**os.environ,"MF_MODE":"production","MF_DB":str(p/"test.sqlite"),"MF_DATABASE_URL":"","MF_JWT_ISSUER":"https://live.test","MF_JWT_AUDIENCE":"media-api","MF_JWKS_FILE":str(p/"jwks.json"),"MF_VAULT_KEY":base64.b64encode(os.urandom(32)).decode(),"MF_AUDIT_KEY":base64.b64encode(os.urandom(32)).decode(),"MF_MODEL_MANIFEST_SHA256":hashlib.sha256(Path("models/v2/release.json").read_bytes()).hexdigest(),"MF_DECODER_URL":du,"MF_DECODER_TOKEN":os.urandom(32).hex(),"OPENBLAS_NUM_THREADS":"1","OMP_NUM_THREADS":"1"}
        def launch(label,args,e):
            log=stack.enter_context((p/(label+".log")).open("w"))
            proc=subprocess.Popen([sys.executable,*args],env=e,stdout=log,stderr=log)
            def stop():
                proc.terminate()
                try:proc.wait(timeout=5)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
            stack.callback(stop);return proc
        decoder_env={k:v for k,v in env.items() if k not in ("MF_VAULT_KEY","MF_AUDIT_KEY","MF_DB","MF_DATABASE_URL","MF_JWKS_FILE")}
        launch("decoder",["-m","uvicorn","app.decoder_service:app","--host","127.0.0.1","--port",str(pd),"--log-level","warning"],decoder_env);wait(du+"/health")
        launch("api",["-m","uvicorn","app.main:app","--host","127.0.0.1","--port",str(pa),"--log-level","warning"],env);wait(url+"/ready")
        launch("worker",["-m","app.worker"],env)
        def headers(role,subject,tenant="live"):
            n=int(time.time());return {"Authorization":"Bearer "+jwt.encode({"iss":"https://live.test","aud":"media-api","iat":n,"exp":n+300,"sub":subject,"tenant_id":tenant,"role":role},key,algorithm="RS256",headers={"kid":"live","typ":"at+jwt"})}
        ah=headers("analyst","alice");rh=headers("reviewer","ruth")
        with httpx.Client(timeout=25,trust_env=False) as c:
            cid=c.post(url+"/api/cases",headers=ah,json={"title":"Live synthetic fixture study"}).raise_for_status().json()["id"];case=url+"/api/cases/"+cid
            demo(p/"demo");assets=[("image","injected_seam.png"),("audio","steady_tone.wav"),("video","repeated_frames.mp4")];jobs=[];enqueue_lat=[]
            for m,name in assets:
                ts=time.perf_counter();r=c.post(case+"/media",params={"modality":m,"filename":name},headers={**ah,"Idempotency-Key":name},content=(p/"demo"/name).read_bytes()).raise_for_status();assert r.status_code==202
                jobs.append((r.json()["id"],name));enqueue_lat.append((time.perf_counter()-ts)*1000)
            st=time.perf_counter()
            for _ in range(300):
                statuses=[c.get(url+"/api/jobs/"+j,headers=ah).raise_for_status().json()["state"] for j,_ in jobs]
                if all(s in ("succeeded","failed") for s in statuses):break
                time.sleep(.2)
            assert statuses==["succeeded"]*3,statuses;job_seconds=time.perf_counter()-st
            originals=[]
            for j,name in jobs:
                res=c.get(url+"/api/jobs/"+j+"/original",headers=rh).raise_for_status()
                originals.append(res.content==(p/"demo"/name).read_bytes())
            assert all(originals)
            body={"attempts":2,"device_changes":1,"failed_challenges":0,"session_seconds":60,"event_gap_cv":.5,"velocity":3}
            def behavior(i):
                ts=time.perf_counter();rr=httpx.post(case+"/behavior",json=body,headers=ah,timeout=20,trust_env=False);return rr.status_code,(time.perf_counter()-ts)*1000
            t0=time.perf_counter()
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:results=list(ex.map(behavior,range(24)))
            elapsed=time.perf_counter()-t0;assert all(s==200 for s,_ in results),results
            lat=[v for _,v in results];assert c.get(case,headers=headers("analyst","bob","other")).status_code==404
            assert c.post(case+"/review",headers=rh,json={"decision":"inconclusive","note":"Synthetic research fixtures; no real evidence."}).raise_for_status().json()["state"]=="closed"
            rep=c.get(case+"/report",headers=rh).raise_for_status().json();assert rep["audit_chain"]["valid"]
            report={"profile":"local JWT production-path test; SQLite; separate API, worker, private decoder processes","fixture_jobs":len(jobs),"job_statuses":statuses,"original_byte_matches":originals,"job_wait_seconds":job_seconds,"enqueue_ms":enqueue_lat,"concurrent_behavior_requests":24,"concurrency":4,"successful_requests":sum(s==200 for s,_ in results),"behavior_requests_per_second":24/elapsed,"behavior_latency_ms":{"p50":float(np.percentile(lat,50)),"p95":float(np.percentile(lat,95)),"max":max(lat)},"cross_tenant_denied":True,"case_closed":True,"audit_valid":True,"total_seconds":time.monotonic()-started,"limitations":"Local smoke/load observation, not SLO, cloud or PostgreSQL benchmark; no real identity provider."}
            Path("research/v2/live_validation.json").write_text(json.dumps(report,indent=2)+"\n");print(json.dumps(report,indent=2))
if __name__=="__main__":run()
