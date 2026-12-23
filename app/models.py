"""Portable JSON linear models; no untrusted pickle or remote weight loading."""
import json, hashlib, os
from pathlib import Path
import numpy as np
from scipy.special import expit, logit as scipy_logit
from .features import FEATURES
from .registry import DEFAULT, validate
from .security import mode
MODEL_DIR=Path(os.getenv("MF_MODEL_DIR",DEFAULT))
def score(modality, vector):
    if mode()=="production":validate(MODEL_DIR,True)
    path=MODEL_DIR/f"{modality}.json"
    x=np.asarray(vector,float)
    if not np.isfinite(x).all(): raise ValueError("Non-finite features")
    if not path.is_file():
        return {"status":"unavailable","score":None,"model_id":None,"reason":"No installed model"}
    data=path.read_bytes(); m=json.loads(data)
    if m["features"]!=FEATURES[modality] or x.shape!=(len(m["features"]),): raise ValueError("Model schema mismatch")
    a=np.asarray(m["mean"]); s=np.asarray(m["scale"])
    if a.shape!=x.shape or s.shape!=x.shape or np.any(s<=0): raise ValueError("Invalid scaler")
    z=(x-a)/s
    if m.get("architecture","logistic_v1")=="mlp_v2":
        for i,layer in enumerate(m["layers"]):
            z=z@np.asarray(layer["w"])+np.asarray(layer["b"])
            if i<len(m["layers"])-1:z=np.maximum(z,0)
        raw=float(expit(z.item()))
        cal=m["calibration"]
        logit_value=float(scipy_logit(np.clip(raw,cal["clip"],1-cal["clip"]))*cal["slope"]+cal["intercept"])
        logit=logit_value
    elif m.get("architecture","logistic_v1")=="mlp_v1":
        hidden=np.maximum(np.asarray(m["w1"])@z+np.asarray(m["b1"]),0)
        logit=hidden@np.asarray(m["w2"])+m["b2"]
    elif m.get("architecture","logistic_v1")=="logistic_v1":
        logit=z@np.asarray(m["coef"])+m["intercept"]
    else: raise ValueError("Unknown model architecture")
    p=float(expit(logit))
    if not np.isfinite(p) or not np.isfinite(m["threshold"]): raise ValueError("Invalid model output")
    return {"status":"experimental","score":round(p,6),"threshold":m["threshold"],"flag":p>=m["threshold"],"model_id":hashlib.sha256(data).hexdigest(),"training_domain":m["domain"],"features":dict(zip(m["features"],map(float,x))),"model_architecture":m["architecture"],"reason":"Research score, not probability of fraud or proof of manipulation"}
