"""Optional research CNN serving only from locally pinned safetensors artifacts."""
import os,hashlib,json
from pathlib import Path
def score(path,modality):
    root=os.getenv("MF_DEEP_MODEL_DIR")
    if not root:return {"status":"unavailable","reason":"No deep-media artifact configured"}
    from research.deep_media import tensor_input,build_model
    import torch
    from safetensors.torch import load_file
    p=Path(root)/modality;manifest=p/"manifest.json";weights=p/"weights.safetensors"
    data=manifest.read_bytes()
    pin=os.getenv("MF_DEEP_"+modality.upper()+"_MANIFEST_SHA256","")
    if hashlib.sha256(data).hexdigest()!=pin:raise ValueError("Deep model manifest not pinned")
    spec=json.loads(data)
    if spec["modality"]!=modality or spec["architecture"]!="tensor_cnn_v1" or hashlib.sha256(weights.read_bytes()).hexdigest()!=spec["weights_sha256"]:raise ValueError("Deep artifact mismatch")
    model=build_model(modality);model.load_state_dict(load_file(str(weights)),strict=True);model.eval()
    with torch.no_grad():p1=float(torch.sigmoid(model(torch.from_numpy(tensor_input(path,modality).copy())[None])).item())
    return {"status":"experimental","score":p1,"threshold":spec["threshold"],"flag":p1>=spec["threshold"],"model_id":spec["weights_sha256"],"warning":"External model not independently validated"}
