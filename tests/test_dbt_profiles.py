"""Tests for tycoon.dbt_profiles — central dbt profile resolver."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tycoon.dbt_profiles import (
    ProfileOverrides,
    attached_motherduck_locations,
    discover_profiles,
    extract_dbt_warehouse_target,
    motherduck_locations_without_token,
    redact_secrets,
    resolve_profile,
)


def _write_dbt_project(dir_: Path, profile_name: str = "p") -> None:
    dir_.mkdir(parents=True, exist_ok=True)
    (dir_ / "dbt_project.yml").write_text(yaml.dump({"name": "p", "profile": profile_name, "version": "1"}))


def _write_profiles(
    dir_: Path,
    profile_name: str = "p",
    target: str = "dev",
    type_: str = "duckdb",
    path: str = "warehouse.duckdb",
) -> None:
    dir_.mkdir(parents=True, exist_ok=True)
    (dir_ / "profiles.yml").write_text(
        yaml.dump(
            {
                profile_name: {
                    "target": target,
                    "outputs": {target: {"type": type_, "path": path}},
                }
            }
        )
    )


class TestResolveProfile:
    def test_co_located_profiles_yml_wins_over_home(self, tmp_path):
        """Default search prefers <dbt_project>/profiles.yml over ~/.dbt."""
        dbt = tmp_path / "dbt"
        _write_dbt_project(dbt)
        _write_profiles(dbt)

        r = resolve_profile(project_root=tmp_path, dbt_project_dir=dbt)
        assert r is not None
        assert r.profiles_yml == dbt / "profiles.yml"
        assert r.profile == "p"
        assert r.target == "dev"
        assert r.warehouse is not None
        assert r.warehouse.adapter_type == "duckdb"
        assert r.source.startswith("<dbt_project_dir>")

    def test_cli_profiles_dir_override_wins(self, tmp_path):
        """``ProfileOverrides.profiles_dir`` short-circuits everything."""
        dbt = tmp_path / "dbt"
        _write_dbt_project(dbt)
        _write_profiles(dbt, type_="duckdb", path="local.duckdb")

        external = tmp_path / "external"
        _write_profiles(external, type_="snowflake")
        # External profile uses 'snowflake' type — give it the right shape.
        external_yml = yaml.safe_load((external / "profiles.yml").read_text())
        external_yml["p"]["outputs"]["dev"] = {
            "type": "snowflake",
            "account": "acct123",
            "database": "DB",
            "schema": "PUBLIC",
            "warehouse": "WH",
            "role": "R",
        }
        (external / "profiles.yml").write_text(yaml.dump(external_yml))

        r = resolve_profile(
            project_root=tmp_path,
            dbt_project_dir=dbt,
            overrides=ProfileOverrides(profiles_dir=external),
        )
        assert r is not None
        assert r.profiles_yml == external / "profiles.yml"
        assert r.warehouse is not None
        assert r.warehouse.adapter_type == "snowflake"
        assert r.warehouse.identifier == "acct123"
        assert r.source == "CLI --profiles-dir"

    def test_tycoon_yml_dbt_profiles_dir_beats_dbt_project(self, tmp_path):
        """``project_dbt_profiles_dir`` (i.e. tycoon.yml) wins over the
        co-located ``profiles.yml`` when no CLI override is supplied."""
        dbt = tmp_path / "dbt"
        _write_dbt_project(dbt)
        _write_profiles(dbt)  # co-located DuckDB profile

        elsewhere = tmp_path / "elsewhere"
        _write_profiles(elsewhere, type_="duckdb", path="other.duckdb")

        r = resolve_profile(
            project_root=tmp_path,
            dbt_project_dir=dbt,
            project_dbt_profiles_dir=str(elsewhere),
        )
        assert r is not None
        assert r.profiles_yml == elsewhere / "profiles.yml"
        assert r.source.startswith("tycoon.yml")

    def test_env_var_dbt_profiles_dir_used_when_no_other(self, tmp_path, monkeypatch):
        """``$DBT_PROFILES_DIR`` is honored after the co-located file."""
        dbt = tmp_path / "dbt"
        _write_dbt_project(dbt)
        # No co-located profiles.yml — only an env-pointed one.
        env_dir = tmp_path / "env"
        _write_profiles(env_dir)

        monkeypatch.setenv("DBT_PROFILES_DIR", str(env_dir))
        # And make sure ~/.dbt isn't accidentally read.
        monkeypatch.setenv("HOME", str(tmp_path / "home"))

        r = resolve_profile(project_root=tmp_path, dbt_project_dir=dbt)
        assert r is not None
        assert r.profiles_yml == env_dir / "profiles.yml"
        assert r.source == "$DBT_PROFILES_DIR"

    def test_returns_none_when_no_profiles_yml_anywhere(self, tmp_path, monkeypatch):
        dbt = tmp_path / "dbt"
        _write_dbt_project(dbt)  # dbt_project.yml only
        monkeypatch.delenv("DBT_PROFILES_DIR", raising=False)
        monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))

        r = resolve_profile(project_root=tmp_path, dbt_project_dir=dbt)
        assert r is None

    def test_profile_override_picks_named_profile(self, tmp_path):
        """``ProfileOverrides.profile`` ignores dbt_project.yml's `profile:`."""
        dbt = tmp_path / "dbt"
        _write_dbt_project(dbt, profile_name="primary")
        # profiles.yml carries two profiles; default would be 'primary'.
        (dbt / "profiles.yml").write_text(
            yaml.dump(
                {
                    "primary": {
                        "target": "dev",
                        "outputs": {"dev": {"type": "duckdb", "path": "p.duckdb"}},
                    },
                    "secondary": {
                        "target": "dev",
                        "outputs": {"dev": {"type": "duckdb", "path": "s.duckdb"}},
                    },
                }
            )
        )
        r = resolve_profile(
            project_root=tmp_path,
            dbt_project_dir=dbt,
            overrides=ProfileOverrides(profile="secondary"),
        )
        assert r is not None
        assert r.profile == "secondary"
        assert r.warehouse is not None
        assert r.warehouse.identifier.endswith("s.duckdb")

    def test_target_override_picks_named_target(self, tmp_path):
        dbt = tmp_path / "dbt"
        _write_dbt_project(dbt)
        (dbt / "profiles.yml").write_text(
            yaml.dump(
                {
                    "p": {
                        "target": "dev",
                        "outputs": {
                            "dev": {"type": "duckdb", "path": "dev.duckdb"},
                            "prod": {"type": "duckdb", "path": "prod.duckdb"},
                        },
                    }
                }
            )
        )
        r = resolve_profile(
            project_root=tmp_path,
            dbt_project_dir=dbt,
            overrides=ProfileOverrides(target="prod"),
        )
        assert r is not None
        assert r.target == "prod"
        assert r.warehouse is not None
        assert r.warehouse.identifier.endswith("prod.duckdb")


