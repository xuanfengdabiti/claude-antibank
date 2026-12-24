from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass
class CheckItem:
    name: str
    status: str
    message: str
    details: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"name": self.name, "status": self.status, "message": self.message}
        if self.details:
            data["details"] = self.details
        return data


@dataclass
class PlanItem:
    operation: str
    description: str
    changed: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
