"""Fixtures shared by every test under ``tests/swing_contract``: the swing suite-wide report
reader check (rulings R-21, R-80) -- no swing report file a scenario writes under its
``tmp_path`` reads as a long-term rating."""

from tests.swing.conftest import _no_swing_report_reads_as_a_rating  # noqa: F401