class TestDiscoverProfiles:
    def test_lists_all_profiles_with_targets_and_adapters(self, tmp_path):
        f = tmp_path / "profiles.yml"
        f.write_text(
            yaml.dump(
                {
                    "alpha": {
                        "target": "dev",
                        "outputs": {
                            "dev": {"type": "duckdb", "path": "a.duckdb"},
                            "prod": {"type": "duckdb", "path": "ap.duckdb"},
                        },
                    },
                    "beta": {
                        "target": "ci",
                        "outputs": {
                            "ci": {
                                "type": "snowflake",
                                "account": "x",
                                "database": "D",
                                "schema": "S",
                                "warehouse": "W",
                                "role": "R",
                            }
                        },
                    },
                    "config": {"send_anonymous_usage_stats": False},
                }
            )
        )
        out = discover_profiles(f)
        names = sorted(p.name for p in out)
        assert names == ["alpha", "beta"]  # 'config' is filtered

        alpha = next(p for p in out if p.name == "alpha")
        assert sorted(alpha.targets) == ["dev", "prod"]
        assert alpha.default_target == "dev"
        assert alpha.adapter_types == {"dev": "duckdb", "prod": "duckdb"}

        beta = next(p for p in out if p.name == "beta")
        assert beta.adapter_types == {"ci": "snowflake"}


