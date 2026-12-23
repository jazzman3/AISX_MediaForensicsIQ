"""Deploy on private internal network, separate UID/container, no database or vault creds."""
import os,hmac,asyncio
from typing import Literal
from fastapi import FastAPI,Request,Header,HTTPException
from starlette.concurrency import run_in_threadpool
from .worker import local_decode
app=FastAPI(title="Private media decoder",docs_url=None,redoc_url=None,openapi_url=None)
gate=asyncio.Semaphore(1)
@app.get("/health")
def health():return {"status":"ok"}
@app.post("/decode")
async def decode(request:Request,modality:Literal["image","video","audio"],suffix:str,authorization:str|None=Header(default=None)):
    token=os.getenv("MF_DECODER_TOKEN","")
    if len(token)<32 or not authorization or not hmac.compare_digest(authorization,"Bearer "+token):raise HTTPException(401)
    try:await asyncio.wait_for(gate.acquire(),2)
    except TimeoutError:raise HTTPException(503)
    try:
        raw=bytearray()
        async for block in request.stream():
            if len(raw)+len(block)>25*1024*1024:raise HTTPException(413)
            raw.extend(block)
        if not raw:raise HTTPException(422)
        try:return await run_in_threadpool(local_decode,bytes(raw),modality,suffix)
        except Exception:raise HTTPException(422,"Invalid or unsupported media")
    finally:gate.release()
