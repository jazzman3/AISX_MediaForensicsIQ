"""Train/evaluate with independent source groups. Default data are procedural fixtures, not real deepfakes."""
import argparse, csv, hashlib, json, platform, io
from PIL import Image
from pathlib import Path
import numpy as np
from scipy import ndimage
import sklearn
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score, average_precision_score, precision_score, recall_score, f1_score, confusion_matrix
from app.features import FEATURES, image_features, video_features, audio_features, extract

def split(group,seed):
    return int(hashlib.sha256(f"{seed}:{group}".encode()).hexdigest()[:8],16)%100

def fixtures(seed, groups, augment_image=False):
    rng=np.random.default_rng(seed)
    for i in range(groups):
        group=f"procedural-source-{i:04d}"
        # Smooth procedural scene with naturalistic noise; transformed counterpart has a localized seam.
        scene=np.clip(ndimage.gaussian_filter(rng.random((96,96,3)),(rng.uniform(1,3),rng.uniform(1,3),0)) + rng.normal(0,.025,(96,96,3)),0,1)
        edit=scene.copy(); k=rng.integers(25,65); edit[:,k:]=np.clip(edit[:,k:]+rng.uniform(.055,.19),0,1)
        t=np.arange(16000*2)/16000
        freq=rng.uniform(100,340)
        phase=2*np.pi*(freq*t+4*np.sin(2*np.pi*.6*t))
        voice=(np.sin(phase)+.4*np.sin(2*phase)+.2*np.sin(3*phase))*(.17+.08*np.sin(2*np.pi*rng.uniform(2,4)*t))+rng.normal(0,.015,len(t))
        tone=.2*np.sin(2*np.pi*freq*t)+rng.normal(0,.001,len(t))
        frames=np.stack([np.roll(scene,j,axis=1) for j in range(12)])
        altered=frames.copy(); altered[4:9]=altered[3]
        normal=[rng.integers(1,4),rng.integers(0,2),0,rng.uniform(35,250),rng.uniform(.1,1.1),rng.uniform(0,10)]
        anomalous=[rng.integers(4,15),rng.integers(1,6),rng.integers(0,5),rng.uniform(4,65),rng.uniform(.5,2),rng.uniform(5,25)]
        for modality, xs in {"image":[image_features(scene),image_features(edit)],"audio":[audio_features(voice),audio_features(tone)],"video":[video_features(frames),video_features(altered)],"behavior":[normal,anomalous]}.items():
            for label,x in enumerate(xs): yield modality,group,label,np.asarray(x,float),f"{group}:{modality}:{label}"
        if augment_image and split(group,seed)<80:
            # Train/validation augmentation only; test originals untouched.
            for quality in (95,65,30):
                for label,a in enumerate((scene,edit)):
                    f=io.BytesIO();Image.fromarray(np.uint8(a*255)).save(f,format="JPEG",quality=quality);f.seek(0)
                    with Image.open(f) as im: x=image_features(np.asarray(im.convert("RGB"))/255)
                    yield "image",group,label,x,f"{group}:image:{label}:jpeg{quality}"

def external(manifest):
    root=manifest.resolve().parent; seen={}
    with manifest.open(newline="") as f:
        for r in csv.DictReader(f):
            modality=r["modality"]; group=r["group"].strip(); label=int(r["label"])
            if modality not in ("image","audio","video") or not group or label not in (0,1): raise ValueError("Invalid manifest")
            p=(root/r["path"]).resolve()
            if not p.is_relative_to(root) or not p.is_file(): raise ValueError("Asset must be within manifest directory")
            h=hashlib.sha256(p.read_bytes()).hexdigest()
            if h in seen: raise ValueError("Duplicate media bytes in manifest")
            seen[h]=group
            x,_=extract(p,modality)
            yield modality,group,label,x,h

def metrics(y,p,threshold):
    pred=p>=threshold; tn,fp,fn,tp=confusion_matrix(y,pred,labels=[0,1]).ravel()
    return {"n":len(y),"precision":precision_score(y,pred,zero_division=0),"recall":recall_score(y,pred,zero_division=0),"f1":f1_score(y,pred,zero_division=0),"auroc":roc_auc_score(y,p),"average_precision":average_precision_score(y,p),"false_positive_rate":float(fp/(tn+fp)),"confusion_matrix":[[int(tn),int(fp)],[int(fn),int(tp)]]}
def pick(y,p):
    candidates=[0.5]+list(np.linspace(.05,.99,95))
    return float(max(candidates,key=lambda t:(f1_score(y,p>=t,zero_division=0),-abs(t-.5))))
