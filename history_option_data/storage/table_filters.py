"""Shared exact-value selections for paginated SQLite tables."""

import json


def selection_clauses(selected: dict, columns: set[str], name: str, omit: str = "",
                      *, empty_as_dash: bool = False) -> tuple[str, list]:
    if not isinstance(selected, dict):
        raise ValueError(f"Invalid {name} selections")
    where, arguments = "", []
    for key, values in selected.items():
        excluded = isinstance(values, dict) and set(values) == {"exclude"}
        items = values["exclude"] if excluded else values
        if key not in columns or not isinstance(items, list) or any(not isinstance(value, str) for value in items):
            raise ValueError(f"Invalid {name} selections")
        if key != omit:
            operator = "NOT IN" if excluded else "IN"
            field = f"COALESCE(CAST({key} AS TEXT), '-')" if empty_as_dash else f"CAST({key} AS TEXT)"
            where += f" AND {field} {operator} (SELECT value FROM json_each(?))"
            arguments.append(json.dumps(items))
    return where, arguments
