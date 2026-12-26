"""The whole suite fails on a warning that pandas gives for something it will remove in pandas 4 (pandas 3 names
such a warning Pandas4Warning). Older pandas has no such class and the suite runs as before."""
import pandas as pd


def pytest_configure(config):
    if hasattr(pd.errors, "Pandas4Warning"):
        config.addinivalue_line("filterwarnings", "error::pandas.errors.Pandas4Warning")