class TestExtractDbtWarehouseTargetCompat:
    """Backwards-compat for callers in init.py / register.py."""

    def test_returns_duckdb_target(self, tmp_path):
        dbt = tmp_path / "dbt"
        _write_dbt_project(dbt)
        _write_profiles(dbt)

        target = extract_dbt_warehouse_target(dbt)
        assert target is not None
        assert target.adapter_type == "duckdb"
        assert target.identifier.endswith("warehouse.duckdb")

    def test_returns_none_when_unresolvable(self, tmp_path):
        dbt = tmp_path / "dbt"
        _write_dbt_project(dbt)
        # No profiles.yml anywhere.
        import os

        old = os.environ.pop("DBT_PROFILES_DIR", None)
        try:
            assert extract_dbt_warehouse_target(dbt) is None
        finally:
            if old is not None:
                os.environ["DBT_PROFILES_DIR"] = old


class TestRedactSecrets:
    def test_redacts_known_secret_keys(self):
        body = {
            "type": "snowflake",
            "account": "acct",
            "user": "u",
            "password": "p4ssw0rd",
            "private_key": "-----BEGIN----",
            "warehouse": "wh",
        }
        out = redact_secrets(body)
        assert out["password"] == "***redacted***"
        assert out["private_key"] == "***redacted***"
        assert out["account"] == "acct"
        assert out["user"] == "u"

    def test_recurses_into_nested_dicts(self):
        body = {"outputs": {"dev": {"token": "xyz", "type": "duckdb"}}}
        out = redact_secrets(body)
        assert out["outputs"]["dev"]["token"] == "***redacted***"
        assert out["outputs"]["dev"]["type"] == "duckdb"


