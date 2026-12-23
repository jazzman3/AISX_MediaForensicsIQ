import os, tempfile, unittest, io, subprocess, wave, json, shutil
from pathlib import Path
import numpy as np
from PIL import Image
from fastapi.testclient import TestClient
from app import store, models
from app.main import app
from app.features import FEATURES
from research.train import split
A="analyst-test-token-0000000000"; R="reviewer-test-token-000000000"
class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); store.DB=Path(self.tmp.name)/"db.sqlite"
        os.environ.update(MF_ANALYST_TOKEN=A,MF_REVIEWER_TOKEN=R)
        self.client=TestClient(app); self.client.__enter__()
        self.a={"Authorization":"Bearer "+A}; self.r={"Authorization":"Bearer "+R}
        self.cid=self.client.post("/api/cases",headers=self.a,json={"title":"Review fixture"}).json()["id"]
        self.base="/api/cases/"+self.cid
    def tearDown(self):
        self.client.__exit__(None,None,None); self.tmp.cleanup()
    def media(self,kind,name,b):
        return self.client.post(self.base+"/media",params={"modality":kind,"filename":name},content=b,headers=self.a)
    def behavior(self):
        return self.client.post(self.base+"/behavior",headers=self.a,json={"attempts":7,"device_changes":3,"failed_challenges":2,"session_seconds":30,"event_gap_cv":1,"velocity":12})
    def test_auth_and_roles(self):
        self.assertEqual(self.client.get("/api/cases").status_code,401)
        self.assertEqual(self.client.post("/api/cases",headers=self.r,json={"title":"Unauthorized"}).status_code,403)
        self.assertEqual(self.client.get("/api/audit/verify",headers=self.a).status_code,403)
    def test_image(self):
        f=io.BytesIO(); Image.fromarray(np.random.default_rng(1).integers(0,255,(96,96,3),dtype=np.uint8)).save(f,format="PNG")
        res=self.media("image","asset.png",f.getvalue()); self.assertEqual(res.status_code,200,res.text)
        e=res.json()["evidence"][0]; self.assertEqual(len(e["digest"]),64); self.assertEqual(e["result"]["status"],"experimental")
        self.assertEqual(e["result"]["provenance"]["status"],"unavailable")
    def test_bad_media(self):
        self.assertEqual(self.media("image","bad.png",b"bad").status_code,422)
        self.assertEqual(self.media("image","bad.exe",b"bad").status_code,415)
    @unittest.skipUnless(shutil.which("ffmpeg"),"ffmpeg absent")
    def test_audio(self):
        f=io.BytesIO()
        with wave.open(f,"wb") as w:
            w.setnchannels(1);w.setsampwidth(2);w.setframerate(16000);w.writeframes((2000*np.sin(2*np.pi*220*np.arange(32000)/16000)).astype("<i2").tobytes())
        res=self.media("audio","tone.wav",f.getvalue());self.assertEqual(res.status_code,200,res.text)
    @unittest.skipUnless(shutil.which("ffmpeg"),"ffmpeg absent")
    def test_video(self):
        p=Path(self.tmp.name)/"sample.mp4"
        subprocess.run(["ffmpeg","-hide_banner","-loglevel","error","-f","lavfi","-i","testsrc2=size=96x96:rate=4","-t","3","-c:v","mpeg4",str(p)],check=True)
        res=self.media("video","sample.mp4",p.read_bytes()); self.assertEqual(res.status_code,200,res.text)
        self.assertGreaterEqual(res.json()["evidence"][0]["result"]["metadata"]["frames_sampled"],3)
    def test_behavior_review_report(self):
        self.assertEqual(self.behavior().status_code,200)
        self.assertEqual(self.behavior().status_code,200)
        detail=self.client.get(self.base,headers=self.a).json(); self.assertEqual(detail["fusion"]["coverage"],1)
        review={"decision":"escalate","note":"Obtain external supporting evidence."}
        self.assertEqual(self.client.post(self.base+"/review",headers=self.a,json=review).status_code,403)
        self.assertEqual(self.client.post(self.base+"/review",headers=self.r,json=review).json()["state"],"escalated")
        self.assertEqual(self.client.post(self.base+"/review",headers=self.r,json={"decision":"inconclusive","note":"Independent verification inconclusive."}).json()["state"],"closed")
        self.assertEqual(self.behavior().status_code,422)
        res=self.client.get(self.base+"/report",headers=self.r); self.assertEqual(res.status_code,200);self.assertTrue(res.json()["audit_chain"]["valid"])
    def test_identity(self):
        res=self.client.post(self.base+"/identity",headers=self.a,json={"expected_challenge_id":"challenge001","observed_challenge_id":"challenge002","challenge_age_seconds":180,"presentation_checks":"not_performed","source":"External analyst"})
        self.assertEqual(res.status_code,200,res.text)
        self.assertTrue(res.json()["evidence"][0]["result"]["flag"])
        self.assertEqual(self.client.get(self.base,headers=self.a).json()["fusion"]["status"],"review_required")
    def test_validation_and_limit(self):
        self.assertEqual(self.client.post(self.base+"/behavior",headers=self.a,json={"attempts":-1}).status_code,422)
        self.assertEqual(self.client.post("/api/cases",headers=self.a,json={"title":"x"*70000}).status_code,413)
        self.assertEqual(self.client.get("/api/cases/missing",headers=self.a).status_code,404)
    def test_audit_tamper(self):
        self.behavior(); self.assertTrue(store.verify()["valid"])
        with store.db() as c:c.execute("UPDATE audit SET actor='modified' WHERE seq=1")
        self.assertFalse(store.verify()["valid"])
    def test_challenge_single_use(self):
        ch=self.client.post(self.base+"/challenge",headers=self.a).json()["challenge_id"]
        d={"expected_challenge_id":ch,"observed_challenge_id":ch,"challenge_age_seconds":1,"presentation_checks":"passed","source":"External analyst","server_challenge":True}
        self.assertEqual(self.client.post(self.base+"/identity",headers=self.a,json=d).status_code,200)
        self.assertEqual(self.client.post(self.base+"/identity",headers=self.a,json=d).status_code,422)
    def test_evidence_tamper(self):
        self.behavior()
        with store.db() as c:c.execute("UPDATE evidence SET result='{}'")
        self.assertFalse(store.verify()["valid"])
    def test_no_review_without_evidence(self):
        self.assertEqual(self.client.post(self.base+"/review",headers=self.r,json={"decision":"dismiss","note":"No evidence yet cannot close."}).status_code,422)
    def test_ui(self):
        self.assertEqual(self.client.get("/").status_code,200)
        self.assertIn("MediaForensicsIQ",self.client.get("/").text)
        self.assertEqual(self.client.get("/static/app.js").status_code,200)
    def test_benchmark(self):
        b=self.client.get("/api/benchmark",headers=self.a).json()
        self.assertEqual(set(b["models"]),set(FEATURES))
        for m,v in b["models"].items():
            g=[set(v["split_counts"][s]["group_ids"]) for s in ("train","calibration","threshold","test")]
            self.assertTrue(all(not a&b for i,a in enumerate(g) for b in g[i+1:]))
            import hashlib
            self.assertEqual(hashlib.sha256((models.MODEL_DIR/(m+".json")).read_bytes()).hexdigest(),v["model_sha256"])
            self.assertEqual(len(v["test_predictions"]),v["test"]["n"])
if __name__=="__main__": unittest.main()
