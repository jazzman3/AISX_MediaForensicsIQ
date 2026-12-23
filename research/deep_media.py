"""Optional PyTorch end-to-end tensor CNN for licensed external media.
Train with explicit manifest splits, SHA-256, source groups. Supports image, video, audio,
single GPU or distributed DDP (torchrun). No real data or PyTorch runtime shipped.
Weights are safetensors; serving validates a locally pinned manifest before loading.
"""
import argparse,csv,hashlib,json,os
from pathlib import Path
import numpy as np
from PIL import Image
from scipy import signal
from app.features import ffmpeg
def tensor_input(path,modality):
    if modality=="image":
        with Image.open(path) as im:
            if im.width*im.height>16_000_000 or im.format not in ("JPEG","PNG","WEBP"):raise ValueError("Invalid image")
            return np.asarray(im.convert("RGB").resize((128,128)),dtype=np.float32).transpose(2,0,1)/255
    if modality=="video":
        raw=ffmpeg(path,["-map","0:v:0","-an","-vf","fps=2,scale=96:96","-frames:v","16","-pix_fmt","rgb24","-f","rawvideo"],16*96*96*3)
        x=np.frombuffer(raw,np.uint8).reshape(-1,96,96,3)
        if len(x)<3:raise ValueError("Video too short")
        ids=np.linspace(0,len(x)-1,8).round().astype(int)
        # 8 frames concatenated into channels retains temporal ordering.
        return x[ids].transpose(0,3,1,2).reshape(24,96,96).astype(np.float32)/255
    if modality=="audio":
        raw=ffmpeg(path,["-map","0:a:0","-vn","-ac","1","-ar","16000","-f","f32le"],15*16000*4)
        x=np.frombuffer(raw,np.float32)
        if len(x)<8000:raise ValueError("Audio too short")
        x=np.pad(x[:64000],(0,max(0,64000-len(x))))
        _,_,z=signal.stft(x,fs=16000,nperseg=512,noverlap=256)
        return np.log1p(np.abs(z[:128,:256])*100).astype(np.float32)[None,:,:]
    raise ValueError("Invalid modality")
def read_manifest(path,modality):
    root=path.resolve().parent;groups={};seen=set();rows=[]
    with path.open(newline="") as f:
        for r in csv.DictReader(f):
            if r["modality"]!=modality:continue
            p=(root/r["path"]).resolve();s=r["split"];g=r["group"];y=int(r["label"])
            if not p.is_relative_to(root) or not p.is_file() or p.stat().st_size>25*1024*1024 or s not in ("train","validation","test") or y not in (0,1) or not g or not r["dataset"] or not r["license"]:raise ValueError("Manifest invalid")
            if groups.setdefault(g,s)!=s:raise ValueError("Source-group leakage")
            h=hashlib.sha256(p.read_bytes()).hexdigest()
            if h!=r["sha256"] or h in seen:raise ValueError("Duplicate or corrupt source")
            seen.add(h);rows.append((p,y,g,s,h))
    for split in ("train","validation","test"):
        if set(r[1] for r in rows if r[3]==split)!={0,1}:raise ValueError("Every split needs both labels")
    return rows
def build_model(modality):
    from torch import nn
    channels={"image":3,"video":24,"audio":1}[modality]
    return nn.Sequential(nn.Conv2d(channels,32,3,padding=1),nn.BatchNorm2d(32),nn.ReLU(),nn.MaxPool2d(2),nn.Conv2d(32,64,3,padding=1),nn.BatchNorm2d(64),nn.ReLU(),nn.MaxPool2d(2),nn.Conv2d(64,128,3,padding=1),nn.ReLU(),nn.AdaptiveAvgPool2d((4,4)),nn.Flatten(),nn.Linear(2048,64),nn.ReLU(),nn.Linear(64,1))
