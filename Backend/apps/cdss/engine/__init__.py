"""
CDSS rule engine: pure Python, no Django imports, so every rule can be unit-tested without a database.

The services layer (apps/cdss/services) reads the database, builds the input dataclasses from
engine/types.py, calls the rule functions here and saves the results.
"""
