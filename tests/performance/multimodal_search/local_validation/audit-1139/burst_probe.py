"""Run independent A3, B1, B2, C3 and B3 checks from the seekdb source root."""
import argparse
from collections import Counter
from contextlib import contextmanager
import datetime as dt
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import subprocess
import sys
from threading import Event, Lock, Thread
import time

import pymysql

HERE = Path("tests/performance/multimodal_search").resolve()
sys.path.insert(0, str(HERE))
from database_adapter import DatabaseAdapter

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("binary", type=Path)
parser.add_argument("out", type=Path)
parser.add_argument("--db-port", type=int, default=2883)
parser.add_argument("--mock-port", type=int, default=19132)
parser.add_argument("--recovery-timeout", type=float, default=335)
parser.add_argument("--only", choices=("routes", "c3"))
parser.add_argument("--large-burst", type=int, default=64)
parser.add_argument("--c3-only", action="store_const", const="c3", dest="only")
args = parser.parse_args()
out = args.out.resolve()
out.mkdir()
instance = out / "instance"
instance.mkdir()
events = (out / "events.jsonl").open("w", buffering=1)
lock = Lock()
counts = Counter()
milestones = {}
gates = {name: Event() for name in ("update-old", "reuse-old", "restart-old")}
recovery_gate = Event()
vectors = {"seed": [0, 1, 0, 0], "filler": [0, 0, 0, 1], "new": [1, 0, 0, 0],
           "old": [0, 0, 1, 0]}
statement_log = (out / "sql.jsonl").open("w", buffering=1)


def event(kind, **data):
    now = time.time()
    item = dict(event=kind, time=now, **data)
    with lock:
        events.write(json.dumps(item, default=str) + "\n")
        if "token" in data:
            milestones[(kind, data["token"], data.get("attempt", 1))] = now
    return now