def run(a):
    import torch
    from torch import nn
    from torch.utils.data import DataLoader,Dataset,DistributedSampler
    from torch.nn.parallel import DistributedDataParallel as DDP
    from safetensors.torch import save_file
    from research.v2_train import threshold_at_fpr,eer,group_ci
    from research.train import metrics
    from sklearn.metrics import brier_score_loss
    world=int(os.getenv("WORLD_SIZE","1"));rank=int(os.getenv("RANK","0"));local=int(os.getenv("LOCAL_RANK","0"))
    use_gpu=a.device=="cuda"
    if use_gpu:
        torch.cuda.set_device(local);device=torch.device(f"cuda:{local}")
    else:device=torch.device("cpu")
    if world>1:torch.distributed.init_process_group("nccl" if use_gpu else "gloo")
    torch.manual_seed(a.seed)
    rows=read_manifest(a.manifest,a.modality)
    class Media(Dataset):
        def __init__(self,s):self.rows=[r for r in rows if r[3]==s]
        def __len__(self):return len(self.rows)
        def __getitem__(self,i):
            p,y,g,s,h=self.rows[i];return torch.from_numpy(tensor_input(p,a.modality).copy()),torch.tensor([y],dtype=torch.float32)
    train=Media("train");sampler=DistributedSampler(train,shuffle=True,seed=a.seed) if world>1 else None
    loader=DataLoader(train,batch_size=a.batch_size,shuffle=sampler is None,sampler=sampler,num_workers=0)
    net=build_model(a.modality).to(device);model=DDP(net,device_ids=[local] if use_gpu else None) if world>1 else net
    opt=torch.optim.AdamW(model.parameters(),lr=a.lr)
    for epoch in range(a.epochs):
        if sampler:sampler.set_epoch(epoch)
        model.train()
        for x,y in loader:
            opt.zero_grad();loss=nn.functional.binary_cross_entropy_with_logits(model(x.to(device)),y.to(device));loss.backward();opt.step()
    if rank==0:
        net.eval()
        def evaluate(s):
            ds=Media(s);ys=[];ps=[]
            with torch.no_grad():
                for x,y in DataLoader(ds,batch_size=a.batch_size):ys.extend(y.numpy().ravel());ps.extend(torch.sigmoid(net(x.to(device))).cpu().numpy().ravel())
            return np.array(ys),np.array(ps),ds.rows
        vy,vp,_=evaluate("validation");threshold=threshold_at_fpr(vy,vp);ty,tp,tr=evaluate("test")
        a.output.mkdir(parents=True,exist_ok=True);weights=a.output/"weights.safetensors";save_file({k:v.detach().cpu().contiguous() for k,v in net.state_dict().items()},str(weights))
        report={"architecture":"tensor_cnn_v1","modality":a.modality,"weights_sha256":hashlib.sha256(weights.read_bytes()).hexdigest(),"manifest_sha256":hashlib.sha256(a.manifest.read_bytes()).hexdigest(),"seed":a.seed,"epochs":a.epochs,"world_size":world,"threshold":threshold,"test":{**metrics(ty,tp,threshold),"eer":eer(ty,tp),"brier":float(brier_score_loss(ty,tp))},"test_predictions":[{"sha256":r[4],"group":r[2],"label":int(y),"score":float(p)} for r,y,p in zip(tr,ty,tp)],"domain":"user-supplied-unverified","warning":"Not independent validation; no fraud probability or identity conclusion."}
        (a.output/"manifest.json").write_text(json.dumps(report,indent=2));print(json.dumps(report["test"],indent=2))
    if world>1:torch.distributed.barrier();torch.distributed.destroy_process_group()
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--manifest",type=Path,required=True);p.add_argument("--modality",choices=["image","video","audio"],required=True);p.add_argument("--output",type=Path,required=True);p.add_argument("--epochs",type=int,default=10);p.add_argument("--batch-size",type=int,default=8);p.add_argument("--lr",type=float,default=.0003);p.add_argument("--seed",type=int,default=42);p.add_argument("--device",choices=["cpu","cuda"],default="cpu");run(p.parse_args())
