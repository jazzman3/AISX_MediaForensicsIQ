"""Bounded local signal extraction. No network access or identity recognition."""
import os, subprocess, wave, io, math
from pathlib import Path
import numpy as np
from PIL import Image
from scipy import ndimage, signal
Image.MAX_IMAGE_PIXELS = 16_000_000
MAX_SECONDS = 15
VIDEO_FRAMES = 24
EXTENSIONS = {"image": {".png",".jpg",".jpeg",".webp"}, "video": {".mp4",".mov",".webm",".mkv"}, "audio": {".wav",".flac",".mp3",".m4a",".ogg"}}
FEATURES = {
"image": ["edge_mean","edge_std","residual_std","horizontal_seam","vertical_seam","block_ratio","high_freq","entropy","color_spread"],
"video": ["mean_edge","mean_residual","mean_block","mean_high_freq","motion_mean","motion_std","motion_peak","duplicate_fraction","frame_count"],
"audio": ["rms","zcr","spectral_flatness","spectral_centroid","spectral_bandwidth","spectral_flux","envelope_cv","harmonic_peak","silence_fraction"],
"behavior": ["attempts","device_changes","failed_challenges","session_seconds","event_gap_cv","velocity"],
}
def _image_array(img):
    img.thumbnail((256,256))
    return np.asarray(img.convert("RGB"), dtype=np.float64)/255

def image_features(a):
    if min(a.shape[:2]) < 16: raise ValueError("Image too small")
    g=a.mean(axis=2); dx=np.abs(np.diff(g,axis=1)); dy=np.abs(np.diff(g,axis=0))
    edge=np.concatenate([dx.ravel(),dy.ravel()])
    residual=g-ndimage.gaussian_filter(g,1)
    block=float((dx[:,7::8].mean()+dy[7::8,:].mean())/2/(edge.mean()+1e-8))
    spec=np.abs(np.fft.rfft2(g-g.mean()))**2
    hi=spec[spec.shape[0]//4:3*spec.shape[0]//4,spec.shape[1]//2:].sum()/(spec.sum()+1e-10)
    hist=np.histogram(g, bins=32, range=(0,1))[0]; p=hist[hist>0]/hist.sum()
    return np.array([edge.mean(),edge.std(),residual.std(),dx.mean(axis=0).max(),dy.mean(axis=1).max(),block,hi,-np.sum(p*np.log2(p)),a.std(axis=(0,1)).mean()])

def ffmpeg(path, args, max_output):
    # Only a local file, no HTTP or other network protocol in demuxer. Timeout + fixed decoded limits.
    cmd=["ffmpeg","-nostdin","-hide_banner","-loglevel","error","-threads","1","-protocol_whitelist","file,pipe","-format_whitelist","mov,matroska,webm,wav,flac,mp3,ogg","-i",str(path),"-t",str(MAX_SECONDS),*args,"pipe:1"]
    try: r=subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=25, check=True)
    except (subprocess.CalledProcessError,subprocess.TimeoutExpired,FileNotFoundError) as e: raise ValueError("Unsupported media, decode timeout or FFmpeg unavailable") from e
    if not r.stdout or len(r.stdout)>max_output: raise ValueError("Empty or excessive decoded media")
    return r.stdout

def video_features(frames):
    if len(frames)<3: raise ValueError("Need at least three sampled frames")
    f=np.stack([image_features(a) for a in frames])
    motion=np.mean(np.abs(np.diff(frames,axis=0)),axis=(1,2,3))
    return np.array([f[:,0].mean(),f[:,2].mean(),f[:,5].mean(),f[:,6].mean(),motion.mean(),motion.std(),motion.max(),(motion<.002).mean(),len(frames)])

def audio_features(x,sr=16000):
    if len(x)<sr//2: raise ValueError("Need at least 0.5 seconds audio")
    n=512; _,_,s=signal.stft(x,fs=sr,nperseg=n,noverlap=256)
    mag=np.abs(s)+1e-10; freq=np.linspace(0,1,mag.shape[0])[:,None]
    p=mag/mag.sum(axis=0); cen=(p*freq).sum(axis=0)
    flat=np.exp(np.log(mag).mean(axis=0))/mag.mean(axis=0)
    env=np.sqrt(np.mean(np.lib.stride_tricks.sliding_window_view(x,320)[::320]**2,axis=1))
    return np.array([np.sqrt(np.mean(x*x)),np.mean(np.signbit(x[1:])!=np.signbit(x[:-1])),flat.mean(),cen.mean(),np.sqrt((p*(freq-cen)**2).sum(axis=0)).mean(),np.abs(np.diff(p,axis=1)).mean(),env.std()/(env.mean()+1e-9),p.max(axis=0).mean(),(env<.005).mean()])

def extract(path: Path, modality: str):
    if modality=="image":
        with Image.open(path) as img:
            if img.format not in {"PNG","JPEG","WEBP"} or img.width*img.height>16_000_000: raise ValueError("Unsupported image format or dimensions")
            a=_image_array(img)
        return image_features(a), {"width_sampled":a.shape[1],"height_sampled":a.shape[0]}
    if modality=="video":
        raw=ffmpeg(path,["-map","0:v:0","-an","-vf","fps=2,scale=96:96","-frames:v",str(VIDEO_FRAMES),"-pix_fmt","rgb24","-f","rawvideo"],VIDEO_FRAMES*96*96*3)
        frames=np.frombuffer(raw,np.uint8).reshape(-1,96,96,3)/255
        return video_features(frames),{"frames_sampled":len(frames),"fps_sampled":2,"max_seconds":MAX_SECONDS}
    if modality=="audio":
        raw=ffmpeg(path,["-map","0:a:0","-vn","-ac","1","-ar","16000","-f","f32le"],MAX_SECONDS*16000*4)
        x=np.frombuffer(raw,np.float32).astype(float)
        return audio_features(x),{"seconds_sampled":len(x)/16000,"sample_rate":16000}
    raise ValueError("Unsupported modality")
