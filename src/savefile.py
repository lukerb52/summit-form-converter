"""Portable .summitfc project archive support."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import zipfile


class ProjectFile:
    def __init__(self, pdf_path=None, template_path=None, csv_path=None, tables=None, state=None):
        self.pdf_path = pdf_path
        self.template_path = template_path
        self.csv_path = csv_path
        self.tables = tables or []
        self.state = state or {}
        self._extract_dir = None

    def save(self, file_path):
        assets = {
            "pdf_name": self._name(self.pdf_path),
            "template_name": self._name(self.template_path),
            "csv_name": self._name(self.csv_path),
            "tables": [Path(item).name for item in self.tables if item],
            "state": self.state,
            "format_version": 2,
        }
        destination = Path(file_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            # Same-filesystem staging makes replacement atomic; a full disk or
            # invalid asset must never truncate the last good project archive.
            with tempfile.NamedTemporaryFile(dir=destination.parent, prefix='.summit-save-', delete=False) as stream:
                temporary = Path(stream.name)
            with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("metadata.json", json.dumps(assets, indent=2))
                self._add(archive, self.pdf_path, "input")
                self._add(archive, self.template_path, "template")
                self._add(archive, self.csv_path, "csv")
                for table in self.tables:
                    self._add(archive, table, "tables")
            with temporary.open('rb') as stream:
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    @classmethod
    def load(cls, file_path, extract_dir=None):
        source = Path(file_path)
        if not source.is_file():
            raise FileNotFoundError(f"Project not found: {source}")
        target = Path(extract_dir or tempfile.mkdtemp(prefix="summitfc_"))
        target.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(source, "r") as archive:
            cls._safe_extract(archive, target)
        metadata_file = target / "metadata.json"
        if not metadata_file.exists():
            raise ValueError("This is not a valid Summit Form Converter project.")
        metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
        project = cls(
            pdf_path=cls._asset(target, "input", metadata.get("pdf_name")),
            template_path=cls._asset(target, "template", metadata.get("template_name")),
            csv_path=cls._asset(target, "csv", metadata.get("csv_name")),
            tables=[str(target / "tables" / Path(name).name) for name in metadata.get("tables", [])],
            state=metadata.get("state", {}),
        )
        project._extract_dir = str(target)
        return project

    @staticmethod
    def _name(path):
        return Path(path).name if path else None

    @staticmethod
    def _add(archive, path, folder):
        if path and Path(path).is_file():
            archive.write(path, f"{folder}/{Path(path).name}")

    @staticmethod
    def _asset(root, folder, name):
        if not name:
            return None
        candidate = root / folder / Path(name).name
        return str(candidate) if candidate.exists() else None

    @staticmethod
    def _safe_extract(archive, target):
        root = target.resolve()
        for member in archive.infolist():
            destination = (target / member.filename).resolve()
            if root != destination and root not in destination.parents:
                raise ValueError("Unsafe path in project archive.")
        archive.extractall(target)

