"""Out-of-distribution procedural stress check; intentionally not a public deepfake benchmark."""
import json, io, argparse
from pathlib import Path
import numpy as np
from scipy import ndimage
from PIL import Image
from app.features import image_features
from app.models import score
from research.train import metrics
def run(seed=991,output=Path("models/stress.json")):
    rng=np.random.default_rng(seed); results={}
    for quality in (95,65,30):
        labels=[]; scores=[]
        rng=np.random.default_rng(seed) # identical source scenes across compression levels
        for i in range(60):
            source=np.clip(ndimage.gaussian_filter(rng.random((96,96,3)),(2,2,0))+rng.normal(0,.04,(96,96,3)),0,1)
            edited=source.copy(); k=int(rng.integers(25,65)); edited[:,k:]=np.clip(edited[:,k:]+rng.uniform(.025,.12),0,1)
            for y,a in enumerate((source,edited)):
                f=io.BytesIO();Image.fromarray(np.uint8(a*255)).save(f,format="JPEG",quality=quality);f.seek(0)
                with Image.open(f) as im: x=image_features(np.asarray(im.convert("RGB"))/255)
                s=score("image",x);labels.append(y);scores.append(s["score"])
        results[str(quality)]=metrics(np.array(labels),np.array(scores),s["threshold"])
    report={"domain":"novel procedural scenes, JPEG compression, weaker seams and increased noise","seed":seed,"n_groups_per_quality":60,"model_sha256":s["model_id"],"metrics":results,"limitations":"Stress tests are not real-world image or deepfake detection results. Scores are conditional on the fixture distribution."}
    output.write_text(json.dumps(report,indent=2)+"\n");print(json.dumps(report,indent=2))
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--seed",type=int,default=991);p.add_argument("--output",type=Path,default=Path("models/stress.json"));a=p.parse_args();run(a.seed,a.output)
