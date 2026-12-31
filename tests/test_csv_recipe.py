"""Follow docs/recipes/csv-to-dashboard.md from top to bottom, so its steps can't drift from the CLI (gh-811).

``test_recipe_doctests.py`` runs each marked block in a fresh directory. This
recipe's steps build on each other, and one of them is an edit to tycoon.yml,
so it needs its own runner.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import duckdb
import pytest
import yaml

RECIPE = Path(__file__).resolve().parent.parent / "docs" / "recipes" / "csv-to-dashboard.md"

# These start a server until Ctrl-C, or delete the project.
_SECTIONS_NOT_RUN = {"6. Open the dashboard", "Tear down"}


def _blocks() -> list[tuple[str, str]]:
    """(language, body) of the recipe's bash and sources YAML blocks, in order."""
    blocks = []
    for section in RECIPE.read_text().split("\n## ")[1:]:
        title, _, body = section.partition("\n")
        if title in _SECTIONS_NOT_RUN:
            continue
        for language, block in re.findall(r"^```(bash|yaml)\n(.*?)^```", body, flags=re.M | re.S):
            if language == "bash" or block.startswith("sources:"):
                blocks.append((language, block))
    return blocks


@pytest.mark.subprocess_e2e
def test_following_the_recipe_builds_the_mart_and_the_dashboards(tmp_path: Path) -> None:
    assert shutil.which("tycoon"), "run through `uv run pytest` so the tycoon command is on PATH"
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    (downloads / "orders.csv").write_text(
        "order_id,customer_id,order_total,order_date\n1,7,19.5,2026-01-02\n2,8,5,2026-01-03\n"
    )
    (downloads / "customers.csv").write_text("customer_id,customer_name\n7,Ann\n8,Bob\n")
    env = {**os.environ, "HOME": str(tmp_path), "TYCOON_INIT_NO_VENV": "1", "COLUMNS": "200"}
    project = tmp_path / "analytics-demo"

    for language, block in _blocks():
        if language == "yaml":
            config = yaml.safe_load((project / "tycoon.yml").read_text())
            (project / "tycoon.yml").write_text(yaml.safe_dump({**config, **yaml.safe_load(block)}, sort_keys=False))
            continue
        result = subprocess.run(
            ["bash", "-e", "-o", "pipefail", "-c", block],
            cwd=project if project.exists() else tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        assert result.returncode == 0, f"{block}\n--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"

    with duckdb.connect(str(project / "data" / "files_warehouse.duckdb"), read_only=True) as con:
        assert con.execute("SELECT order_id, customer_name FROM fct_orders ORDER BY 1").fetchall() == [
            (1, "Ann"),
            (2, "Bob"),
        ]
    staging = {path.name for path in (project / "dbt_project" / "models" / "staging" / "files").iterdir()}
    listed = set(re.findall(r"[├└]── (\S+)", RECIPE.read_text()))
    assert staging == listed
    dashboards = {path.name for path in (project / "rill" / "dashboards").glob("stg_*.yaml")}
    assert dashboards == {"stg_files__orders.yaml", "stg_files__customers.yaml"}
