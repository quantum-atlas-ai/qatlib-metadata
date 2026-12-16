from pathlib import Path
import tomllib

project = "Qatlib Metadata"
copyright = "2026, Qatlib Contributors"
author = "Qatlib Contributors"
release = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text())["project"]["version"]
extensions = []
exclude_patterns = ["_build"]
html_theme = "furo"
html_static_path = ["_static"]
html_css_files = ["qatlib.css"]
html_logo = "_static/metadata-wordmark.svg"
html_title = "Qatlib Metadata"
html_theme_options = {
    "light_css_variables": {"color-brand-primary": "#08796b", "color-brand-content": "#08796b"},
    "dark_css_variables": {"color-brand-primary": "#72d3bb", "color-brand-content": "#72d3bb"},
    "source_repository": "https://github.com/quantum-atlas-ai/qatlib-metadata/",
    "source_branch": "main",
    "source_directory": "docs/",
}
