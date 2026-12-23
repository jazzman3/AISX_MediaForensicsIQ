"""Leased durable jobs with fenced completion. Decoder boundary can be a separate internal service."""
import hashlib, json, os, subprocess, sys, tempfile, time
from pathlib import Path
from cryptography.exceptions import InvalidTag
from . import store,models
from .security import unseal,settings,mode
def local_decode(raw,modality,suffix):
    from .features import EXTENSIONS
    if suffix not in EXTENSIONS.get(modality,set()):raise ValueError("Invalid media")
    with tempfile.TemporaryDirectory(prefix="mf2-") as temp:
        p=Path(temp)/("evidence"+suffix);p.write_bytes(raw)
        env={k:v for k,v in os.environ.items() if k in ("PATH","SYSTEMROOT","WINDIR","LANG","LC_ALL","TMP","TEMP","TMPDIR","MF_ENABLE_C2PA")}
        env.update({k:v for k,v in os.environ.items() if k.startswith("MF_DEEP_")})
        env.update(OPENBLAS_NUM_THREADS="1",OMP_NUM_THREADS="1",PYTHONDONTWRITEBYTECODE="1")
        # No app secrets or service credentials inherited. Not an OS sandbox by itself.
        proc=subprocess.run([sys.executable,"-m","app.decode_child",str(p),modality],capture_output=True,env=env,timeout=55)
        if proc.returncode or len(proc.stdout)>1_000_000:raise ValueError("Decode failed")
        return json.loads(proc.stdout)
def decode(raw,modality,suffix):
    url=os.getenv("MF_DECODER_URL")
    if url:
        import httpx
        try:
            with httpx.Client(timeout=65,follow_redirects=False,trust_env=False) as c:
                r=c.post(url.rstrip("/")+"/decode",params={"modality":modality,"suffix":suffix},content=raw,headers={"Authorization":"Bearer "+os.environ["MF_DECODER_TOKEN"]})
            if r.status_code==422:raise ValueError("Decode failed")
            if r.status_code!=200 or len(r.content)>1_000_000:raise RuntimeError("Decoder unavailable")
            return r.json()
        except httpx.HTTPError as e:raise RuntimeError("Decoder unavailable") from e
    if mode()=="production":raise RuntimeError("Production requires isolated decoder service")
    return local_decode(raw,modality,suffix)
def run_one(jid=None):
    j=store.claim(jid)
    if not j:return False
    try:
        raw=unseal(bytes(j["payload"]),store.aad(j["tenant"],j["case_id"],j["id"],j["digest"],j["modality"],j["suffix"]))
        if hashlib.sha256(raw).hexdigest()!=j["digest"]:raise ValueError("Hash mismatch")
        decoded=decode(raw,j["modality"],j["suffix"])
        result=models.score(j["modality"],decoded["vector"])
        result.update({"metadata":decoded["metadata"],"provenance":decoded["provenance"],"bytes":j["size"],"job_id":j["id"],"original_retained":True,"deep":decoded.get("deep",{"status":"unavailable"})})
        store.complete(j,result=result)
    except (ValueError,InvalidTag,subprocess.TimeoutExpired,KeyError,TypeError) as e:
        store.complete(j,error="Media invalid, integrity failure or model mismatch",retry=False)
    except (RuntimeError,OSError) as e:
        store.complete(j,error="Temporary worker dependency failure",retry=True)
    return True
def main():
    settings();
    from .registry import validate
    validate(models.MODEL_DIR,mode()=="production");store.init()
    if mode()=="production" and not (os.getenv("MF_DECODER_URL") and os.getenv("MF_DECODER_TOKEN")):raise RuntimeError("Decoder service configuration required")
    while True:
        if not run_one():time.sleep(.5)
if __name__=="__main__":main()
