"""Snowflake (track P4): signing in with SnowflakeSettings, the profile dbt reads,
the reader and builder identities and the grant SQL.

Database drivers are imported only by warehouse.py and rawstore.py (rule 5 of
2.0), so the connection code itself goes in warehouse.py's Snowflake half.
"""

from __future__ import annotations
