"""Train a two-hidden-layer neural model and calibrate on independent groups.
Default uses sklearn on CPU; optional PyTorch path is compatible with same portable format.
External manifest: modality,path,group,label,split,sha256,dataset,license. Explicit splits required.
"""
import argparse,csv,hashlib,json,platform,os
from pathlib import Path
import numpy as np
from scipy.special import logit,expit
from sklearn.neural_network import MLPClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import roc_curve,brier_score_loss,log_loss,roc_auc_score
from research.train import fixtures,split,metrics
from app.features import FEATURES,extract
def external(path):
    root=path.resolve().parent;seen=set();group_split={}
    with path.open(newline="") as f:
        for r in csv.DictReader(f):
            m=r["modality"];g=r["group"];y=int(r["label"]);s=r["split"]
            if m not in ("image","video","audio") or y not in (0,1) or s not in ("train","validation","test") or not g or not r["dataset"] or not r["license"]:raise ValueError("Invalid manifest")
            if group_split.setdefault(g,s)!=s:raise ValueError("Group leakage across splits")
            p=(root/r["path"]).resolve()
            if not p.is_relative_to(root) or not p.is_file() or p.stat().st_size>25*1024*1024:raise ValueError("Invalid source file")
            h=hashlib.sha256(p.read_bytes()).hexdigest()
            if h!=r["sha256"] or h in seen:raise ValueError("Digest mismatch or duplicate")
            seen.add(h);v,_=extract(p,m);yield m,g,y,v,h,s
def fixture_rows(seed,groups):
    for m,g,y,x,i in fixtures(seed,groups,True):
        b=split(g,seed);yield m,g,y,x,i,"train" if b<60 else "validation" if b<80 else "test"
def ce(y,p):return float(brier_score_loss(y,p))
def eer(y,p):
    fpr,tpr,_=roc_curve(y,p);fnr=1-tpr;k=np.argmin(abs(fpr-fnr));return float((fpr[k]+fnr[k])/2)
def threshold_at_fpr(y,p,target=.05):
    # maximize recall subject to validation threshold FPR constraint; never tune on test
    candidates=[0.0,*sorted(set(map(float,p))),float(np.nextafter(1.,2.))]
    feasible=[]
    for t in candidates:
        pred=p>=t;fpr=float(pred[y==0].mean());rec=float(pred[y==1].mean())
        if fpr<=target:feasible.append((rec,-fpr,t))
    return max(feasible)[2]
def group_ci(y,p,g,threshold,seed=44):
    rng=np.random.default_rng(seed);u=np.unique(g);values=[]
    for _ in range(250):
        idx=np.concatenate([np.where(g==v)[0] for v in rng.choice(u,len(u),replace=True)])
        if len(set(y[idx]))==2:values.append(roc_auc_score(y[idx],p[idx]))
    return list(map(float,np.quantile(values,[.025,.975]))) if values else None
