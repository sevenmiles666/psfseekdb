import json
import random
import statistics
import time
from pathlib import Path

import pymysql

conn = pymysql.connect(host='127.0.0.1', port=2882, user='root', autocommit=True)
cur = conn.cursor()
cur.execute('CREATE DATABASE round1_probe')
cur.execute('USE round1_probe')
cur.execute('CREATE TABLE tasks(id BIGINT PRIMARY KEY, state INT, eligible_ts BIGINT, payload VARCHAR(200), KEY schedule(state,eligible_ts))')
old = 'SELECT id,eligible_ts,payload FROM tasks WHERE state IN (0,1,2) ORDER BY eligible_ts LIMIT 1'
new = 'SELECT id,eligible_ts,payload FROM (' + ' UNION ALL '.join(
    f'(SELECT id,eligible_ts,payload FROM tasks WHERE state={s} ORDER BY eligible_ts LIMIT 1)' for s in (0,1,2)
) + ') c ORDER BY eligible_ts LIMIT 1'
result = {'engine': 'candidate seekdb', 'scope': 'diagnostic SQL only; not official QPS', 'samples': []}
rng = random.Random(20261205)
for n in (3,1000,10000):
    cur.execute('TRUNCATE TABLE tasks')
    values = [(i, i % 3, rng.randrange(10000000), 'task-' + str(i)) for i in range(n)]
    cur.executemany('INSERT INTO tasks VALUES(%s,%s,%s,%s)', values)
    expected = min(values, key=lambda row: row[2])[2]
    timings = {'before': [], 'candidate': []}
    for trial in range(36):
        queries = [('before',old),('candidate',new)]
        if trial % 2:
            queries.reverse()
        for name, query in queries:
            start = time.perf_counter()
            cur.execute(query)
            rows = cur.fetchall()
            elapsed = 1000 * (time.perf_counter()-start)
            assert len(rows)==1 and rows[0][1]==expected, rows
            if trial >= 6:
                timings[name].append(elapsed)
    plans = {}
    for name, query in [('before',old),('candidate',new)]:
        cur.execute('EXPLAIN ' + query)
        plans[name] = cur.fetchall()
    result['samples'].append({'rows': n, 'median_ms': {name:statistics.median(v) for name,v in timings.items()}, 'raw_ms': timings, 'plans': plans})
    print(json.dumps(result['samples'][-1], default=str), flush=True)
Path('/mnt/e/qcoder/.research/seekdb-finals-build-logs/scheduler-real-seekdb.json').write_text(json.dumps(result,indent=2,default=str)+'\n')
cur.execute('DROP DATABASE round1_probe')
conn.close()
