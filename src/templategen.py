"""Optional template rendering and LaTeX compilation helpers."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape


class TexTemplateRenderer:
    def __init__(self, template_path):
        self.template_path = Path(template_path)

    def render(self, context: dict, output_path: str):
        if not self.template_path.is_file():
            raise FileNotFoundError(f"Template not found: {self.template_path}")
        environment = Environment(
            loader=FileSystemLoader(str(self.template_path.parent)),
            undefined=StrictUndefined,
            autoescape=select_autoescape(("html", "xml")),
            keep_trailing_newline=True,
        )
        template = environment.get_template(self.template_path.name)
        destination = Path(output_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(template.render(context), encoding="utf-8")
        return str(destination)


class LatexCompiler:
    def compile(self, tex_path):
        source = Path(tex_path).resolve()
        if not source.is_file():
            raise FileNotFoundError(f"LaTeX file not found: {source}")
        executable = shutil.which("pdflatex")
        if not executable:
            raise RuntimeError("pdflatex is not installed or is not available on PATH.")
        result = subprocess.run(
            [executable, "-interaction=nonstopmode", "-halt-on-error", source.name],
            cwd=source.parent,
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode:
            details = (result.stdout or result.stderr)[-4000:]
            raise RuntimeError(f"LaTeX compilation failed:\n{details}")
        output = source.with_suffix(".pdf")
        if not output.exists():
            raise RuntimeError("pdflatex finished without creating a PDF.")
        return str(output)
