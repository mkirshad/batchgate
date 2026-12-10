"""An Airflow DAG that checks the day's batch before loading it.

The check task raises when batchgate blocks the batch, so the load task does not run. The rules file was made once
with `batchgate fit` and is kept beside the DAG. Paths are examples: change them to yours.
"""
import pendulum
from airflow.decorators import dag, task

RULES = "/opt/airflow/rules/invoices.json"
STORES = "/opt/airflow/data/stores.csv"


@dag(schedule="0 6 * * *", start_date=pendulum.datetime(2024, 1, 1, tz="UTC"), catchup=False, tags=["batchgate"])
def invoices_daily():

    @task
    def check(ds=None):
        import pandas as pd
        from batchgate import Gate

        batch = pd.read_csv("/opt/airflow/data/incoming/invoices-%s.csv" % ds)
        refs = {"stores": set(pd.read_csv(STORES)["store_id"])}
        verdict = Gate.load(RULES).check(batch, day=ds, refs=refs)
        print(verdict)
        if verdict.block:
            raise ValueError("batchgate blocked the batch of %s:\n%s" % (ds, verdict))
        return verdict.to_dict()

    @task
    def load(verdict):
        ...                                              # your load step: runs only when the batch passed

    load(check())


invoices_daily()
