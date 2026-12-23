"""Optional local C2PA verification. Missing credentials are not evidence of forgery."""
import shutil, subprocess, json, os
def inspect(path):
    if os.getenv("MF_ENABLE_C2PA","0")!="1" or not shutil.which("c2patool"):
        return {"status":"unavailable","detail":"C2PA verifier not enabled or installed"}
    try:
        # Run local CLI with network blocked at infrastructure layer; no claim of signer trust.
        p=subprocess.run(["c2patool",str(path)],capture_output=True,timeout=15)
        if p.returncode != 0 or len(p.stdout)>1_000_000:
            return {"status":"not_verified","detail":"Verifier did not produce a valid bounded report"}
        doc=json.loads(p.stdout)
        if not isinstance(doc,dict): raise ValueError()
        active=doc.get("active_manifest")
        statuses=doc.get("validation_status",[])
        return {"status":"manifest_reported" if active else "not_verified","active_manifest":str(active)[:300] if active else None,"validation_status":statuses,"detail":"Analyst must independently inspect signature, trust chain and assertion semantics; absence is inconclusive"}
    except (ValueError,OSError,subprocess.TimeoutExpired):
        return {"status":"not_verified","detail":"Verifier failed or timed out"}