class Mock(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        token = body["input"]
        if isinstance(token, list):
            token, = token
        with lock:
            counts[token] += 1
            attempt = counts[token]
        event("mock_start", token=token, attempt=attempt)
        gate = gates.get(token) if attempt == 1 else None
        if token == "restart-old" and attempt == 2:
            gate = recovery_gate
        if gate is not None and not gate.wait(30):
            event("mock_cancel", token=token, attempt=attempt)
            return
        vec = vectors[token.rsplit("-", 1)[-1]]
        payload = json.dumps(dict(object="list", model=body["model"],
                                  data=[dict(index=0, object="embedding", embedding=vec)])).encode()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except OSError:
            event("mock_disconnected", token=token, attempt=attempt)
            return
        event("mock_return", token=token, attempt=attempt)


def connect():
    return pymysql.connect(host="127.0.0.1", port=args.db_port, user="root",
                           autocommit=True, read_timeout=15, connect_timeout=2,
                           cursorclass=pymysql.cursors.DictCursor)


def sql(conn, statement, params=(), *, log=True):
    with conn.cursor() as cursor:
        cursor.execute(statement, params)
        result = cursor.fetchall()
        if log:
            statement_log.write(json.dumps(dict(sql=cursor.mogrify(statement, params), rows=result),
                                           default=str) + "\n")
        return result


def until(action, *, seconds=15, interval=.01):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        answer = action()
        if answer:
            return answer
        time.sleep(interval)
    raise AssertionError(f"timed out after {seconds}s: {action}")


def listening():
    try:
        with connect() as conn:
            return sql(conn, "SELECT 1", log=False)
    except pymysql.MySQLError:
        return False


def start_db(label):
    with (out / f"{label}.log").open("w") as log:
        process = subprocess.Popen([args.binary.resolve(), "--nodaemon",
                                    f"--base-dir={instance}", f"--port={args.db_port}"],
                                   stdout=log, stderr=subprocess.STDOUT)
    event("db_started", stage=label, pid=process.pid)
    return process


def stop_db(process, *, crash=False):
    if process.poll() is None:
        if crash:
            process.kill()
        else:
            process.terminate()
        try:
            process.wait(20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    event("db_stopped", code=process.returncode)


def approximate(table, column, limit, where=""):
    return (f"SELECT /*+ INDEX(d idx_{column}) */ id, content, vec "
            f"FROM {table} d {where} ORDER BY cosine_distance({column},%s) "
            f"APPROXIMATE LIMIT {limit}")


def check_plan(conn, statement, params, operator):
    plan = sql(conn, "EXPLAIN " + statement, params)
    assert any(operator in op for op, _ in DatabaseAdapter.plan_scans(plan)), plan


def check_a3(conn):
    sql(conn, """CREATE TABLE docs(
        tenant_id BIGINT, doc_id BIGINT, title VARCHAR(200), description TEXT,
        visibility VARCHAR(16), allowed_principals JSON, content_version BIGINT,
        text_vec VECTOR(4), image_vec VECTOR(4), PRIMARY KEY(tenant_id,doc_id))""")
    sql(conn, """INSERT INTO docs VALUES
        (1,10,'moon moon moon','moon moon','public','[]',1,NULL,[0,1,0,0]),
        (1,20,'moon','other','public','[]',1,[0.8,0.6,0,0],[0.8,0.6,0,0]),
        (1,30,'other','other','public','[]',1,[0.99,0.1,0,0],[1,0,0,0]),
        (1,99,'moon moon moon moon moon','moon','private','[]',1,[1,0,0,0],NULL),
        (2,98,'moon moon moon moon','moon','public','[]',1,[1,0,0,0],NULL)""")
    sql(conn, "CREATE VECTOR INDEX idx_text_vec ON docs(text_vec) WITH(distance=cosine,type=hnsw,lib=vsag)")
    sql(conn, "CREATE VECTOR INDEX idx_image_vec ON docs(image_vec) WITH(distance=cosine,type=hnsw,lib=vsag)")
    sql(conn, "CREATE FULLTEXT INDEX idx_fts ON docs(title,description) WITH PARSER ngram")
    adapter = DatabaseAdapter.__new__(DatabaseAdapter)
    adapter.quality = json.loads((HERE / "data/quality.json").read_text())
    adapter.dimension = adapter.quality["dimension"]
    adapter.version = adapter.quality["model_version"]
    adapter.identities = {"alice": dict(tenant_id=1, user="alice", groups=["buyers"])}
    assert adapter.dimension == 4
    body = dict(model_version=adapter.version, mode="ann", rerank=False, top_k=3, text="moon",
                text_vector=vectors["new"], image_vector=vectors["seed"])
    distance = "cosine_distance(text_vec,%s)"
    raw = f"""SELECT /*+ INDEX(d idx_text_vec) */ doc_id FROM docs d
               WHERE text_vec IS NOT NULL ORDER BY {distance} APPROXIMATE LIMIT 2"""
    params = (json.dumps(vectors["new"]),)
    check_plan(conn, raw, params, "VECTOR INDEX")
    nearest = [row["doc_id"] for row in sql(conn, raw, params)]
    assert set(nearest) == {98, 99}, nearest
    legal_fts = """SELECT /*+ INDEX(d idx_fts) */ d.doc_id FROM docs d
        WHERE d.tenant_id=1 AND (d.visibility='public' OR JSON_CONTAINS(d.allowed_principals,%s))
        AND MATCH(d.title,d.description) AGAINST (%s IN NATURAL LANGUAGE MODE)
        ORDER BY MATCH(d.title,d.description) AGAINST (%s IN NATURAL LANGUAGE MODE) DESC, d.doc_id LIMIT 2"""
    params = ('"user:alice"', "moon", "moon")
    fts_plan = sql(conn, "EXPLAIN " + legal_fts, params)
    assert DatabaseAdapter.plan_uses_index(fts_plan, "idx_fts", "TEXT"), fts_plan
    assert [row["doc_id"] for row in sql(conn, legal_fts, params)] == [10, 20]
    orders = {}
    for route_list, expected in [
            (["fts"], [10, 20]), (["text_text"], [30, 20]),
            (["fts", "text_text"], [20, 10, 30])]:
        test = dict(body, routes=route_list)
        if len(route_list) == 1:
            route = route_list[0]
            # The tight budget would be exhausted by ineligible rows if applied first.
            adapter.quality["budgets"][route] = 2
        query, params = adapter.search_sql(test, "alice")
        if "text_text" in route_list:
            check_plan(conn, query, params, "VECTOR INDEX")
        rows = sql(conn, query, params)
        assert [row["doc_id"] for row in rows] == expected and all(row["legal"] for row in rows), rows
        orders["+".join(route_list)] = rows
    assert abs(orders["fts+text_text"][0]["fusion_score"] - 2 / 62) < 1e-12
    event("A3_pass", nearest_without_acl=nearest, routes=orders, expected_winner_score=2 / 62)
    all_routes = ["fts", "text_text", "text_image", "image_image"]
    a2 = {}
    for routes, expected in [
            (["text_image"], [30, 20, 10]), (["image_image"], [10, 20, 30]),
            (all_routes, [20, 10, 30])]:
        query, params = adapter.search_sql(dict(body, routes=routes), "alice")
        check_plan(conn, query, params, "VECTOR INDEX")
        rows = sql(conn, query, params)
        assert [row["doc_id"] for row in rows] == expected and all(row["legal"] for row in rows), rows
        a2["+".join(routes)] = rows
    event("A2_pass", routes=a2)


def setup(conn):
    sql(conn, "CREATE DATABASE mm_finals_probe")
    sql(conn, "USE mm_finals_probe")
    sql(conn, "CALL DBMS_AI_SERVICE.CREATE_AI_MODEL(%s,%s)",
        ("probe_model", json.dumps(dict(type="dense_embedding", model_name="probe"))))
    endpoint = dict(ai_model_name="probe_model", provider="openai", access_key="local-probe",
                    request_model_name="probe", url=f"http://127.0.0.1:{args.mock_port}/v1/embeddings")
    sql(conn, "CALL DBMS_AI_SERVICE.CREATE_AI_MODEL_ENDPOINT(%s,%s)",
        ("probe_endpoint", json.dumps(endpoint)))
    sql(conn, """CREATE TABLE ai_docs(
        id BIGINT PRIMARY KEY, content VARCHAR(200), version BIGINT,
        vec VECTOR(4) AI COLUMN(AI_EMBED('probe_model',content,4))
        WITH(sync_mode='async',max_retries=3))""")
    sql(conn, "INSERT INTO ai_docs (id,content,version) VALUES (1,'seed',1)")


def point(conn, doc_id, *, log=False):
    rows = sql(conn, "SELECT content,version,vec FROM ai_docs WHERE id=%s", (doc_id,), log=log)
    return rows[0] if rows else None


def same_vec(row, color):
    return row and row["vec"] and json.loads(row["vec"]) == vectors[color]


def ann(conn, color, *, limit=1, log=False):
    query = approximate("ai_docs", "vec", limit)
    return sql(conn, query, (json.dumps(vectors[color]),), log=log)


def tasks(conn, *, log=False):
    return sql(conn, """SELECT HEX(k.request_id) request_id, k.rowkey_predicate,
        k.state, k.retry_count, HEX(k.lease_token) lease, k.eligible_ts, k.gmt_modified,
        TIMESTAMPDIFF(MICROSECOND,NOW(6),k.eligible_ts)/1e6 AS lease_remaining
        FROM oceanbase.__all_ai_column_task k
        JOIN oceanbase.__all_table t ON k.table_id=t.table_id
        JOIN oceanbase.__all_database d ON t.database_id=d.database_id
        WHERE d.database_name='mm_finals_probe' AND t.table_name='ai_docs'""", log=log)


def c3(conn):
    # Same Mock, index and polling cadence for serial and burst workloads.
    query = approximate("ai_docs", "vec", max(128, args.large_burst * 2))
    check_plan(conn, query, (json.dumps(vectors["new"]),), "VECTOR INDEX")
    for n, repeats in ((1, 12), (args.large_burst, 3)):
        for run in range(repeats):
            rows = [(100 + i, f"c3-{n}-{run}-{i}-new", run + 1) for i in range(n)]
            pending, published, searchable = dict((doc_id, tok) for doc_id, tok, _ in rows), {}, {}
            sql(conn, "START TRANSACTION")
            sql(conn, "INSERT INTO ai_docs (id,content,version) VALUES " + ",".join(["(%s,%s,%s)"] * n),
                tuple(value for row in rows for value in row))
            task_rows = tasks(conn, log=True)
            request_ids = {
                int(re.fullmatch(r"`id` = (\d+)", row["rowkey_predicate"])[1]): row["request_id"]
                for row in task_rows
            }
            assert request_ids.keys() == pending.keys(), task_rows
            commit_start = event("commit_start", size=n, run=run)
            conn.commit()
            commit_ack = event("commit_ack", size=n, run=run)

            def poll():
                for row in sql(conn, "SELECT id,content,vec FROM ai_docs WHERE id>=100", log=False):
                    doc_id = row["id"]
                    if doc_id not in published and row["content"] == pending[doc_id] and same_vec(row, "new"):
                        published[doc_id] = event("point_visible", token=row["content"])
                for row in ann(conn, "new", limit=max(128, args.large_burst * 2)):
                    doc_id = row["id"]
                    if doc_id in published and doc_id not in searchable and same_vec(row, "new"):
                        searchable[doc_id] = event("ann_visible", token=pending[doc_id])
                return len(searchable) == n

            until(poll, seconds=35, interval=.005)
            for doc_id, token in pending.items():
                event("C3_sample", token=token, size=n, run=run, commit_start=commit_start,
                      commit_ack=commit_ack, request_id=request_ids[doc_id],
                      mock_start=milestones[("mock_start", token, 1)],
                      mock_return=milestones[("mock_return", token, 1)],
                      write_visible=published[doc_id], ann_visible=searchable[doc_id])
            sql(conn, "DELETE FROM ai_docs WHERE id>=100")
    claims = {}
    claim_pattern = re.compile(r"\[([^\]]+)\].*AI worker claimed task group.*request_hex=([0-9A-F]+)")
    for logfile in (instance / "log").glob("seekdb.log*"):
        with logfile.open(errors="replace") as stream:
            for line in stream:
                match = claim_pattern.match(line)
                if match:
                    timestamp, request_id = match.groups()
                    claims[request_id] = dt.datetime.fromisoformat(timestamp).timestamp()
    for request_id, claimed_at in claims.items():
        event("worker_claim", request_id=request_id, claimed_at=claimed_at)
    event("C3_pass")


def b1(conn):
    sql(conn, "INSERT INTO ai_docs (id,content,version) VALUES (10,'snap-old',1)")
    until(lambda: same_vec(point(conn, 10), "old"))
    with connect() as reader:
        sql(reader, "USE mm_finals_probe")
        sql(reader, "SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        sql(reader, "START TRANSACTION WITH CONSISTENT SNAPSHOT")
        assert same_vec(point(reader, 10, log=True), "old")
        sql(conn, "START TRANSACTION")
        sql(conn, "UPDATE ai_docs SET content='rollback-new',version=2 WHERE id=10")
        assert point(conn, 10, log=True)["content"] == "rollback-new"
        assert point(reader, 10, log=True)["content"] == "snap-old"
        sql(conn, "ROLLBACK")
        assert point(conn, 10, log=True)["content"] == "snap-old"
        assert counts["rollback-new"] == 0
        sql(conn, "UPDATE ai_docs SET content='snap-new',version=2 WHERE id=10")
        until(lambda: same_vec(point(conn, 10), "new"))
        assert same_vec(point(reader, 10, log=True), "old")
        assert ann(reader, "old", log=True)[0]["id"] == 10
        sql(reader, "COMMIT")
        assert same_vec(point(reader, 10, log=True), "new")
        assert ann(reader, "new", log=True)[0]["id"] == 10
    sql(conn, "DELETE FROM ai_docs WHERE id=10")
    event("B1_pass")


def b2(conn):
    for label in ("update", "reuse"):
        old, new = label + "-old", label + "-new"
        sql(conn, "INSERT INTO ai_docs (id,content,version) VALUES (20,%s,1)", (old,))
        until(lambda: ("mock_start", old, 1) in milestones)
        old_task = tasks(conn, log=True)
        assert len(old_task) == 1 and old_task[0]["lease"], old_task
        if label == "reuse":
            sql(conn, "DELETE FROM ai_docs WHERE id=20")
            sql(conn, "INSERT INTO ai_docs (id,content,version) VALUES (20,%s,1)", (new,))
        else:
            sql(conn, "UPDATE ai_docs SET content=%s,version=2 WHERE id=20", (new,))
        until(lambda: same_vec(point(conn, 20), "new"))
        event("before_release", token=old, row=point(conn, 20, log=True), indexed=ann(conn, "new", log=True))
        event("mock_release", token=old)
        gates[old].set()
        until(lambda: ("mock_return", old, 1) in milestones)
        until(lambda: not tasks(conn))
        actual = point(conn, 20, log=True)
        result = ann(conn, "new", log=True)
        assert actual["content"] == new and same_vec(actual, "new"), actual
        assert result[0]["id"] == 20 and result[0]["content"] == new and same_vec(result[0], "new"), result
        assert milestones[("mock_return", new, 1)] < milestones[("mock_return", old, 1)]
        event("B2_pass", scenario=label, current=actual, indexed=result)
        sql(conn, "DELETE FROM ai_docs WHERE id=20")


def b3(conn, process):
    sql(conn, "INSERT INTO ai_docs (id,content,version) VALUES (30,'restart-old',1)")
    until(lambda: ("mock_start", "restart-old", 1) in milestones)
    claimed = tasks(conn, log=True)
    assert len(claimed) == 1 and claimed[0]["lease"] and not point(conn, 30, log=True)["vec"], claimed
    event("B3_crash", claimed=claimed)
    stop_db(process, crash=True)
    gates["restart-old"].set()
    return claimed


def b3_after_restart(conn, claimed):
    until(lambda: ("mock_start", "restart-old", 2) in milestones,
          seconds=args.recovery_timeout, interval=.05)
    snapshot = tasks(conn, log=True)
    assert len(snapshot) == 1 and snapshot[0]["request_id"] == claimed[0]["request_id"], snapshot
    assert snapshot[0]["lease"] and snapshot[0]["lease"] != claimed[0]["lease"], snapshot
    assert snapshot[0]["retry_count"] == claimed[0]["retry_count"], snapshot
    assert not point(conn, 30, log=True)["vec"]
    event("B3_reclaimed", persisted=snapshot)
    recovery_gate.set()
    until(lambda: same_vec(point(conn, 30), "old"), interval=.02)
    until(lambda: ann(conn, "old")[0]["id"] == 30)
    assert counts["restart-old"] == 2 and not tasks(conn, log=True), counts
    actual = point(conn, 30, log=True)
    assert actual["content"] == "restart-old" and actual["version"] == 1
    assert same_vec(ann(conn, "old", log=True)[0], "old")
    event("B3_pass", attempts=counts["restart-old"], current=actual)


with ThreadingHTTPServer(("127.0.0.1", args.mock_port), Mock) as server:
    Thread(target=server.serve_forever, daemon=True).start()
    process = start_db("first")
    try:
        until(listening, seconds=90, interval=.2)
        with connect() as conn:
            if args.only == "routes":
                sql(conn, "CREATE DATABASE mm_finals_probe")
                sql(conn, "USE mm_finals_probe")
                check_a3(conn)
                sys.exit(0)
            setup(conn)
            until(lambda: same_vec(point(conn, 1), "seed"), seconds=30)
            sql(conn, "CREATE VECTOR INDEX idx_vec ON ai_docs(vec) WITH(distance=cosine,type=hnsw,lib=vsag)")
            c3(conn)
            if args.only is None:
                check_a3(conn)
                b1(conn)
                b2(conn)
                claimed = b3(conn, process)
        if args.only is None:
            process = start_db("restarted")
            until(listening, seconds=90, interval=.2)
            with connect() as conn:
                sql(conn, "USE mm_finals_probe")
                b3_after_restart(conn, claimed)
    finally:
        stop_db(process)
        server.shutdown()
