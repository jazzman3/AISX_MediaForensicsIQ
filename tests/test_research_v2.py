import hashlib,json,os,tempfile,unittest,shutil
from pathlib import Path
from unittest.mock import patch
import numpy as np
from app import models,registry
from research.train import fixtures
from research.v2_train import external,threshold_at_fpr
class ResearchV2(unittest.TestCase):
    def test_registry_tamper(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)
            for f in models.MODEL_DIR.glob("*.json"):shutil.copy(f,p/f.name)
            pin=hashlib.sha256((p/"release.json").read_bytes()).hexdigest()
            with patch.dict(os.environ,{"MF_MODEL_MANIFEST_SHA256":pin}):
                self.assertIsNotNone(registry.validate(p,True))
                (p/"image.json").write_text("{}")
                with self.assertRaises(RuntimeError):registry.validate(p,True)
    def test_serving_parity(self):
        b=json.loads((models.MODEL_DIR/"benchmark.json").read_text())
        from research.train import split
        # Find one untouched test group and regenerate corresponding feature vector.
        for m,g,y,x,i in fixtures(42,160,True):
            if m=="image" and split(g,42)>=80:
                ref=next(r for r in b["models"][m]["test_predictions"] if r["sample"]==i)
                out=models.score(m,x)
                self.assertAlmostEqual(out["score"],ref["score"],places=6)
                self.assertEqual(out["flag"],ref["score"]>=b["models"][m]["threshold"])
                return
        self.fail("No matching fixture")
    def test_threshold_constraint(self):
        y=np.array([0,0,1,1]);p=np.array([.1,.8,.7,.9])
        t=threshold_at_fpr(y,p,0);self.assertEqual(float((p[y==0]>=t).mean()),0.)
    def test_source_manifest_rejects_leakage_or_duplicates(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)
            for i in [0,1]:Image.fromarray(np.full((32,32,3),100+i,dtype=np.uint8)).save(p/f"{i}.png")
            rows=["modality,path,group,label,split,sha256,dataset,license"]
            for i,split in enumerate(["train","test"]):
                rows.append(f"image,{i}.png,same-person,{i},{split},{hashlib.sha256((p/f'{i}.png').read_bytes()).hexdigest()},fixture,owned")
            f=p/"manifest.csv";f.write_text("\n".join(rows)+"\n")
            with self.assertRaisesRegex(ValueError,"leakage"):list(external(f))
