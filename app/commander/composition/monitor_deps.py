"""Layer: Composition.
Responsibility: Construct and inject read-only Monitor dependencies.
Dependencies: application Monitor queries, bounded infrastructure reader and standard library.
"""

from dataclasses import dataclass
from pathlib import Path

from commander.application.monitor.queries import DetailQuery, HistoryQuery
from commander.infrastructure.monitor.reader import BoundedMonitorReader


@dataclass(frozen=True)
class MonitorQueries:
    history: HistoryQuery
    detail: DetailQuery


def monitor_queries(root: Path) -> MonitorQueries:
    reader = BoundedMonitorReader(root)
    return MonitorQueries(HistoryQuery(reader), DetailQuery(reader))
