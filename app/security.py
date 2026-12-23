"""Tenant-scoped bearer authentication. JWT mode accepts access tokens from a pinned issuer/JWKS."""
import os, json, hmac, re, time, base64, hashlib
from dataclasses import dataclass
from pathlib import Path
import jwt
from fastapi import HTTPException, Header
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
ID=re.compile(r"^[A-Za-z0-9_.:@-]{1,128}$")
@dataclass(frozen=True)
class Principal:
    tenant:str
    subject:str
    role:str
def mode(): return os.getenv("MF_MODE","demo")
def settings():
    if mode() not in {"demo","production"}: raise RuntimeError("Invalid MF_MODE")
    if mode()=="demo":
        a=os.getenv("MF_ANALYST_TOKEN","");r=os.getenv("MF_REVIEWER_TOKEN","")
        if min(len(a),len(r))<24 or a==r: raise RuntimeError("Distinct demo tokens of 24+ chars required")
    else:
        for name in ["MF_JWT_ISSUER","MF_JWT_AUDIENCE","MF_JWKS_FILE","MF_VAULT_KEY","MF_AUDIT_KEY"]:
            if not os.getenv(name): raise RuntimeError(f"{name} required in production")
        if not os.environ["MF_JWT_ISSUER"].startswith("https://"): raise RuntimeError("HTTPS issuer required")
        jwks()
        vault_key(); audit_key()
        if hmac.compare_digest(vault_key(),audit_key()): raise RuntimeError("Use distinct vault and audit keys")
def jwks():
    p=Path(os.environ["MF_JWKS_FILE"])
    if p.stat().st_size>256_000: raise RuntimeError("JWKS too large")
    data=json.loads(p.read_text())
    keys=data["keys"]
    if not isinstance(keys,list) or not keys or len(keys)>50: raise RuntimeError("Invalid JWKS")
    ids=[k.get("kid") for k in keys]
    if any(not isinstance(k,str) or not k for k in ids) or len(set(ids))!=len(ids): raise RuntimeError("Unique JWKS kid required")
    return keys
def authenticate(authorization:str|None=Header(default=None)):
    if not authorization or not authorization.startswith("Bearer ") or len(authorization)>16384: raise HTTPException(401,"Invalid bearer credentials")
    token=authorization[7:]
    if mode()=="demo":
        for role in ("reviewer","analyst"):
            expected=os.getenv(f"MF_{role.upper()}_TOKEN","")
            if expected and hmac.compare_digest(token,expected): return Principal("demo",f"demo-{role}",role)
        raise HTTPException(401,"Invalid bearer credentials")
    try:
        header=jwt.get_unverified_header(token)
        if header.get("alg")!="RS256" or header.get("typ") not in ("at+jwt","application/at+jwt"): raise ValueError("Expected RS256 access token")
        if header.get("crit") or "jku" in header or "x5u" in header: raise ValueError("Unsupported header")
        keys=[k for k in jwks() if k["kid"]==header.get("kid") and k.get("kty")=="RSA" and k.get("use","sig")=="sig" and k.get("alg","RS256")=="RS256"]
        if len(keys)!=1: raise ValueError("Unknown key")
        key=jwt.PyJWK.from_dict(keys[0],algorithm="RS256").key
        if key.key_size<2048: raise ValueError("RSA key too small")
        c=jwt.decode(token,key,algorithms=["RS256"],issuer=os.environ["MF_JWT_ISSUER"],audience=os.environ["MF_JWT_AUDIENCE"],options={"require":["iss","aud","exp","iat","sub","tenant_id","role"]},leeway=5)
        if c["exp"]-c["iat"]>3600 or c["role"] not in ("analyst","reviewer") or not all(isinstance(c[k],str) and ID.fullmatch(c[k]) for k in ("sub","tenant_id")): raise ValueError("Invalid scope")
        return Principal(c["tenant_id"],c["sub"],c["role"])
    except (jwt.PyJWTError,ValueError,KeyError,TypeError,OSError,RuntimeError):
        raise HTTPException(401,"Invalid bearer credentials")
def _key(name,domain):
    value=os.getenv(name)
    if value:
        try: k=base64.b64decode(value,validate=True)
        except Exception as e: raise RuntimeError(f"{name} must be base64") from e
        if len(k)!=32: raise RuntimeError(f"{name} must decode to 32 bytes")
        return k
    if mode()=="demo":
        # Stable per demo tokens, not for production. Rotation would make old records unrecoverable.
        t=os.getenv("MF_ANALYST_TOKEN","")+"|"+os.getenv("MF_REVIEWER_TOKEN","")
        return hashlib.sha256((domain+"|"+t).encode()).digest()
    raise RuntimeError(f"{name} required")
def vault_key(): return _key("MF_VAULT_KEY","vault")
def audit_key(): return _key("MF_AUDIT_KEY","audit")
def seal(raw,aad):
    nonce=os.urandom(12); return nonce+AESGCM(vault_key()).encrypt(nonce,raw,aad.encode())
def unseal(blob,aad):
    return AESGCM(vault_key()).decrypt(blob[:12],blob[12:],aad.encode())
def sign(data): return hmac.new(audit_key(),data.encode(),hashlib.sha256).hexdigest()
