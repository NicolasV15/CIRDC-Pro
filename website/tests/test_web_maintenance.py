import pytest
from starlette.testclient import TestClient
from siftra.web import maintenance
from siftra.web.app import create_app
from test_web import website

def test_single_paper_get_is_read_only_and_post_requires_same_origin(website,monkeypatch):
    website.web["maintenance"]={"enabled":True}
    calls=[]
    def call(config,operation,number=None):
        calls.append(operation)
        return {"number":number,"abstract_state":"pending","keywords_state":"complete","job":{"status":"pending"}}
    monkeypatch.setattr(maintenance,"call",call)
    with TestClient(create_app(website,reader_auth="public")) as client:
        assert client.get("/api/papers/100/metadata/status").status_code==200
        assert calls==["metadata_read"]
        assert client.post("/api/papers/100/metadata/ensure",json={}).status_code==403
        assert client.post("/api/papers/100/metadata/ensure",json={},headers={"Origin":"http://testserver"}).status_code==200
        assert calls==["metadata_read","metadata_ensure"]
        assert client.get("/api/admin/maintenance").status_code==404
    website.web["maintenance"]["enabled"]=False
    with TestClient(create_app(website,reader_auth="public")) as client:
        assert client.get("/api/papers/100/metadata/status").json()["state"]=="disabled"
        assert client.post("/api/papers/100/metadata/ensure",json={},headers={"Origin":"http://testserver"}).status_code==405

def test_failed_coordinator_does_not_expose_private_diagnostics(website,monkeypatch):
    website.web["maintenance"]={"enabled":True}
    def call(*args,**kwargs):raise RuntimeError("private-secret")
    monkeypatch.setattr(maintenance,"call",call)
    with TestClient(create_app(website,reader_auth="public")) as client:
        response=client.get("/api/papers/100/metadata/status")
        assert response.status_code==503
        assert "private-secret" not in response.text

@pytest.mark.parametrize("stage",["references","citations","unknown"])
def test_compatibility_engine_never_locks_spawns_or_mutates_relation_runs(stage):
    from types import SimpleNamespace
    from siftra.engine import Service
    class NeverWrite:
        def run(self,number):return {"params":{"stage":stage}}
        def __getattr__(self,name):raise AssertionError("Unexpected write/lock: "+name)
    service=Service.__new__(Service);service.store=NeverWrite();service.config=SimpleNamespace(web={})
    for operation in (lambda:service.start({"stage":stage}),
                      lambda:service.resume("id"),lambda:service.resume("id",retry=True),lambda:service.work("id")):
        with pytest.raises(ValueError,match="coordinator"):operation()

def test_managed_compatibility_api_rejects_bulk_before_opening_database(website,monkeypatch):
    from siftra import api
    website.web["maintenance"]={"enabled":True}
    def forbidden(*a,**k):raise AssertionError("Database should not be opened")
    monkeypatch.setattr(api,"Store",forbidden)
    for action in ("update","resume","retry"):
        value=api.invoke(action,website,run_id="existing")
        assert value["status"]=="error" and value["code"]=="coordinator_managed" and "coordinator" in value["message"]


