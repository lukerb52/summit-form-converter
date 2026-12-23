"""Privacy-first, local table assistant used by the desktop UI.

The assistant intentionally has no network dependency.  It combines lightweight
intent recognition with data-quality heuristics so the application remains useful
without an API key or Internet access.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable


@dataclass(frozen=True)
class AssistantResult:
    rows: list[list[str]]
    message: str
    changed: bool = False


class DataAssistant:
    """Analyze and transform tabular data from natural-language instructions."""

    _ROLE_PATTERNS = {
        "Full name": ("name", "full name", "customer", "client", "contact"),
        "Email": ("email", "e-mail", "mail"),
        "Phone": ("phone", "telephone", "mobile", "cell"),
        "Address": ("address", "street", "city", "state", "province", "postal", "zip"),
        "Date": ("date", "dob", "birthday", "created", "updated"),
        "Identifier": ("id", "number", "no", "code", "reference"),
        "Amount": ("amount", "price", "cost", "total", "balance", "fee"),
        "Description": ("description", "notes", "comment", "details", "summary"),
    }

    def analyze(self, rows: list[list[str]]) -> list[str]:
        if not rows:
            return ["Import a CSV or PDF to begin."]
        width = max((len(row) for row in rows), default=0)
        padded = self._rectangular(rows)
        suggestions: list[str] = []
        if any(cell != cell.strip() for row in padded for cell in row):
            suggestions.append("Trim extra whitespace")
        if any(not any(cell.strip() for cell in row) for row in padded):
            suggestions.append("Remove empty rows")
        body = [tuple(cell.casefold().strip() for cell in row) for row in padded[1:]]
        if len(body) != len(set(body)):
            suggestions.append("Remove duplicate records")
        if width and any(not cell.strip() for cell in padded[0]):
            suggestions.append("Repair missing column names")
        if not suggestions:
            suggestions.append("The table looks clean — generate a field map")
        return suggestions

    def execute(self, command: str, rows: list[list[str]]) -> AssistantResult:
        command = command.strip().casefold()
        if not command:
            return AssistantResult(rows, "Try “clean this table” or “remove duplicates”.")
        if not rows:
            return AssistantResult(rows, "Import data first, then I can clean or organize it.")

        if any(word in command for word in ("clean", "fix everything", "auto")):
            cleaned = self.auto_clean(rows)
            return AssistantResult(cleaned, self._summary(rows, cleaned, "Cleaned the table"), cleaned != rows)
        if "trim" in command or "whitespace" in command:
            updated = [[cell.strip() for cell in row] for row in self._rectangular(rows)]
            return AssistantResult(updated, self._summary(rows, updated, "Trimmed whitespace"), updated != rows)
        if "empty" in command or "blank row" in command:
            updated = [row for row in self._rectangular(rows) if any(cell.strip() for cell in row)]
            return AssistantResult(updated, self._summary(rows, updated, "Removed empty rows"), updated != rows)
        if "duplicate" in command or "dedupe" in command:
            updated = self._deduplicate(rows)
            return AssistantResult(updated, self._summary(rows, updated, "Removed duplicate records"), updated != rows)
        if "header" in command or "column name" in command:
            updated = self._repair_headers(rows)
            return AssistantResult(updated, "Standardized the column names.", updated != rows)
        if "sort" in command:
            updated, label = self._sort(command, rows)
            return AssistantResult(updated, label, updated != rows)
        if any(word in command for word in ("map", "field", "detect", "understand", "analyze")):
            mapping = self.map_fields(rows[0])
            text = ", ".join(f"{header} → {role}" for header, role in mapping.items())
            return AssistantResult(rows, f"Suggested field map: {text}")

        return AssistantResult(
            rows,
            "I can clean the table, trim whitespace, remove empty rows or duplicates, "
            "repair headers, sort by a column, and map fields.",
        )

    def auto_clean(self, rows: list[list[str]]) -> list[list[str]]:
        updated = [[cell.strip() for cell in row] for row in self._rectangular(rows)]
        updated = [row for row in updated if any(row)]
        updated = self._deduplicate(updated)
        return self._repair_headers(updated)

    def map_fields(self, headers: Iterable[str]) -> dict[str, str]:
        mapping: dict[str, str] = {}
        for header in headers:
            normalized = re.sub(r"[^a-z0-9]+", " ", header.casefold()).strip()
            role = "General text"
            for candidate, keywords in self._ROLE_PATTERNS.items():
                if any(re.search(rf"\b{re.escape(keyword)}\b", normalized) for keyword in keywords):
                    role = candidate
                    break
            mapping[header or "Unnamed field"] = role
        return mapping

    @staticmethod
    def _rectangular(rows: list[list[str]]) -> list[list[str]]:
        width = max((len(row) for row in rows), default=0)
        return [[str(cell) for cell in row] + [""] * (width - len(row)) for row in rows]

    def _repair_headers(self, rows: list[list[str]]) -> list[list[str]]:
        updated = self._rectangular(rows)
        if not updated:
            return updated
        seen: dict[str, int] = {}
        headers: list[str] = []
        for index, value in enumerate(updated[0], 1):
            base = re.sub(r"\s+", " ", value.strip()).strip("_- ") or f"Column {index}"
            base = base[:1].upper() + base[1:]
            key = base.casefold()
            seen[key] = seen.get(key, 0) + 1
            headers.append(base if seen[key] == 1 else f"{base} {seen[key]}")
        updated[0] = headers
        return updated

    def _deduplicate(self, rows: list[list[str]]) -> list[list[str]]:
        rows = self._rectangular(rows)
        if not rows:
            return rows
        seen: set[tuple[str, ...]] = set()
        result = [rows[0]]
        for row in rows[1:]:
            key = tuple(cell.casefold().strip() for cell in row)
            if key not in seen:
                seen.add(key)
                result.append(row)
        return result

    def _sort(self, command: str, rows: list[list[str]]) -> tuple[list[list[str]], str]:
        rows = self._rectangular(rows)
        headers = rows[0]
        chosen = next((i for i, header in enumerate(headers) if header.casefold() in command), None)
        if chosen is None:
            match = re.search(r"column\s+(\d+)", command)
            if match:
                chosen = max(0, min(len(headers) - 1, int(match.group(1)) - 1))
        if chosen is None:
            return rows, "Name a column to sort by, for example “sort by Email”."
        reverse = any(word in command for word in ("descending", "reverse", "highest", "z to a"))
        body = sorted(rows[1:], key=lambda row: row[chosen].casefold(), reverse=reverse)
        return [headers, *body], f"Sorted by {headers[chosen]}{' descending' if reverse else ''}."

    @staticmethod
    def _summary(before: list[list[str]], after: list[list[str]], action: str) -> str:
        delta = max(0, len(before) - len(after))
        suffix = f" and removed {delta} row{'s' if delta != 1 else ''}" if delta else ""
        return f"{action}{suffix}."
