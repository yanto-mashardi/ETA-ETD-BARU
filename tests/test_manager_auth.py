import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
import manager_auth as ma
from cctv_manager import router as cctv_router
from vessel_manager import router as vessel_router

PW="manager-test-password-123"
NEW="manager-replacement-123"
H={"X-BIMA2-Manager":"1","Origin":"https://testserver"}
AUTH="/api/inspection/auth/"

class ManagerAuthTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.db=Path(temp.name)/"auth.sqlite"
        env=patch.dict(os.environ,{"BIMA2_MANAGER_AUTH_DB":str(self.db),"BIMA2_CCTV_ADMIN_TOKEN":"old-admin-token"})
        env.start();self.addCleanup(env.stop)
        ma.initialize(PW)
        app=FastAPI();app.include_router(ma.router);app.include_router(cctv_router);app.include_router(vessel_router)
        self.client=TestClient(app,base_url="https://testserver")
        self.app=app
    def login(self,client=None,password=PW,remember=True):
        return (client or self.client).post(AUTH+"login",headers=H,json={"password":password,"remember":remember})
    def test_cookie_and_session_refresh(self):
        self.assertEqual(self.client.get(AUTH+"session").status_code,401)
        r=self.login();self.assertEqual(r.status_code,200)
        cookie=r.headers["set-cookie"].lower()
        for x in ("httponly","secure","samesite=strict","max-age=604800"):
            self.assertIn(x,cookie)
        self.assertNotIn("token",r.json())
        self.assertEqual(self.client.get(AUTH+"session").status_code,200)
        with ma.database() as db:
            stored=db.execute("SELECT password_hash FROM credential").fetchone()[0]
            dig=db.execute("SELECT digest FROM sessions").fetchone()[0]
        self.assertNotIn(PW,stored)
        self.assertEqual(len(dig),64)
        self.assertNotEqual(dig,self.client.cookies.get(ma.COOKIE))
    def test_logout_revokes_cookie(self):
        self.login()
        raw=self.client.cookies.get(ma.COOKIE)
        self.assertEqual(self.client.post(AUTH+"logout",headers=H,json={}).status_code,200)
        self.assertEqual(self.client.get(AUTH+"session").status_code,401)
        other=TestClient(self.app,base_url="https://testserver")
        other.cookies.set(ma.COOKIE,raw,path=ma.COOKIE_PATH)
        self.assertEqual(other.get(AUTH+"session").status_code,401)
    def test_password_change_revokes_every_session(self):
        self.login()
        other=TestClient(self.app,base_url="https://testserver")
        self.assertEqual(self.login(other).status_code,200)
        r=self.client.post(AUTH+"password",headers=H,json={"current_password":PW,"new_password":NEW})
        self.assertEqual(r.status_code,200)
        self.assertEqual(other.get(AUTH+"session").status_code,401)
        self.assertEqual(self.login(password=PW).status_code,401)
        self.assertEqual(self.login(password=NEW).status_code,200)
    def test_rate_limit(self):
        for _ in range(ma.LIMIT):
            self.assertEqual(self.login(password="wrong").status_code,401)
        self.assertEqual(self.login().status_code,429)
    def test_csrf_and_https(self):
        self.assertEqual(self.client.post(AUTH+"login",json={"password":PW}).status_code,403)
        self.assertEqual(self.client.post(AUTH+"login",headers={**H,"Origin":"https://evil.example"},json={"password":PW}).status_code,403)
        http=TestClient(self.app,base_url="http://testserver")
        self.assertEqual(http.post(AUTH+"login",headers={"X-BIMA2-Manager":"1"},json={"password":PW}).status_code,403)
        self.login()
        self.assertEqual(self.client.post(AUTH+"logout",json={}).status_code,403)
        self.assertEqual(self.client.get(AUTH+"session").status_code,200)
    def test_legacy_token_no_longer_admin(self):
        h={"Authorization":"Bearer old-admin-token"}
        self.assertEqual(self.client.get("/api/inspection/vessels",headers=h).status_code,401)
        self.assertEqual(self.client.get("/api/inspection/cctv",headers=h).status_code,401)
    def test_expired_session_and_nonremember(self):
        r=self.login(remember=False)
        self.assertEqual(r.status_code,200)
        self.assertNotIn("max-age",r.headers["set-cookie"].lower())
        with ma.database() as db:db.execute("UPDATE sessions SET expires=0")
        self.assertEqual(self.client.get(AUTH+"session").status_code,401)
    def test_root_reset_revokes_session(self):
        self.login()
        ma.initialize(NEW,reset=True)
        self.assertEqual(self.client.get(AUTH+"session").status_code,401)
        self.assertEqual(self.login(password=NEW).status_code,200)
    def test_yolo_publisher_routes_unchanged(self):
        import app as appmod
        from unittest.mock import Mock
        client=TestClient(appmod.app,base_url="https://testserver")
        with patch.object(appmod,"live",Mock()),patch.object(appmod.yp,"ingest",return_value={"ok":True}) as ingest:
            r=client.post("/api/vehicles/bengkalis",headers={"Authorization":"Bearer publisher-token"},json={"sample":1})
            self.assertEqual(r.status_code,200)
            self.assertEqual(ingest.call_args.args[-1],"Bearer publisher-token")
        self.assertEqual(client.get("/api/inspection/yolo",headers={"Authorization":"Bearer publisher-token"}).status_code,401)

if __name__=="__main__":unittest.main()