@pytest.mark.parametrize("params,expected_code,expected_owner",[
    ({"stage":"metadata","early_access_refresh":True},"root_engine_params","root_engine"),
    ({"stage":"metadata","cooperative_writes":True},"root_engine_params","root_engine"),
    ({"stage":"all","verify_all":True},"root_engine_params","root_engine"),
    ({"stage":"all","workers":2},"unsupported_workers","root_engine"),
    ({"stage":"all","workers":0},"unsupported_workers","root_engine"),
    ({"stage":"all","workers":True},"unsupported_workers","root_engine"),
    ({"stage":"all","custom_flag":"x"},"unsupported_params","root_engine"),
    ({"mode":"distributed_collection","stage":"enrich"},"historical_repair_job","historical_repair"),
    ({"article_list":"selection.txt"},"historical_repair_job","historical_repair"),
    ({"refresh_existing":True},"historical_repair_job","historical_repair"),
    ({"selection_digest":"abc"},"historical_repair_job","historical_repair"),
    ({"selected_articles":["1"]},"historical_repair_job","historical_repair"),
    ({"manifest":"m.json"},"historical_repair_job","historical_repair"),
    ({"manifests":["m.json"]},"historical_repair_job","historical_repair"),
    ({"packets":["p1"]},"historical_repair_job","historical_repair"),
    ({"parts":["part1"]},"historical_repair_job","historical_repair"),
])
def test_compatibility_engine_rejects_unsupported_params_without_extra_queries_or_writes(params,expected_code,expected_owner):
    from types import SimpleNamespace
    from siftra.engine import IncompatibleJobError, Service
    class NeverWrite:
        def run(self,run_id):return {"id":run_id,"status":"paused","params":dict(params),"stats":{}}
        def __getattr__(self,name):raise AssertionError("Unexpected store call: "+name)
    service=Service.__new__(Service)
    service.store=NeverWrite()
    service.config=SimpleNamespace(web={})
    assessment=service.assess_run_compatibility(params=params)
    assert assessment["executable"] is False
    assert assessment["code"]==expected_code
    assert assessment["owner"]==expected_owner
    for operation in (
        lambda:service.start(params),
        lambda:service.resume("a"*32),
        lambda:service.resume("a"*32,retry=True),
        lambda:service.work("a"*32),
    ):
        with pytest.raises(IncompatibleJobError) as exc:
            operation()
        assert exc.value.code==expected_code
        assert exc.value.owner==expected_owner


class _MemoryStore:
    def __init__(self,runs,tasks=None,exports=None):
        self.runs={k:dict(v) for k,v in runs.items()}
        self.tasks=[dict(t) for t in (tasks or [])]
        self.exports=[dict(e) for e in (exports or [])]
        self.writes=[]
        self.locks=[]
        self.db=self

    def commit(self):self.writes.append(("commit",))
    def rollback(self):self.writes.append(("rollback",))
    def close(self):pass

    def lock(self,role="worker"):
        from contextlib import contextmanager
        @contextmanager
        def _cm():
            self.locks.append(role)
            yield
        return _cm()

    def run(self,run_id):
        if run_id not in self.runs:raise ValueError("Unknown run identifier")
        r=self.runs[run_id]
        return {"id":run_id,"status":r["status"],"params":dict(r["params"]),
                "stats":dict(r.get("stats",{})),"error":r.get("error",""),
                "pid":r.get("pid"),"heartbeat":r.get("heartbeat","2026-01-01T00:00:00"),
                "created_at":r.get("created_at","2026-01-01T00:00:00")}

    def set_run(self,run_id,status=None,stats=None,error=None,pid=None):
        self.writes.append(("set_run",run_id,status,error))
        r=self.runs[run_id]
        if status is not None:r["status"]=status
        if stats is not None:r["stats"]=dict(stats)
        if error is not None:r["error"]=error
        if pid is not None:r["pid"]=pid

    def execute(self,sql,params=()):
        s=" ".join(sql.split())
        if s.startswith("SELECT DISTINCT kind FROM tasks"):
            run_id=params[0];allowed=set(params[1:])
            kinds=sorted({t["kind"] for t in self.tasks if t["run_id"]==run_id and t["kind"] not in allowed})
            return [{"kind":k} for k in kinds]
        if s.startswith("SELECT COUNT(*) AS n FROM exports") and "status='dirty'" in s:
            run_id=params[0]
            return [{"n":sum(1 for e in self.exports if e["run_id"]==run_id and e["status"]=="dirty")}]
        if s.startswith("SELECT COUNT(*) AS n FROM exports") and "status IN ('dirty','pending')" in s:
            run_id=params[0]
            return [{"n":sum(1 for e in self.exports if e["run_id"]==run_id and e["status"] in ("dirty","pending"))}]
        if s.startswith("SELECT * FROM exports WHERE run_id=%s AND status='pending'"):
            run_id=params[0]
            return [e for e in self.exports if e["run_id"]==run_id and e["status"]=="pending"]
        if s.startswith("SELECT status,COUNT(*) AS n FROM tasks"):
            run_id=params[0];counts={}
            for t in self.tasks:
                if t["run_id"]==run_id:counts[t["status"]]=counts.get(t["status"],0)+1
            return [{"status":k,"n":v} for k,v in counts.items()]
        if s.startswith("SELECT id,status,params,error,heartbeat,created_at FROM runs"):
            import json
            return [{"id":rid,"status":r["status"],"params":json.dumps(r["params"]),
                     "error":r.get("error",""),"heartbeat":r.get("heartbeat","2026-01-01T00:00:00"),
                     "created_at":r.get("created_at","2026-01-01T00:00:00")} for rid,r in self.runs.items()]
        if s.startswith("SELECT id,pid,status FROM runs"):
            return [{"id":rid,"pid":r.get("pid"),"status":r["status"]}
                    for rid,r in self.runs.items() if r["status"] in ("queued","running","collecting")]
        if s.startswith("UPDATE ") or s.startswith("INSERT ") or s.startswith("DELETE "):
            self.writes.append((s,params))
            return []
        return []

    def next_task(self,run_id,kinds=None):
        allowed=set(kinds or ())
        for t in self.tasks:
            if t["run_id"]==run_id and t["status"]=="pending" and (not allowed or t["kind"] in allowed):
                return dict(t)
        return None

    def task_state(self,task_id,status,error=None):
        self.writes.append(("task_state",task_id,status,error))
        for t in self.tasks:
            if t["id"]==task_id:t["status"]=status;t["error"]=error

    def counts(self,run_id):
        result={}
        for t in self.tasks:
            if t["run_id"]==run_id:result[t["status"]]=result.get(t["status"],0)+1
        result["total"]=sum(result.values())
        result["exports_pending"]=sum(1 for e in self.exports if e["run_id"]==run_id and e["status"] in ("dirty","pending"))
        return result

    def errors(self,run_id):return []
    def deferred_tasks(self,run_id):return []


