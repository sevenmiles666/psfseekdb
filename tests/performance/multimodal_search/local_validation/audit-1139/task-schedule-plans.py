"""Compare the original task scan with bounded, per-state schedule ranges."""
from pathlib import Path

probe = Path(__file__).with_name("burst_probe.py")
source = probe.read_text().split("with ThreadingHTTPServer(", 1)[0]
env = {"__name__": "schedule_probe"}
exec(compile(source, str(probe), "exec"), env)

table = "oceanbase.__all_ai_column_task"
original = (
    f"SELECT table_id, HEX(request_id), rowkey_predicate, eligible_ts FROM {table} "
    "WHERE state IN (1,2,3) ORDER BY eligible_ts LIMIT 1"
)
branches = [
    f"(SELECT /*+ INDEX(q idx_ai_column_task_schedule) */ table_id, request_id, eligible_ts "
    f"FROM {table} q WHERE state={state} ORDER BY eligible_ts LIMIT 1)"
    for state in (1, 2, 3)
]
candidate = (
    "SELECT table_id, HEX(request_id), eligible_ts FROM ("
    + " UNION ALL ".join(branches)
    + " ORDER BY eligible_ts LIMIT 1) candidates"
)

with env["ThreadingHTTPServer"](("127.0.0.1", env["args"].mock_port), env["Mock"]) as server:
    env["Thread"](target=server.serve_forever, daemon=True).start()
    process = env["start_db"]("plans")
    try:
        env["until"](env["listening"], seconds=90, interval=.2)
        with env["connect"]() as conn:
            sql = env["sql"]
            env["setup"](conn)
            env["until"](lambda: env["same_vec"](env["point"](conn, 1), "seed"))
            sql(conn, "START TRANSACTION")
            rows = [(100 + i, f"c3-64-0-{i}-new", 1) for i in range(64)]
            sql(conn, "INSERT INTO ai_docs (id,content,version) VALUES " + ",".join(["(%s,%s,%s)"]*64),
                tuple(value for row in rows for value in row))
            selected = []
            for q in (original, candidate):
                for row in sql(conn, "EXPLAIN " + q):
                    print(next(iter(row.values())))
                result, = sql(conn, q)
                selected.append(result["eligible_ts"])
                print(result)
            assert selected[0] == selected[1], selected
            conn.rollback()
    finally:
        env["stop_db"](process)
        server.shutdown()
