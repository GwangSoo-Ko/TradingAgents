"""Swing pipeline contract tests and frozen golden fixtures (spec 2026-10-06 §5.10, §9).

Outside the long-term alpha-pulse contract lock (``tests/alphapulse_contract``).
Keep this module import-free (it is only the package marker); the subprocess bootstrap ``_bootstrap_swing.py`` runs as a script and imports only the alpha-pulse harness guards before ``swing_main.py``.
"""
