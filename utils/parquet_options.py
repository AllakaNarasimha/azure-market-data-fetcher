"""Shared parquet write settings. Zstandard is read natively by DuckDB, pandas and pyarrow and compresses better than snappy."""

PARQUET_COMPRESSION = "zstd"
