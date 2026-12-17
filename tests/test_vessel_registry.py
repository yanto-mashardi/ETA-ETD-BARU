import csv
import importlib.util
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import parse_qs,urlsplit
from unittest.mock import patch, Mock

import vessel_registry as vr
from fastapi import FastAPI
from fastapi.testclient import TestClient
from vessel_manager import router
import manager_auth as ma
from events import classify
from trajectories import normalize
from live import Live
from test_same_day_ais import fixture, raw, TODAY, NOW, MMSI

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("legacy_poller",ROOT/"legacy/ais/poll_ais_api_realtime.py")
poller=importlib.util.module_from_spec(spec)
spec.loader.exec_module(poller)
NEW="525999999"

class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/"vessels.json"
        vr.atomic_write(self.path,vr.initial())
        self.env=patch.dict(os.environ,{"BIMA2_VESSEL_REGISTRY":str(self.path),"BIMA2_MANAGER_AUTH_DB":str(self.path.parent/"auth.sqlite")},clear=False)
        self.env.start();self.addCleanup(self.env.stop)
    def change(self,selected,add=()):
        old=vr.read_registry()
        rows=[{"mmsi":r["mmsi"],"active":r["mmsi"] in selected} for r in old["vessels"]]
        rows += [{"mmsi":m,"active":m in selected} for m in add]
        return vr.update_registry(old["revision"],rows)
    def test_add_toggle_persist_and_revision(self):
        result=self.change({NEW},[NEW])
        self.assertEqual(set(vr.active_rows()),{NEW})
        self.assertEqual(len(vr.all_mmsi()),6)
        self.assertTrue(vr.read_registry()["vessels"][-1]["enabled_since"])
        with self.assertRaises(RuntimeError):vr.update_registry(0,result["vessels"])
        self.change(set());self.assertEqual(vr.active_rows(),{})
        self.change({NEW})
        self.assertEqual(set(vr.active_rows()),{NEW})
    def test_invalid_duplicate_and_removal(self):
        d=vr.read_registry()
        for rows in (d["vessels"]+[d["vessels"][0]],d["vessels"][:-1],d["vessels"]+[{"mmsi":"1234","active":True}]):
            with self.assertRaises(ValueError):vr.update_registry(0,rows)
        self.assertEqual(vr.read_registry()["revision"],0)
    def test_no_silent_reset(self):
        self.path.unlink()
        with self.assertRaises(FileNotFoundError):vr.read_registry()
    def test_query_replace_and_alias_opt_in(self):
        url="https://example.org/data-ais?x=1&vesselList%5B%5D=111111111"
        result=parse_qs(urlsplit(vr.query_url(url,[MMSI,NEW])).query)
        self.assertEqual(result,{"x":["1"],"vesselList[]":[MMSI,NEW]})
        result=parse_qs(urlsplit(vr.query_url(url,[MMSI],True)).query)
        self.assertEqual(set(result["vesselList[]"]),{MMSI,"50862783"})
    def test_admin_and_revision(self):
        ma.initialize("test-password-123")
        app=FastAPI();app.include_router(router);app.include_router(ma.router)
        client=TestClient(app,base_url="https://testserver")
        url="/api/inspection/vessels"
        self.assertEqual(client.get(url).status_code,401)
        self.assertEqual(client.put(url,json={"revision":0,"vessels":[]},headers={"X-BIMA2-Manager":"1"}).status_code,401)
        h={"X-BIMA2-Manager":"1"}
        self.assertEqual(client.post("/api/inspection/auth/login",json={"password":"test-password-123"},headers=h).status_code,200)
        data=client.get(url,headers=h).json()
        self.assertEqual(len(data["vessels"]),5)
        rows=[{"mmsi":v["mmsi"],"active":False} for v in data["vessels"]]
        result=client.put(url,headers=h,json={"revision":0,"vessels":rows})
        self.assertEqual(result.status_code,200)
        self.assertEqual(vr.active_rows(),{})
        self.assertEqual(client.put(url,headers=h,json={"revision":0,"vessels":rows}).status_code,409)
        self.assertNotIn("vesselList",result.text)
    def config(self):
        return {"ais":{"api":{"endpoint":"https://example.org/data-ais?vesselList%5B%5D=111111111","output_file":"ais.csv","history_file":"history.csv","raw_dir":"raw","store_raw_payload":True,"append_history":True},"vessel_filter":{"mmsi_whitelist":[int(m) for m in vr.INITIAL]},"field_map":{"timestamp":"timestamp","mmsi":"mmsi","latitude":"lat","longitude":"lon","sog":"speed","cog":"course"},"corridor_filter":{"buffer_nm":2}},"ports":{"BENGKALIS":{"berths":[{"lat":1.45,"lon":102.137}]},"PAKNING":{"berths":[{"lat":1.38,"lon":102.15}]}}}
    def test_poller_query_and_pause(self):
        root=self.path.parent
        row={"mmsi":int(MMSI),"timestamp":vr.utcnow(),"update_at":vr.utcnow(),"lat":1.43,"lon":102.14,"speed":4,"course":180}
        response=Mock();response.json.return_value=[row]
        with patch.object(poller.requests,"get",return_value=response) as get:
            self.assertEqual(poller.poll_once(root,self.config()),(1,1))
            self.assertEqual(set(parse_qs(urlsplit(get.call_args.args[0]).query)["vesselList[]"]),set(vr.INITIAL))
            before=(root/"history.csv").read_bytes()
            self.change(set())
            self.assertEqual(poller.poll_once(root,self.config()),(0,0))
            self.assertEqual(get.call_count,1)
            self.assertEqual((root/"history.csv").read_bytes(),before)
            self.assertEqual(vr.read_poll_status()["status"],"PAUSED")
    def test_empty_and_error_preserve_history(self):
        root=self.path.parent
        (root/"history.csv").write_text("original history")
        response=Mock();response.json.return_value=[]
        with patch.object(poller.requests,"get",return_value=response):
            self.assertEqual(poller.poll_once(root,self.config()),(0,0))
        with patch.object(poller.requests,"get",side_effect=TimeoutError("fixture")):
            with self.assertRaises(TimeoutError):poller.poll_once(root,self.config())
        self.assertEqual((root/"history.csv").read_text(),"original history")
        self.assertEqual(vr.read_poll_status()["status"],"ERROR")
    def test_inactive_cached_vessel_hidden_and_history_preserved(self):
        worker,p=fixture(TODAY)
        worker.raw_rows=[raw(TODAY,p)]
        self.change(set())
        rows,_,_,snap=worker.status_snapshot(NOW)
        self.assertEqual(rows,[])
        self.assertEqual(snap["operational_vessels"],{})
        self.assertEqual(snap["arrival_board"],[])
        self.assertEqual(len(worker.monitoring(NOW.astimezone(__import__("evaluation").WIB).date())),1)
    def test_new_mmsi_classify_and_historical_scope(self):
        self.change({NEW},[NEW])
        now=datetime.now(timezone.utc)
        row={"mmsi":NEW,"latitude":1.43,"longitude":102.14,"sog":4,"ais_update_at":now.isoformat(),"inference_allowed":True}
        self.assertEqual(classify(row,now,allowed=vr.active_rows())["mmsi"],NEW)
        self.change(set())
        rawrow={"mmsi":NEW,"lat":1.43,"lon":102.14,"speed":4,"timestamp":now.isoformat()}
        day=now.astimezone(__import__("trajectories").WIB).date()
        self.assertEqual(normalize(rawrow,now.isoformat(),day)["mmsi"],NEW)

if __name__=="__main__":unittest.main()
