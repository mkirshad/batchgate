"""The whole suite fails on a warning that pandas gives for something it will remove in pandas 4 (pandas 3 names
such a warning Pandas4Warning). Older pandas has no such class and the suite runs as before.

pandas below 2 with numpy 1.25 or later warns inside pandas itself, under pytest only, that np.find_common_type is on
its way out. The command line prints every warning, so tests that read what it printed would see that line."""
import pandas as pd


def pytest_configure(config):
    if hasattr(pd.errors, "Pandas4Warning"):
        config.addinivalue_line("filterwarnings", "error::pandas.errors.Pandas4Warning")
    config.addinivalue_line("filterwarnings", "ignore:np.find_common_type is deprecated:DeprecationWarning")
