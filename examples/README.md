# Examples

Run them from this folder after `pip install batchgate`.

- `make_demo_data.py [folder]`: writes `history.csv` (30 days of invoices), `good.csv`, `bad.csv` and `stores.csv`
  to `demo` or to the folder given. The files are the same every time.
- `make_week.py [folder]`: after `make_demo_data.py`, writes one week of nightly files to `demo/week`, some of them
  faulty: a broken sum, the file of the night before delivered again, a store that is not in the table, amounts in
  cents, and a small store that sent nothing (the one fault of the week that passes). Its first lines say which
  night holds what.
- `check_before_load.py`: learns rules from `demo/history.csv` with the Python API and checks the good and the bad
  batch. It exits with 0 only when the good batch passed and the bad one was blocked.
- `airflow_dag.py`: an Airflow DAG whose check task raises when the batch is blocked, so the load does not run.
  Change the paths to yours.
- `nightly.sh`: a scheduled script around `batchgate check --report` that tells a blocked batch (exit 1) from a
  check that could not run (exit 2).
- `github-workflow.yml`: a workflow that checks a data file with the GitHub Action
  (`uses: mkirshad/batchgate@v0.8.0`) and keeps the report.

The same demo from the command line:

```bash
python make_demo_data.py
batchgate fit demo/history.csv --split-by invoice_time -o demo/rules.json --ref stores=demo/stores.csv:store_id
batchgate check demo/good.csv -r demo/rules.json --ref stores=demo/stores.csv:store_id --day 2024-03-31
batchgate check demo/bad.csv -r demo/rules.json --ref stores=demo/stores.csv:store_id --day 2024-03-31 --report demo/bad.md
```

And the week, one night at a time, with the night before as `--previous`:

```bash
python make_week.py
batchgate check demo/week/2024-04-03.csv -r demo/rules.json --ref stores=demo/stores.csv:store_id --day 2024-04-03 \
    --previous demo/week/2024-04-02.csv
```
