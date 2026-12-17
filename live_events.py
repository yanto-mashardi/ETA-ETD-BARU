"""Live AIS operational transitions; research Tracker remains unchanged.
A first valid stationary fix at the expected destination publishes operational A.
Research acceptance still requires the original multi-fix confirmation and QC.
"""
from events import TrackerState,PORTS,dt,minutes,features,clean_cycle,cycle_key,evidence,canonical_mmsi
from evaluation import trip_key,row_start

class OperationalTracker(TrackerState):
    def recover(self,p):
        """Recover only the latest interrupted trip with frozen D0 and matching destination."""
        v=self.state["vessels"].get(p["mmsi"])
        if not v or v.get("voyage") or not p["candidate"]:return
        if v.get("last") and dt(p["ts"])<=dt(v["last"]["ts"]):return
        rows=[r for r in self.state.get("trip_monitor",{}).values() if str(r["mmsi"])==p["mmsi"]]
        if not rows:return
        r=max(rows,key=lambda x:dt(row_start(x)))
        if r.get("status")=="INCOMPLETE_MONITORING_PAUSED":return
        if not str(r.get("status","")).startswith("INCOMPLETE_") or not r.get("D0_utc") or r.get("ATA") or r.get("etd_real") or r["destination_port"]!=p["port"] or not 15<=minutes(r["D0_utc"],p["ts"])<=120:return
        v["voyage"]={k:r[k] for k in ("D0_utc","origin_port","destination_port")}
        v["voyage"]["qc_flags"]=["RECOVERED_AFTER_GAP"]
        import json
        try:v["voyage"]["event_evidence"]=json.loads(r.get("event_evidence_json") or "{}")
        except (ValueError,TypeError):v["voyage"]["event_evidence"]={}
        # Retain published values from the journal; do not re-run D0.
        v["predictions"]={}
        v["stop"]=None
    def arrival_only(self,v,p,first,protocol):
        """A observed without D0. Never fabricate sailing duration or a prior ETA."""
        dest=first["port"];origin=next(k for k in PORTS if k!=dest)
        f=dict(first,received=p["received"])
        q=dict(D0_utc=None,A_utc=first["ts"],origin_port=origin,destination_port=dest,
               qc_flags=["MISSING_D0","ORIGIN_ROUTE_ASSUMED"],publication_protocol=protocol,event_evidence={"A":evidence(first),"A_known_at":p["received"]})
        if protocol=="RECOVERED_ARRIVAL":q["qc_flags"].append("HISTORICAL_OBSERVATION_CLOCK")
        v.update(voyage=q,predictions={},status="BERTHED")
        return dict(phase="A",issue_utc=q["A_utc"],published_at=p["received"],features=features(self.history,f,origin,dest))
    def process(self,p):
        self.recover(p)
        v=self.state["vessels"].setdefault(p["mmsi"],{"last":None,"stop":None,"voyage":None,"status":"WAITING_ORIGIN","predictions":{}})
        prev=v.get("last")
        if prev and dt(p["ts"])<=dt(prev["ts"]):return []
        s=v.get("stop");q=v.get("voyage");events=[]
        gap=bool(prev and minutes(prev["ts"],p["ts"])>(12 if prev["candidate"] and p["candidate"] and prev["port"]==p["port"] else 10))
        def flag(reason):
            if q is not None:
                flags=q.setdefault("qc_flags",[])
                if reason not in flags:flags.append(reason)
        if gap:flag("AIS_GAP")
        proxy=p.get("clock_basis")=="PROVIDER_OBSERVATION"
        if proxy:flag("PROVIDER_OBSERVATION_CLOCK")
        def emit(phase,origin,dest):
            events.append(dict(phase=phase,issue_utc=p["ts"],published_at=p["received"],features=features(self.history,p,origin,dest)))
        if p["candidate"]:
            if s and s["port"]!=p["port"]:
                flag("PORT_JUMP");s=None
            if q and (p["port"]!=q["destination_port"] or not q.get("A_utc") and not 0<minutes(q["D0_utc"],p["ts"])<=120):
                v.update(voyage=None,predictions={});q=None
            if not s:
                s=dict(port=p["port"],first=p,last=p,n=0,votes={},bracket=prev["ts"] if prev and not prev["candidate"] and not gap else None,confirmed=False)
                s["arrival_moving_bracket"]=bool(prev and not prev["candidate"] and prev["sog"]>.8 and not gap)
                v["stop"]=s
            s["n"]+=1;s["last"]=p;s["last_inside"]=p
            if proxy:s["proxy_clock"]=True
            if not p["ambiguous"]:s["votes"][p["berth"]]=s["votes"].get(p["berth"],0)+1
            if not s["confirmed"] and s["n"]>=3 and minutes(s["first"]["ts"],p["ts"])>=4 and (not s["bracket"] or minutes(s["bracket"],s["first"]["ts"])<=10):
                s["confirmed"]=True
            if not q and s.get("arrival_moving_bracket") and s.get("bracket") and 0<minutes(s["bracket"],s["first"]["ts"])<=10:
                events.append(self.arrival_only(v,p,s["first"],"ARRIVAL_ONLY"))
                q=v["voyage"]
            # Operational A uses first observed stationary destination fix, not the confirmation time.
            if q and not q.get("A_utc"):
                q["A_utc"]=p["ts"]
                q["A_confirmed_at"]=None
                q.setdefault("event_evidence",{})["A"]=evidence(p)
                q["event_evidence"]["A_bracket"]=evidence(prev)
                q["publication_protocol"]="FIRST_STATIONARY_FIX"
                if not s["bracket"]:flag("ARRIVAL_BRACKET_MISSING")
                if minutes(q["D0_utc"],p["ts"])<15:flag("SAILING_DURATION_QC")
                emit("A",q["origin_port"],q["destination_port"])
            if q and s["confirmed"] and not q.get("A_confirmed_at"):
                q["A_confirmed_at"]=p["received"]
            v["status"]="BERTHED" if q and q.get("A_utc") or s["confirmed"] else "ARRIVAL_CANDIDATE"
        elif s and p["port"]==s["port"] and p["distance"]<=.15:
            # A moving fix inside the same existing berth area is a manoeuvre,
            # not D0/D1. Keep the original A, trip and frozen forecasts.
            s["last_inside"]=p
            if proxy:s["proxy_clock"]=True
            v["status"]="BERTH_MANEUVER"
        elif p["sog"]>.8 and s:
            origin=s["port"];dest=next(k for k in PORTS if k!=origin)
            bracket=s.get("last_inside") or s["last"]
            # A distant fix after missing AIS cannot establish a departure timestamp.
            if minutes(bracket["ts"],p["ts"])>10 and (p["port"]!=origin or p["distance"]>.15):
                v.update(stop=None,voyage=None,status="AIS_GAP",predictions={})
            else:
                origin_flags=[]
                if proxy or s.get("proxy_clock"):origin_flags.append("PROVIDER_OBSERVATION_CLOCK")
                if not s["confirmed"]:origin_flags.append("ORIGIN_STOP_UNCONFIRMED")
                if not s["bracket"]:origin_flags.append("ORIGIN_BRACKET_MISSING")
                if minutes(bracket["ts"],p["ts"])>10:origin_flags.append("DEPARTURE_BRACKET_GAP")
                if q and q.get("A_utc") and q["destination_port"]==origin:
                    if not s["confirmed"]:flag("ARRIVAL_STOP_UNCONFIRMED")
                    if s.get("proxy_clock"):flag("PROVIDER_OBSERVATION_CLOCK")
                    if minutes(bracket["ts"],p["ts"])>10:flag("DEPARTURE_BRACKET_GAP")
                    q.setdefault("event_evidence",{}).update(D1=evidence(p),D1_bracket=evidence(bracket))
                    v["operational_exit"]={"trip_id":trip_key(p["mmsi"],q),"D1_utc":p["ts"],"qc_flags":list(q.get("qc_flags",[])),"event_evidence":q["event_evidence"]}
                    try:
                        if not q.get("D0_utc"):raise ValueError("Arrival-only record")
                        cycle=clean_cycle(dict(q,mmsi=p["mmsi"],D1_utc=p["ts"],known_at=p["received"]))
                        if not q.get("qc_flags") and s["confirmed"] and q.get("A_confirmed_at"):
                            if cycle_key(cycle) not in {cycle_key(x) for x in self.history}:
                                self.history.append(cycle);self.state["cycles"].append(cycle)
                        else: v["operational_exit"]["qc_flags"].append("RESEARCH_QC_NOT_PASSED")
                    except ValueError:v["operational_exit"]["qc_flags"].append("DURATION_QC")
                v.update(stop=None,voyage=dict(origin_port=origin,destination_port=dest,D0_utc=p["ts"],qc_flags=origin_flags,publication_protocol="FIRST_STATIONARY_FIX",event_evidence={"D0":evidence(p),"D0_bracket":evidence(bracket)}),status="SAILING",predictions={})
                emit("D0",origin,dest)
        elif s:
            # Zero SOG outside a berth never creates D0; retain the last known berth until movement.
            v["status"]="DEPARTURE_PENDING"
        elif q:
            if q.get("A_utc") or minutes(q["D0_utc"],p["ts"])>120:
                v.update(voyage=None,status="AIS_GAP",predictions={})
            else:v["status"]="SAILING"
        else:v["status"]="WAITING_ORIGIN"
        v["last"]=p
        return events