def run(args):
    rows=list(external(args.manifest) if args.manifest else fixture_rows(args.seed,args.groups));domain="licensed-external-unverified" if args.manifest else "procedural-fixtures-v2"
    out=args.output;out.mkdir(parents=True,exist_ok=True)
    report={"version":2,"domain":domain,"backend":args.backend,"seed":args.seed,"dataset_feature_sha256":hashlib.sha256(json.dumps([[m,g,y,x.tolist(),i,s] for m,g,y,x,i,s in rows],sort_keys=True,separators=(",",":")).encode()).hexdigest(),"train_source_sha256":hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),"features_sha256":hashlib.sha256(Path("app/features.py").read_bytes()).hexdigest(),"models":{},"limitations":"No field validation. Calibration and thresholds only for the provided data distribution; not a probability of fraud."}
    for m in sorted(set(x[0] for x in rows)):
        r=[x for x in rows if x[0]==m];x=np.stack([z[3] for z in r]);y=np.array([z[2] for z in r]);g=np.array([z[1] for z in r]);s=np.array([z[5] for z in r]);tr=s=="train";va=s=="validation";te=s=="test"
        if any(len(set(y[a]))!=2 for a in (tr,va,te)):raise ValueError("All splits need both labels")
        # group-disjoint calibration and threshold selection use disjoint halves of validation
        cal=va & np.array([int(hashlib.sha256(v.encode()).hexdigest()[:8],16)%2==0 for v in g]);th=va & ~cal
        if any(len(set(y[a]))!=2 for a in (cal,th)):raise ValueError("Validation needs both labels in each calibration half")
        scaler=StandardScaler().fit(x[tr]);z=scaler.transform(x)
        base=LogisticRegression(max_iter=1000,random_state=args.seed).fit(z[tr],y[tr]);bp=base.predict_proba(z)[:,1];bt=threshold_at_fpr(y[th],bp[th])
        if args.backend=="torch":
            import torch
            from torch import nn
            torch.manual_seed(args.seed);torch.use_deterministic_algorithms(True)
            device=torch.device(args.device); net=nn.Sequential(nn.Linear(z.shape[1],32),nn.ReLU(),nn.Linear(32,16),nn.ReLU(),nn.Linear(16,1)).to(device)
            tx=torch.tensor(z[tr],dtype=torch.float32,device=device);ty=torch.tensor(y[tr,None],dtype=torch.float32,device=device)
            opt=torch.optim.AdamW(net.parameters(),lr=.005)
            for _ in range(250):
                opt.zero_grad();loss=nn.functional.binary_cross_entropy_with_logits(net(tx),ty);loss.backward();opt.step()
            with torch.no_grad():raw=torch.sigmoid(net(torch.tensor(z,dtype=torch.float32,device=device))).cpu().numpy().ravel()
            weights=[{"w":net[i].weight.detach().cpu().numpy().T.tolist(),"b":net[i].bias.detach().cpu().numpy().tolist()} for i in (0,2,4)]
        else:
            net=MLPClassifier(hidden_layer_sizes=(32,16),activation="relu",solver="lbfgs",alpha=.01,max_iter=1000,random_state=args.seed).fit(z[tr],y[tr]);raw=net.predict_proba(z)[:,1];weights=[{"w":w.tolist(),"b":b.tolist()} for w,b in zip(net.coefs_,net.intercepts_)]
        logits=logit(np.clip(raw,1e-8,1-1e-8));calibrator=LogisticRegression(random_state=args.seed).fit(logits[cal,None],y[cal]);cp=calibrator.predict_proba(logits[:,None])[:,1];t=threshold_at_fpr(y[th],cp[th])
        artifact={"architecture":"mlp_v2","features":FEATURES[m],"mean":scaler.mean_.tolist(),"scale":scaler.scale_.tolist(),"layers":weights,"calibration":{"slope":float(calibrator.coef_[0,0]),"intercept":float(calibrator.intercept_[0]),"clip":1e-8},"threshold":t,"domain":domain}
        f=out/(m+".json");f.write_text(json.dumps(artifact,sort_keys=True,indent=2)+"\n")
        report["models"][m]={"model_sha256":hashlib.sha256(f.read_bytes()).hexdigest(),"threshold":t,"split_counts":{k:{"samples":int(v.sum()),"groups":len(set(g[v])),"group_ids":sorted(set(g[v]))} for k,v in (("train",tr),("calibration",cal),("threshold",th),("test",te))},"test":{**metrics(y[te],cp[te],t),"brier":ce(y[te],cp[te]),"eer":eer(y[te],cp[te]),"group_bootstrap_auc_95_ci":group_ci(y[te],cp[te],g[te],t)},"logistic_baseline":{**metrics(y[te],bp[te],bt),"brier":ce(y[te],bp[te]),"eer":eer(y[te],bp[te])},"test_predictions":[{"sample":r[i][4],"group":r[i][1],"label":int(y[i]),"score":float(cp[i]),"raw":float(raw[i]),"baseline":float(bp[i])} for i in np.where(te)[0]]}
    (out/"benchmark.json").write_text(json.dumps(report,sort_keys=True,indent=2)+"\n")
    print(json.dumps({m:v["test"] for m,v in report["models"].items()},indent=2))
    if args.mlflow:
        import mlflow
        with mlflow.start_run():
            mlflow.log_params({"domain":domain,"backend":args.backend,"seed":args.seed})
            for m,v in report["models"].items():mlflow.log_metrics({m+"_"+k:x for k,x in v["test"].items() if isinstance(x,(float,int))})
            mlflow.log_artifacts(str(out))
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--manifest",type=Path);p.add_argument("--seed",type=int,default=42);p.add_argument("--groups",type=int,default=160);p.add_argument("--backend",choices=["sklearn","torch"],default="sklearn");p.add_argument("--device",default="cpu");p.add_argument("--output",type=Path,default=Path("models/v2"));p.add_argument("--mlflow",action="store_true");run(p.parse_args())
