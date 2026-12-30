"""Strategy-defined data requirements and locally persisted daily checks."""

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass(frozen=True)
class DataRequirement:
    key: str
    label: str
    required: bool = True


class StrategyAvailability:
    def __init__(self, requirements: tuple[DataRequirement, ...]):
        if not requirements or len({item.key for item in requirements}) != len(requirements):
            raise ValueError("Strategy requirements must have unique keys")
        self.requirements = requirements

    def assess(self, checks: dict[str, tuple[bool, str]]) -> dict:
        expected = {item.key for item in self.requirements}
        if set(checks) != expected:
            raise ValueError("Availability checks must cover all strategy requirements")
        return {
            "valid": all(checks[item.key][0] for item in self.requirements if item.required),
            "checks": {
                item.key: {"available": checks[item.key][0], "reason": "" if checks[item.key][0] else checks[item.key][1]}
                for item in self.requirements
            },
        }

    def summarize(self, periods: list[tuple[str, dict]]) -> list[dict]:
        days = {}
        for as_of, assessment in periods:
            day = days.setdefault(as_of[:10], {
                "date": as_of[:10], "total": 0, "usable": 0, "missing_required": {}, "missing_optional": {},
                "skipped_periods": [],
            })
            day["total"] += 1
            day["usable"] += int(assessment["valid"])
            if not assessment["valid"]:
                day["skipped_periods"].append({
                    "as_of": as_of,
                    "missing": [
                        {"key": item.key, "reason": assessment["checks"][item.key]["reason"]}
                        for item in self.requirements if item.required
                        and not assessment["checks"][item.key]["available"]
                    ],
                })
            for requirement in self.requirements:
                check = assessment["checks"][requirement.key]
                if check["available"]:
                    continue
                category = "missing_required" if requirement.required else "missing_optional"
                missing = day[category].setdefault(requirement.key, {
                    "key": requirement.key, "label": requirement.label, "count": 0,
                    "first": as_of, "last": as_of, "examples": [],
                })
                missing["count"] += 1
                missing["last"] = as_of
                if check["reason"] and len(missing["examples"]) < 3 and check["reason"] not in missing["examples"]:
                    missing["examples"].append(check["reason"])
        for day in days.values():
            day["skipped"] = day["total"] - day["usable"]
            day["status"] = "available" if not day["skipped"] else "partial" if day["usable"] else "unavailable"
            day["missing_required"] = list(day["missing_required"].values())
            day["missing_optional"] = list(day["missing_optional"].values())
        return list(days.values())

    def definitions(self) -> list[dict]:
        return [asdict(item) for item in self.requirements]


class StrategyAvailabilityStore:
    def __init__(self, root: Path):
        self.path = Path(root) / ".strategy_data_availability.sqlite"

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=30)
        connection.execute(
            """CREATE TABLE IF NOT EXISTS availability (
                strategy TEXT NOT NULL, symbol TEXT NOT NULL, profile TEXT NOT NULL,
                day TEXT NOT NULL, checked_at TEXT NOT NULL, result TEXT NOT NULL,
                PRIMARY KEY (strategy, symbol, profile, day)
            )"""
        )
        return connection

    def save(self, strategy: str, symbol: str, profile: dict, days: list[dict]) -> str:
        checked_at = datetime.now(timezone.utc).isoformat()
        profile_key = json.dumps(profile, sort_keys=True, separators=(",", ":"), allow_nan=False)
        with closing(self._connect()) as connection:
            with connection:
                connection.executemany(
                    """INSERT INTO availability (strategy, symbol, profile, day, checked_at, result)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(strategy, symbol, profile, day)
                       DO UPDATE SET checked_at=excluded.checked_at, result=excluded.result""",
                    [(strategy, symbol, profile_key, day["date"], checked_at, json.dumps(day, allow_nan=False))
                     for day in days],
                )
        return checked_at

    def load(self, strategy: str, symbol: str, profile: dict, start: str, end: str) -> list[dict]:
        profile_key = json.dumps(profile, sort_keys=True, separators=(",", ":"), allow_nan=False)
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """SELECT checked_at, result FROM availability
                   WHERE strategy=? AND symbol=? AND profile=? AND day BETWEEN ? AND ? ORDER BY day""",
                (strategy, symbol, profile_key, start, end),
            ).fetchall()
        return [{"checked_at": checked_at, **json.loads(result)} for checked_at, result in rows]
