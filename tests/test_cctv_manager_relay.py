"""Regression: authenticated CCTV calls must use urllib Request, not ASGI Request."""
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request as HTTPRequest
from urllib.error import HTTPError
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import cctv_manager as cm
import manager_auth as ma

H={"X-BIMA2-Manager":"1","Origin":"https://testserver"}
PASSWORD="fixture-manager-password-123"

class CCTVRelayTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        env=patch.dict(os.environ,{"BIMA2_MANAGER_AUTH_DB":str(root/"auth.sqlite")})
        env.start();self.addCleanup(env.stop)
        ma.initialize(PASSWORD)
        cfg=root/"mediamtx.yml";meta=root/"devices.json"
        cfg.write_text(json.dumps({"authInternalUsers":[{"user":"fixture","pass":"test-device-secret","permissions":[{"action":"publish","path":"live/bengkalis"}]}]}))
        meta.write_text("{}")
        for name,value in (("CONFIG",cfg),("META",meta)):
            ctx=patch.object(cm,name,value);ctx.start();self.addCleanup(ctx.stop)
        app=FastAPI();app.include_router(ma.router);app.include_router(cm.router)
        self.client=TestClient(app,base_url="https://testserver")
        self.assertEqual(self.client.post("/api/inspection/auth/login",headers=H,json={"password":PASSWORD}).status_code,200)

    def test_authenticated_status_executes_real_relay_wrapper(self):
        def fake_open(req,timeout):
            self.assertIsInstance(req,HTTPRequest)
            self.assertEqual(req.get_method(),"GET")
            self.assertEqual(timeout,3)
            self.assertIn(req.full_url,["http://127.0.0.1:9997/v3/paths/get/live/bengkalis","http://127.0.0.1:9997/v3/paths/get/live/pakning"])
            return io.BytesIO(b'{"ready":true,"tracks":["H264"],"readers":[]}')
        with patch.object(cm,"urlopen",side_effect=fake_open) as opened:
            r=self.client.get("/api/inspection/cctv")
        self.assertEqual(r.status_code,200)
        self.assertEqual(opened.call_count,2)
        self.assertTrue(r.json()["cameras"][0]["ready"])
        self.assertNotIn("test-device-secret",r.text)
        self.assertEqual(len(r.json()["cameras"]),2)

    def test_post_relay_wrapper(self):
        def fake_open(req,timeout):
            self.assertIsInstance(req,HTTPRequest)
            self.assertEqual(req.get_method(),"POST")
            return io.BytesIO(b'{}')
        with patch.object(cm,"urlopen",side_effect=fake_open):
            self.assertEqual(cm.relay("/v3/rtspsessions/kick/fixture","POST"),{})

    def test_offline_and_unavailable_relay(self):
        with patch.object(cm,"urlopen",side_effect=HTTPError("http://localhost",404,"missing",None,None)):
            r=self.client.get("/api/inspection/cctv")
        self.assertEqual(r.status_code,200)
        self.assertFalse(r.json()["cameras"][0]["ready"])
        with patch.object(cm,"urlopen",side_effect=OSError("fixture timeout")):
            r=self.client.get("/api/inspection/cctv")
        self.assertEqual(r.status_code,503)
        self.assertEqual(r.json()["detail"],"MediaMTX API unavailable")