import json
from datetime import timedelta
from trajectories import messages,normalize,WIB
MAX_BYTES=4*1024*1024
MAX_LOOKBACK_MIN=180

def find_arrival(ais,p,not_before=None):
    now=dt(p["ts"]);m=p["mmsi"];port=p["port"]
    points={};conflicts=set()
    for day in {now.date(),(now-timedelta(minutes=MAX_LOOKBACK_MIN)).date()}:
        path=ais.parent/"raw"/("ais_api_raw_"+day.strftime("%Y%m%d")+".jsonl")
        try:
            with path.open("rb") as f:
                size=f.seek(0,2);start=max(0,size-MAX_BYTES);f.seek(start)
                if start:f.readline()
                for line in f:
                    try:
                        e=json.loads(line)
                        if not isinstance(e,dict):continue
                        rx=e.get("received_at")
                        for r in messages(e.get("payload")):
                            if not isinstance(r,dict) or canonical_mmsi(r.get("mmsi",r.get("immsi","")))!=m:continue
                            stamp=dt(r["timestamp"])
                            if not 0<=minutes(stamp,now)<=MAX_LOOKBACK_MIN or (not_before and stamp<dt(not_before)):continue
                            x=normalize(r,rx,stamp.astimezone(WIB).date())
                            if not x:continue
                            try:cog=float(r.get("course",r.get("cog")))
                            except (ValueError,TypeError):cog=None
                            x["cog"]=cog if cog is not None and 0<=cog<360 else None
                            key=x["ts"];old=points.get(key)
                            if old and any(old[k]!=x[k] for k in ("lat","lon","sog")):conflicts.add(key)
                            else:points[key]=x
                    except (ValueError,TypeError,KeyError,OverflowError):continue
        except OSError:continue
    ordered=sorted((x for k,x in points.items() if k not in conflicts),key=lambda x:dt(x["ts"]))
    return first_stationary(ordered,p)

def first_stationary(ordered,p):
    # The latest observed berth run must connect to the live berth fix.
    last=p;first=None
    for x in reversed(ordered):
        gap=minutes(x["ts"],last["ts"])
        if gap<0:continue
        if x["candidate"] and x["port"]==p["port"]:
            if gap>12:return None
            first=x;last=x;continue
        # Require a preceding nonstationary observation, not another berth.
        if first and not x["candidate"] and x["sog"]>.8 and 0<gap<=10:
            return first
        return None
    return None