class TestMotherDuckLocationsWithoutToken:
    """Token sources follow dbt-duckdb 1.10: what reaches ``duckdb.connect``, and what is set before an attach."""

    MD_ATTACH = [{"path": "md:raw", "alias": "raw"}]

    @pytest.fixture(autouse=True)
    def _no_token_in_environment(self, monkeypatch):
        monkeypatch.delenv("MOTHERDUCK_TOKEN", raising=False)
        monkeypatch.delenv("motherduck_token", raising=False)

    def test_local_target_opens_no_motherduck_database(self):
        target = {"type": "duckdb", "path": "../data/warehouse.duckdb", "attach": [{"path": "raw.duckdb"}]}
        assert motherduck_locations_without_token(target) == []

    @pytest.mark.parametrize("path", ["md:warehouse", "motherduck:warehouse", "MD:warehouse"])
    def test_motherduck_path(self, path):
        assert motherduck_locations_without_token({"type": "duckdb", "path": path}) == [path]

    def test_motherduck_attach_on_a_local_path(self):
        target = {
            "type": "duckdb",
            "path": "../data/marketing_dev.duckdb",
            "attach": [
                {"path": "md:marketing_dlt_prod", "alias": "dlt_source"},
                {"path": "local_raw.duckdb", "alias": "raw"},
                {"path": "md:_share/raw_estuary/abc", "alias": "raw_estuary"},
            ],
        }
        assert motherduck_locations_without_token(target) == ["md:marketing_dlt_prod", "md:_share/raw_estuary/abc"]

    @pytest.mark.parametrize("name", ["MOTHERDUCK_TOKEN", "motherduck_token"])
    @pytest.mark.parametrize("path", ["md:warehouse", "local.duckdb"])
    def test_token_in_the_environment(self, monkeypatch, name, path):
        monkeypatch.setenv(name, "env-token")
        assert motherduck_locations_without_token({"path": path, "attach": self.MD_ATTACH}) == []

    # A MotherDuck path: only a token present when duckdb.connect runs counts.

    @pytest.mark.parametrize("key", ["motherduck_token", "token", "MOTHERDUCK_TOKEN", "TOKEN"])
    def test_md_path_with_token_in_plugin_config(self, key):
        target = {"path": "md:warehouse", "plugins": [{"module": "motherduck", "config": {key: "abc"}}]}
        assert motherduck_locations_without_token(target) == []

    @pytest.mark.parametrize("key", ["motherduck_token", "MOTHERDUCK_TOKEN"])
    def test_md_path_with_token_in_config_options(self, key):
        assert motherduck_locations_without_token({"path": "md:warehouse", "config_options": {key: "abc"}}) == []

    def test_md_path_with_token_in_its_query(self):
        target = {"path": "md:warehouse?motherduck_token=abc", "attach": self.MD_ATTACH}
        assert motherduck_locations_without_token(target) == []

    @pytest.mark.parametrize("key", ["motherduck_token", "token", "MOTHERDUCK_TOKEN", "TOKEN"])
    def test_md_path_with_token_in_settings(self, key):
        # dbt-duckdb seeds the motherduck plugin's config from settings and passes it to duckdb.connect.
        assert motherduck_locations_without_token({"path": "md:warehouse", "settings": {key: "abc"}}) == []

    def test_md_path_with_settings_token_and_an_md_attach_is_refused(self):
        # With a MotherDuck attachment, dbt-duckdb applies settings only after connecting.
        target = {"path": "md:warehouse", "attach": self.MD_ATTACH, "settings": {"token": "abc"}}
        assert motherduck_locations_without_token(target) == ["md:warehouse", "md:raw"]

    def test_md_path_with_token_only_in_an_attach_query_is_refused(self):
        target = {"path": "md:warehouse", "attach": [{"path": "md:raw?motherduck_token=abc"}]}
        assert motherduck_locations_without_token(target) == ["md:warehouse", "md:raw?motherduck_token=abc"]

    def test_md_path_with_plugin_token_and_an_md_attach_is_refused(self):
        # With a MotherDuck attach, dbt-duckdb applies the plugin config after connecting.
        target = {
            "path": "md:warehouse",
            "attach": self.MD_ATTACH,
            "plugins": [{"module": "motherduck", "config": {"token": "abc"}}],
        }
        assert motherduck_locations_without_token(target) == ["md:warehouse", "md:raw"]

    def test_plugin_config_of_another_module_is_not_a_token(self):
        target = {"path": "md:warehouse", "plugins": [{"module": "gsheet", "config": {"token": "abc"}}]}
        assert motherduck_locations_without_token(target) == ["md:warehouse"]

    def test_a_later_unaliased_motherduck_plugin_replaces_an_earlier_one(self):
        # dbt-duckdb keys plugins by alias or module name, so the bare second entry wins.
        target = {
            "path": "md:warehouse",
            "plugins": [{"module": "motherduck", "config": {"token": "abc"}}, {"module": "motherduck"}],
        }
        assert motherduck_locations_without_token(target) == ["md:warehouse"]

    def test_aliased_motherduck_plugins_are_all_applied(self):
        target = {
            "path": "md:warehouse",
            "plugins": [{"module": "motherduck", "config": {"token": "abc"}}, {"module": "motherduck", "alias": "md2"}],
        }
        assert motherduck_locations_without_token(target) == []

    def test_motherduck_plugin_by_full_module_path(self):
        # No entry's module is exactly "motherduck", so dbt-duckdb appends a bare one with the same key.
        target = {
            "path": "md:warehouse",
            "plugins": [{"module": "dbt.adapters.duckdb.plugins.motherduck", "config": {"token": "abc"}}],
        }
        assert motherduck_locations_without_token(target) == ["md:warehouse"]

    @pytest.mark.parametrize(
        ("config", "counted"),
        [
            ({"motherduck_token": "abc", "TOKEN": ""}, False),
            ({"motherduck_token": "", "TOKEN": "abc"}, True),
            ({"token": "abc", "MOTHERDUCK_TOKEN": "  "}, False),
        ],
    )
    def test_the_last_spelling_present_is_the_token(self, config, counted):
        target = {"path": "md:warehouse", "plugins": [{"module": "motherduck", "config": config}]}
        assert (motherduck_locations_without_token(target) == []) is counted

    def test_plugin_config_overrides_a_settings_token(self):
        target = {
            "path": "md:warehouse",
            "settings": {"token": "abc"},
            "plugins": [{"module": "motherduck", "config": {"token": ""}}],
        }
        assert motherduck_locations_without_token(target) == ["md:warehouse"]

    # A local path: dbt-duckdb sets a token before attaching from several places.

    @pytest.mark.parametrize("key", ["motherduck_token", "token", "MOTHERDUCK_TOKEN", "TOKEN"])
    def test_md_attach_with_token_in_settings(self, key):
        target = {"path": "local.duckdb", "attach": self.MD_ATTACH, "settings": {key: "abc"}}
        assert motherduck_locations_without_token(target) == []

    @pytest.mark.parametrize("key", ["motherduck_token", "token", "MOTHERDUCK_TOKEN", "TOKEN"])
    def test_md_attach_with_token_in_plugin_config(self, key):
        target = {
            "path": "local.duckdb",
            "attach": self.MD_ATTACH,
            "plugins": [{"module": "motherduck", "config": {key: "abc"}}],
        }
        assert motherduck_locations_without_token(target) == []

    @pytest.mark.parametrize("query", ["motherduck_token=abc", "token=abc", "TOKEN=abc"])
    def test_md_attach_with_token_in_any_attach_query(self, query):
        target = {"path": "local.duckdb", "attach": [{"path": "md:raw"}, {"path": f"md:other?{query}"}]}
        assert motherduck_locations_without_token(target) == []

    def test_md_attach_with_token_in_config_options(self):
        target = {"path": "local.duckdb", "attach": self.MD_ATTACH, "config_options": {"motherduck_token": "abc"}}
        assert motherduck_locations_without_token(target) == []

    @pytest.mark.parametrize("value", ["", "   ", None])
    def test_empty_profile_token_is_not_a_token(self, value):
        target = {"path": "local.duckdb", "attach": self.MD_ATTACH, "settings": {"token": value}}
        assert motherduck_locations_without_token(target) == ["md:raw"]

    # #554: dbt renders only Jinja, so a ${VAR} in the profile reaches DuckDB as literal text.

    @pytest.mark.parametrize("value", ["${MOTHERDUCK_TOKEN}", "${MD:-}", "prefix-${MD}"])
    def test_unexpanded_reference_in_settings_or_plugin_config_is_not_a_token(self, value):
        settings = {"path": "local.duckdb", "attach": self.MD_ATTACH, "settings": {"token": value}}
        plugin = {"path": "md:warehouse", "plugins": [{"module": "motherduck", "config": {"token": value}}]}
        assert motherduck_locations_without_token(settings) == ["md:raw"]
        assert motherduck_locations_without_token(plugin) == ["md:warehouse"]

    def test_unexpanded_reference_in_config_options_is_not_a_token(self):
        target = {"path": "md:warehouse", "config_options": {"motherduck_token": "${MOTHERDUCK_TOKEN}"}}
        assert motherduck_locations_without_token(target) == ["md:warehouse"]

    def test_unexpanded_reference_in_an_attach_query_is_not_a_token(self):
        target = {"path": "local.duckdb", "attach": [{"path": "md:raw?motherduck_token=${MD_PROD_TOKEN}"}]}
        assert motherduck_locations_without_token(target) == ["md:raw?motherduck_token=${MD_PROD_TOKEN}"]

    def test_malformed_attach_is_ignored(self):
        assert motherduck_locations_without_token({"path": "local.duckdb", "attach": "md:raw"}) == []


class TestAttachedMotherDuckLocations:
    def test_lists_only_motherduck_attachments(self):
        target = {
            "path": "../data/marketing_dev.duckdb",
            "attach": [
                {"path": "md:marketing_dlt_prod", "alias": "dlt_source"},
                {"path": "local_raw.duckdb", "alias": "raw"},
                "md:_share/raw_estuary/abc",
            ],
        }
        assert attached_motherduck_locations(target) == ["md:marketing_dlt_prod", "md:_share/raw_estuary/abc"]

    @pytest.mark.parametrize("attach", [None, "md:raw", [{"alias": "no_path"}], [42]])
    def test_missing_or_malformed_attach_is_empty(self, attach):
        assert attached_motherduck_locations({"path": "local.duckdb", "attach": attach}) == []

    def test_the_target_path_is_not_an_attachment(self):
        assert attached_motherduck_locations({"path": "md:warehouse"}) == []
