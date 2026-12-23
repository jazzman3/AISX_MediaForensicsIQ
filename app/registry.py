"""Hash-pinned local model release. No model supplied by request; no network loading."""
import hashlib,json,os
from pathlib import Path
from .features import FEATURES
DEFAULT=Path(__file__).resolve().parents[1]/"models"/"v2"
def validate(root:Path,required=False):
    p=root/"release.json"
    if not p.is_file():
        if required:raise RuntimeError("Model release manifest missing")
        return None
    data=p.read_bytes();hash_=hashlib.sha256(data).hexdigest();pin=os.getenv("MF_MODEL_MANIFEST_SHA256","")
    if required and (not pin or hash_!=pin):raise RuntimeError("Model release pin mismatch")
    if pin and hash_!=pin:raise RuntimeError("Model release pin mismatch")
    spec=json.loads(data)
    if spec["classification"]!="research_only":raise RuntimeError("Only research models approved in this build")
    names=set(FEATURES)|{"benchmark"}
    if set(spec["sha256"])!=names:raise RuntimeError("Incomplete model manifest")
    for name,digest in spec["sha256"].items():
        f=root/(name+".json")
        if not f.is_file() or f.stat().st_size>3_000_000 or hashlib.sha256(f.read_bytes()).hexdigest()!=digest:raise RuntimeError("Model artifact hash mismatch")
    return spec
