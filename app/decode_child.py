"""Decoder subprocess entrypoint: bounded resources where supported, stripped environment."""
import sys,json,os
try:
    import resource
    resource.setrlimit(resource.RLIMIT_CPU,(35,40))
    resource.setrlimit(resource.RLIMIT_FSIZE,(32*1024*1024,32*1024*1024))
    resource.setrlimit(resource.RLIMIT_NOFILE,(64,64))
except (ImportError,ValueError,OSError):pass
from pathlib import Path
from app.features import extract
from app import provenance, deep
def main():
    x,metadata=extract(Path(sys.argv[1]),sys.argv[2])
    result={"vector":x.tolist(),"metadata":metadata,"provenance":provenance.inspect(Path(sys.argv[1])),"deep":deep.score(Path(sys.argv[1]),sys.argv[2])}
    print(json.dumps(result,allow_nan=False))
if __name__=="__main__":main()
