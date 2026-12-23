"""Requires disposable PostgreSQL ONLY; test uses unique tenant and creates schema."""
import os,unittest,uuid,base64
from unittest.mock import patch
from app import store
from app.security import Principal
@unittest.skipUnless(os.getenv("MF_TEST_POSTGRES_URL"),"Disposable PostgreSQL not configured")
class Postgres(unittest.TestCase):
    def test_case_queue_and_audit(self):
        tenant="pg-"+uuid.uuid4().hex
        with patch.dict(os.environ,{"MF_DATABASE_URL":os.environ["MF_TEST_POSTGRES_URL"],"MF_MODE":"demo","MF_VAULT_KEY":base64.b64encode(b"v"*32).decode(),"MF_AUDIT_KEY":base64.b64encode(b"a"*32).decode()}):
            store.init();a=Principal(tenant,"analyst","analyst");r=Principal(tenant,"reviewer","reviewer")
            c=store.create("Postgres integration",a);store.record(c["id"],"behavior","0"*64,{"score":.2},a);self.assertTrue(store.verify(r)["valid"]);store.review(c["id"],"inconclusive","Independent evidence required",r);self.assertTrue(store.verify(r)["valid"])