def test_compatibility_engine_rejects_early_access_only_unrecognized_tasks_collecting_and_dirty_exports():
    from types import SimpleNamespace
    from siftra.engine import IncompatibleJobError, Service
    ea_id="1"*32;unk_id="2"*32;col_id="3"*32;dirty_id="4"*32;ok_id="5"*32
    store=_MemoryStore(
        runs={
            ea_id:{"status":"paused","params":{"stage":"metadata","workers":1},"stats":{}},
            unk_id:{"status":"paused","params":{"stage":"all"},"stats":{}},
            col_id:{"status":"collecting","params":{"stage":"enrich"},"stats":{}},
            dirty_id:{"status":"paused","params":{"stage":"metadata"},"stats":{}},
            ok_id:{"status":"paused","params":{"stage":"catalog","workers":1},"stats":{}},
        },
        tasks=[
            {"id":1,"run_id":ea_id,"kind":"fetch","task_key":"a","payload":{},"status":"done"},
            {"id":2,"run_id":ea_id,"kind":"early_access","task_key":"100","payload":{"number":"100"},"status":"pending"},
            {"id":3,"run_id":unk_id,"kind":"custom_unknown","task_key":"u1","payload":{},"status":"pending"},
            {"id":4,"run_id":ok_id,"kind":"catalog","task_key":"Journals/2026","payload":{},"status":"pending"},
        ],
        exports=[
            {"id":10,"run_id":dirty_id,"path":"articleInfo/Journals/4/2026.json","status":"dirty"},
        ],
    )
    service=Service(SimpleNamespace(web={}),store=store,provider=object())
    for rid,code,owner in [
        (ea_id,"unsupported_task_kinds","root_engine"),
        (unk_id,"unsupported_task_kinds","root_engine"),
        (col_id,"collecting_run","coordinator"),
        (dirty_id,"dirty_exports","root_engine"),
    ]:
        st=service.status(rid)
        assert st["compatibility"]["executable"] is False
        assert st["compatibility"]["code"]==code
        assert st["compatibility"]["owner"]==owner
        assert st["actions"]["resume"]["executable"] is False
        assert st["actions"]["retry"]["executable"] is False
        for op in (lambda:service.resume(rid),lambda:service.resume(rid,retry=True),lambda:service.work(rid)):
            with pytest.raises(IncompatibleJobError) as exc:
                op()
            assert exc.value.code==code
    assert store.writes==[] and store.locks==[]
    assert store.runs[ea_id]["status"]=="paused"
    assert next(t for t in store.tasks if t["id"]==2)["status"]=="pending"
    assert store.runs[dirty_id]["status"]=="paused"
    assert store.counts(dirty_id)["exports_pending"]==1
    ok_status=service.status(ok_id)
    assert ok_status["compatibility"]=={"executable":True,"owner":"website_compat","code":"compatible","reason":""}
    assert ok_status["actions"]["resume"]["executable"] is True
    assert ok_status["actions"]["retry"]["executable"] is True


