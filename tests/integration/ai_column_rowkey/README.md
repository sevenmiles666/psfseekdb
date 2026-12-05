# AI task rowkey regression

Run from the repository root against a disposable candidate seekdb instance.
The database in the client configuration must exist and the test user must have
permission to register AI models. Port 19131 must be free.

```bash
MYSQLTEST="$PWD/deps/3rd/usr/local/oceanbase/obclient/bin/mysqltest"
"$MYSQLTEST" --defaults-file=/absolute/path/to/test-client.cnf \
  --test-file="$PWD/tests/integration/ai_column_rowkey/string_rowkey_modes.test" \
  --result-file="$PWD/tests/integration/ai_column_rowkey/string_rowkey_modes.result"
```

Use the mysqltest executable installed by `build.py init` if its path differs.
The case starts the repository mock, creates two tables in the selected test
database, and removes its tables and model registrations on success. On failure,
inspect the diff before rerunning and stop its mock with the command below.

```bash
python3 tools/deploy/mysql_test/test_suite/ai_function/include/ai_column_mock.py stop 19131
```

Both SQL-mode directions cover ordinary, backslash, quote, and Unicode primary
keys. All rows must receive the expected embedding. The `.result` file is a
handwritten expectation. This candidate has not yet been compiled or run against
seekdb, so the case currently carries no database PASS claim.
