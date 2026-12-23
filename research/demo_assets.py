"""Generate non-personal procedural demo files; never real media or impersonation."""
import argparse, wave, subprocess
from pathlib import Path
import numpy as np
from scipy import ndimage
from PIL import Image
def run(out):
    out.mkdir(parents=True,exist_ok=True); rng=np.random.default_rng(2027)
    a=np.clip(ndimage.gaussian_filter(rng.random((96,96,3)),(2,2,0))+rng.normal(0,.025,(96,96,3)),0,1)
    edited=a.copy();edited[:,45:]=np.clip(edited[:,45:]+.15,0,1)
    for name,x in (("base_texture",a),("injected_seam",edited)):
        Image.fromarray(np.uint8(x*255)).save(out/(name+".png"))
    t=np.arange(32000)/16000
    for name,x in (("modulated_harmonic",.2*np.sin(2*np.pi*200*t+4*np.sin(2*np.pi*.6*t))*(1+.4*np.sin(2*np.pi*3*t))+rng.normal(0,.01,len(t))),("steady_tone",.2*np.sin(2*np.pi*200*t))):
        with wave.open(str(out/(name+".wav")),"wb") as w:
            w.setnchannels(1);w.setsampwidth(2);w.setframerate(16000);w.writeframes(np.int16(np.clip(x,-1,1)*32767).astype("<i2").tobytes())
    frames=np.stack([np.roll(a,j,axis=1) for j in range(12)])
    altered=frames.copy();altered[4:9]=altered[3]
    for name,arr in (("moving_texture",frames),("repeated_frames",altered)):
        subprocess.run(["ffmpeg","-nostdin","-hide_banner","-loglevel","error","-y","-f","rawvideo","-pix_fmt","rgb24","-s","96x96","-r","2","-i","pipe:0","-c:v","mpeg4",str(out/(name+".mp4"))],input=np.uint8(arr*255).tobytes(),check=True)
    print("Procedural demonstration files saved in",out)
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--output",type=Path,default=Path("data/demo"));run(p.parse_args().output)