def run(args):
    domain="procedural-fixtures-v1" if not args.manifest else "user-supplied-manifest-unverified"
    rows=list(external(args.manifest) if args.manifest else fixtures(args.seed,args.groups,args.augment_image))
    args.output.mkdir(parents=True,exist_ok=True)
    report={"domain":domain,"backend":args.backend,"augment_image":args.augment_image,"seed":args.seed,"dataset_feature_sha256":hashlib.sha256(json.dumps([[m,g,int(y),x.tolist(),sid] for m,g,y,x,sid in rows],sort_keys=True,separators=(",",":")).encode()).hexdigest(),"group_split":"SHA256(seed:group) buckets train < 60, validation 60-79, test >= 80","python":platform.python_version(),"numpy":np.__version__,"sklearn":sklearn.__version__,"source_sha256":hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),"feature_source_sha256":hashlib.sha256(Path("app/features.py").read_bytes()).hexdigest(),"models":{},"limitations":"Procedural transformations are not representative of real synthetic media; no field performance or forensic validity established." if not args.manifest else "Results depend on supplied labels, groups and dataset provenance; independent verification required."}
    for m in sorted(set(r[0] for r in rows)):
        r=[a for a in rows if a[0]==m]; groups=np.array([a[1] for a in r]); x=np.stack([a[3] for a in r]); y=np.array([a[2] for a in r]); b=np.array([split(g,args.seed) for g in groups]); splits=[b<60,(b>=60)&(b<80),b>=80]
        if any(len(set(y[z]))!=2 for z in splits): raise ValueError(f"{m}: all splits need both classes; add independent groups")
        tr,va,te=splits; scaler=StandardScaler().fit(x[tr]); scaled=scaler.transform(x)
        if args.backend=="torch":
            import torch
            from torch import nn
            torch.set_num_threads(1); torch.manual_seed(args.seed); torch.use_deterministic_algorithms(True)
            net=nn.Sequential(nn.Linear(x.shape[1],32),nn.ReLU(),nn.Linear(32,1))
            opt=torch.optim.AdamW(net.parameters(),lr=.01,weight_decay=.001)
            tx=torch.tensor(scaled[tr],dtype=torch.float32); ty=torch.tensor(y[tr,None],dtype=torch.float32)
            for _ in range(150):
                opt.zero_grad(); loss=nn.functional.binary_cross_entropy_with_logits(net(tx),ty); loss.backward(); opt.step()
            net.eval()
            with torch.no_grad(): probs=torch.sigmoid(net(torch.tensor(scaled,dtype=torch.float32))).numpy().ravel()
            weights={"architecture":"mlp_v1","w1":net[0].weight.detach().numpy().tolist(),"b1":net[0].bias.detach().numpy().tolist(),"w2":net[2].weight.detach().numpy()[0].tolist(),"b2":float(net[2].bias.detach().numpy()[0])}
        else:
            model=LogisticRegression(random_state=args.seed,max_iter=1000).fit(scaled[tr],y[tr])
            probs=model.predict_proba(scaled)[:,1]; weights={"architecture":"logistic_v1","coef":model.coef_[0].tolist(),"intercept":float(model.intercept_[0])}
        threshold=pick(y[va],probs[va]); pred=probs[te]
        # Baseline: constant training prevalence; identical untouched test split.
        constant=np.full(te.sum(),float(y[tr].mean()))
        portable={"features":FEATURES[m],"mean":scaler.mean_.tolist(),"scale":scaler.scale_.tolist(),"threshold":threshold,"domain":domain,**weights}
        out=args.output/f"{m}.json"; out.write_text(json.dumps(portable,sort_keys=True,indent=2)+"\n")
        report["models"][m]={"model_sha256":hashlib.sha256(out.read_bytes()).hexdigest(),"threshold":threshold,"split_counts":{k:{"samples":int(z.sum()),"groups":len(set(groups[z])),"group_ids":sorted(set(groups[z]))} for k,z in zip(("train","validation","test"),splits)},"test":metrics(y[te],pred,threshold),"constant_baseline":metrics(y[te],constant,.5),"test_predictions":[{"sample":r[i][4],"group":r[i][1],"label":int(y[i]),"score":float(p)} for i,p in zip(np.where(te)[0],pred)]}
    (args.output/"benchmark.json").write_text(json.dumps(report,indent=2,sort_keys=True)+"\n")
    if args.mlflow:
        import mlflow
        with mlflow.start_run():
            mlflow.log_params({"domain":domain,"seed":args.seed})
            for m,v in report["models"].items():
                mlflow.log_metrics({f"{m}_{k}":val for k,val in v["test"].items() if isinstance(val,(int,float))})
            mlflow.log_artifacts(str(args.output))
    print(json.dumps({k:v["test"] for k,v in report["models"].items()},indent=2))
if __name__=="__main__":
    p=argparse.ArgumentParser(); p.add_argument("--seed",type=int,default=42); p.add_argument("--groups",type=int,default=80); p.add_argument("--manifest",type=Path); p.add_argument("--output",type=Path,default=Path("models")); p.add_argument("--augment-image",action="store_true"); p.add_argument("--backend",choices=["logistic","torch"],default="logistic"); p.add_argument("--mlflow",action="store_true"); run(p.parse_args())
