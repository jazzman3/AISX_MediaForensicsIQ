import os, tempfile, time, json, base64, io, hashlib, unittest, subprocess, sys, socket
from pathlib import Path
from unittest.mock import patch
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from fastapi.testclient import TestClient
from PIL import Image
import numpy as np
from app import store,worker
from app.main import app
from app.security import Principal
from app.decoder_service import app as decoder
def free_port():
    with socket.socket() as s:s.bind(("127.0.0.1",0));return s.getsockname()[1]
class Enterprise(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        cls.jwk=json.loads(RSAAlgorithm.to_jwk(cls.key.public_key()));cls.jwk.update(kid="test-key",alg="RS256",use="sig")
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();p=Path(self.tmp.name);store.DB=p/"v2.sqlite";jwks=p/"jwks.json";jwks.write_text(json.dumps({"keys":[self.jwk]}))
        self.env=patch.dict(os.environ,{"MF_MODE":"production","MF_DATABASE_URL":"","MF_JWT_ISSUER":"https://issuer.example","MF_JWT_AUDIENCE":"media-api","MF_JWKS_FILE":str(jwks),"MF_VAULT_KEY":base64.b64encode(b"v"*32).decode(),"MF_AUDIT_KEY":base64.b64encode(b"a"*32).decode(),"MF_DECODER_TOKEN":"d"*40,"MF_MODEL_MANIFEST_SHA256":hashlib.sha256((Path(__file__).resolve().parents[1]/"models/v2/release.json").read_bytes()).hexdigest()},clear=False);self.env.start()
        self.client=TestClient(app);self.client.__enter__();self.a=self.headers("alpha","alice","analyst");self.r=self.headers("alpha","ruth","reviewer");self.b=self.headers("beta","bob","analyst")
        self.cid=self.client.post("/api/cases",headers=self.a,json={"title":"Alpha investigation"}).json()["id"]
        self.c="/api/cases/"+self.cid
    def tearDown(self):self.client.__exit__(None,None,None);self.env.stop();self.tmp.cleanup()
    def headers(self,tenant,subject,role,**overrides):
        n=int(time.time());claims={"iss":"https://issuer.example","aud":"media-api","iat":n,"exp":n+300,"sub":subject,"tenant_id":tenant,"role":role};claims.update(overrides)
        typ=claims.pop("_typ","at+jwt")
        return {"Authorization":"Bearer "+jwt.encode(claims,self.key,algorithm="RS256",headers={"kid":"test-key","typ":typ})}
    def asset(self):
        f=io.BytesIO();Image.fromarray(np.random.default_rng(2).integers(0,256,(96,96,3),dtype=np.uint8)).save(f,format="PNG");return f.getvalue()
    def submit(self,raw=None,key="fixture1",headers=None):
        return self.client.post(self.c+"/media",params={"modality":"image","filename":"fixture.png"},content=raw if raw is not None else self.asset(),headers={**(headers or self.a),"Idempotency-Key":key})
    def test_wrong_audience(self):self.assertEqual(self.client.get("/api/cases",headers=self.headers("alpha","alice","analyst",aud="wrong")).status_code,401)
    def test_expired(self):self.assertEqual(self.client.get("/api/cases",headers=self.headers("alpha","alice","analyst",exp=int(time.time())-30)).status_code,401)
    def test_id_token_denied(self):self.assertEqual(self.client.get("/api/cases",headers=self.headers("alpha","alice","analyst",_typ="JWT")).status_code,401)
    def test_wrong_issuer(self):self.assertEqual(self.client.get("/api/cases",headers=self.headers("alpha","alice","analyst",iss="https://other.example")).status_code,401)
    def test_tenant_isolation(self):
        self.assertEqual(self.client.get(self.c,headers=self.b).status_code,404)
        self.assertEqual(self.client.get("/api/cases",headers=self.b).json(),[])
        self.assertEqual(self.submit(headers=self.b).status_code,404)
        j=self.submit().json()
        self.assertEqual(self.client.get("/api/jobs/"+j["id"],headers=self.b).status_code,404)
        self.assertEqual(self.client.get(self.c+"/report",headers=self.b).status_code,404)
    def test_idempotency(self):
        a=self.submit();self.assertEqual(a.status_code,202,a.text)
        b=self.submit();self.assertEqual(a.json()["id"],b.json()["id"])
        self.assertEqual(self.submit(raw=b"changed").status_code,422)
    def test_missing_idempotency(self):
        self.assertEqual(self.client.post(self.c+"/media",params={"modality":"image","filename":"x.png"},content=self.asset(),headers=self.a).status_code,400)
    def test_encrypt_export_and_purge(self):
        raw=self.asset();j=self.submit(raw).json();jid=j["id"]
        with store.db() as c:
            row=c.execute("SELECT payload FROM jobs WHERE id=?",(jid,)).fetchone()
            self.assertNotIn(raw,bytes(row["payload"]))
        self.assertEqual(self.client.get("/api/jobs/"+jid+"/original",headers=self.a).status_code,403)
        ex=self.client.get("/api/jobs/"+jid+"/original",headers=self.r);self.assertEqual(ex.content,raw)
        self.assertEqual(ex.headers["X-Evidence-SHA256"],hashlib.sha256(raw).hexdigest())
        self.assertEqual(self.client.delete("/api/jobs/"+jid+"/original",headers=self.r).status_code,422)
        with patch.object(worker,"decode",side_effect=worker.local_decode):self.assertTrue(worker.run_one(jid))
        self.assertEqual(self.client.get("/api/jobs/"+jid,headers=self.r).json()["state"],"succeeded")
        self.assertEqual(self.client.post(self.c+"/review",headers=self.r,json={"decision":"inconclusive","note":"Insufficient independent evidence"}).status_code,200)
        self.assertEqual(self.client.delete("/api/jobs/"+jid+"/original",headers=self.r).status_code,200)
        self.assertEqual(self.client.get("/api/jobs/"+jid+"/original",headers=self.r).status_code,404)
        self.assertTrue(self.client.get("/api/audit/verify",headers=self.r).json()["valid"])
    def test_retry_and_fence(self):
        jid=self.submit().json()["id"];one=store.claim(jid)
        with store.db(True) as c:c.execute("UPDATE jobs SET lease_until=? WHERE id=?",(time.time()-1,jid))
        two=store.claim(jid);self.assertNotEqual(one["lease_token"],two["lease_token"])
        self.assertFalse(store.complete(one,error="stale"))
        self.assertTrue(store.complete(two,error="temporary",retry=True))
        three=store.claim(jid);self.assertEqual(three["attempts"],3)
        self.assertTrue(store.complete(three,error="temporary",retry=True))
        self.assertEqual(store.job(jid,Principal("alpha","alice","analyst"))["state"],"failed")
    def test_self_review(self):
        self.client.post(self.c+"/behavior",headers=self.a,json={"attempts":1,"device_changes":1,"failed_challenges":0,"session_seconds":30,"event_gap_cv":1,"velocity":1})
        self.assertEqual(self.client.post(self.c+"/review",headers=self.headers("alpha","alice","reviewer"),json={"decision":"dismiss","note":"Self review prohibited"}).status_code,422)
    def test_checkpoint_and_case_tamper(self):
        cp=self.client.get("/api/audit/verify",headers=self.r).json();cp.pop("valid")
        self.assertTrue(self.client.post("/api/audit/checkpoint/verify",headers=self.r,json=cp).json()["valid"])
        with store.db(True) as c:c.execute("UPDATE cases SET title='altered' WHERE id=?",(self.cid,))
        self.assertFalse(self.client.get("/api/audit/verify",headers=self.r).json()["valid"])
    def test_pending_review_blocked(self):
        self.client.post(self.c+"/behavior",headers=self.a,json={"attempts":1,"device_changes":1,"failed_challenges":0,"session_seconds":30,"event_gap_cv":1,"velocity":1})
        self.submit()
        self.assertEqual(self.client.post(self.c+"/review",headers=self.r,json={"decision":"dismiss","note":"Wait for all queued evidence"}).status_code,422)
    def test_decoder_http_auth_and_media(self):
        with TestClient(decoder) as d:
            self.assertEqual(d.post("/decode?modality=image&suffix=.png",content=self.asset()).status_code,401)
            r=d.post("/decode?modality=image&suffix=.png",content=self.asset(),headers={"Authorization":"Bearer "+"d"*40})
            self.assertEqual(r.status_code,200,r.text);self.assertEqual(len(r.json()["vector"]),9)
    def test_ciphertext_tamper(self):
        jid=self.submit().json()["id"]
        with store.db(True) as c:c.execute("UPDATE jobs SET payload=? WHERE id=?",(b"x"*64,jid))
        self.assertTrue(worker.run_one(jid))
        self.assertEqual(store.job(jid,Principal("alpha","alice","analyst"))["state"],"failed")
    def test_queue_quota(self):
        with patch.dict(os.environ,{"MF_MAX_PENDING":"1"}):
            self.assertEqual(self.submit(key="a").status_code,202)
            self.assertEqual(self.submit(key="b").status_code,422)
if __name__=="__main__":unittest.main()
