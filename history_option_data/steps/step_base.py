import logging
from abc import ABC, abstractmethod
from typing import Protocol, Sequence

log = logging.getLogger(__name__)
EXPECTED_STEP_ERRORS = (RuntimeError, ValueError, OSError)


class DownloadStep(Protocol):
    """One stage of the download. `run` returns the symbols it failed for."""

    name: str

    def run(self, symbols: Sequence[str]) -> list[str]: ...


class PerSymbolStep(ABC):
    """Base for stages that work one symbol at a time; a failure of one symbol does not stop the others."""

    name = ""

    def run(self, symbols: Sequence[str]) -> list[str]:
        failed = []
        for symbol in symbols:
            try:
                self._run_symbol(symbol)
            except EXPECTED_STEP_ERRORS as exc:
                log.error("%s: %s", symbol, exc)
                failed.append(symbol)
            except Exception:  # a failed symbol must not stop the others, but a code bug needs its traceback
                log.exception("%s: unexpected error", symbol)
                failed.append(symbol)
        return failed

    @abstractmethod
    def _run_symbol(self, symbol: str) -> None: ...