def test_admin_runs_status_and_operations_enforce_ownership_and_return_409(website,monkeypatch):
    from siftra.web import app as web_app
    from siftra import api as siftra_api
    from test_web import signin
    ea_id="a"*32;ok_id="b"*32
    mem=_MemoryStore(
        runs={
            ea_id:{"status":"paused","params":{"stage":"metadata"},"stats":{}},
            ok_id:{"status":"paused","params":{"stage":"catalog","workers":1},"stats":{}},
        },
        tasks=[
            {"id":1,"run_id":ea_id,"kind":"early_access","task_key":"100","payload":{"number":"100"},"status":"pending"},
            {"id":2,"run_id":ok_id,"kind":"catalog","task_key":"Journals/2026","payload":{},"status":"done"},
        ],
    )
    monkeypatch.setattr(web_app,"Store",lambda config:mem)
    monkeypatch.setattr(siftra_api,"Store",lambda config:mem)
    admin=create_app(website,"admin")
    admin.state.accounts.create("admin_owner","fixture-admin-password","admin")
    admin.state.accounts.reset("admin_owner","fixture-admin-password",must_change=False)
    with TestClient(admin,base_url="http://127.0.0.1:18089") as client:
        r,headers=signin(client,"admin_owner","fixture-admin-password")
        assert r.status_code==200
        listing=client.get("/api/admin/runs").json()
        assert listing["maintenance_managed"] is False
        by_id={item["id"]:item for item in listing["items"]}
        assert by_id[ea_id]["compatibility"]["executable"] is False
        assert by_id[ea_id]["compatibility"]["code"]=="unsupported_task_kinds"
        assert by_id[ea_id]["actions"]["resume"]["executable"] is False
        assert by_id[ok_id]["compatibility"]["executable"] is True
        assert by_id[ok_id]["actions"]["resume"]["executable"] is True
        detail=client.get(f"/api/admin/runs/{ea_id}").json()
        assert detail["compatibility"]["code"]=="unsupported_task_kinds"
        assert detail["actions"]["retry"]["executable"] is False
        for action in ("resume","retry"):
            res=client.post(f"/api/admin/actions/{action}",json={"run_id":ea_id},headers=headers)
            assert res.status_code==409
            body=res.json()
            assert body["code"]=="unsupported_task_kinds" and body["owner"]=="root_engine" and body["message"]
        for payload,expected_code in [
            ({"stage":"references"},"unsupported_stage"),
            ({"stage":"all","early_access_refresh":True},"root_engine_params"),
            ({"stage":"all","cooperative_writes":True},"root_engine_params"),
            ({"stage":"all","workers":4},"unsupported_workers"),
            ({"stage":"enrich","mode":"distributed_collection"},"historical_repair_job"),
        ]:
            res=client.post("/api/admin/actions/update",json=payload,headers=headers)
            assert res.status_code==409
            assert res.json()["code"]==expected_code
        assert mem.writes==[]
        assert mem.runs[ea_id]["status"]=="paused"
        assert mem.tasks[0]["status"]=="pending"
        # Coordinator-managed mode rejects update/resume/retry with 409 without opening Store.
        website.web["maintenance"]={"enabled":True}
        monkeypatch.setattr(siftra_api,"Store",lambda *a,**k:(_ for _ in ()).throw(AssertionError("Store opened")))
        for action,payload in [
            ("update",{"stage":"all"}),
            ("resume",{"run_id":ok_id}),
            ("retry",{"run_id":ok_id}),
        ]:
            res=client.post(f"/api/admin/actions/{action}",json=payload,headers=headers)
            assert res.status_code==409
            assert res.json()["code"]=="coordinator_managed"
            assert "coordinator" in res.json()["message"]
