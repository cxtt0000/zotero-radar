from pathlib import Path

from zotero_radar.cli import _init_config
from zotero_radar.config import ConfigError, load_config


def test_load_config_expands_environment_and_relative_storage(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_ZOTERO_ID", "42")
    monkeypatch.setenv("TEST_ZOTERO_KEY", "secret")
    path = tmp_path / "config.yaml"
    path.write_text(
        """
zotero:
  library_id: ${TEST_ZOTERO_ID}
  api_key: ${TEST_ZOTERO_KEY}
ai:
  enabled: false
email:
  enabled: false
storage:
  root: ./runtime
""",
        encoding="utf-8",
    )

    config = load_config(path)

    assert config.zotero.library_id == "42"
    assert config.zotero.api_key == "secret"
    assert config.storage.root == (tmp_path / "runtime").resolve()
    config.validate("profile")


def test_load_config_reads_local_secrets_file(tmp_path, monkeypatch):
    monkeypatch.delenv("LOCAL_ZOTERO_ID", raising=False)
    monkeypatch.delenv("LOCAL_ZOTERO_KEY", raising=False)
    (tmp_path / "secrets.env").write_text(
        "LOCAL_ZOTERO_ID=31415\nLOCAL_ZOTERO_KEY='local secret'\n",
        encoding="utf-8",
    )
    path = tmp_path / "config.yaml"
    path.write_text(
        """
zotero:
  library_id: ${LOCAL_ZOTERO_ID}
  api_key: ${LOCAL_ZOTERO_KEY}
ai: {enabled: false}
email: {enabled: false}
""",
        encoding="utf-8",
    )

    config = load_config(path)

    assert config.zotero.library_id == "31415"
    assert config.zotero.api_key == "local secret"


def test_environment_overrides_local_secrets_file(tmp_path, monkeypatch):
    monkeypatch.setenv("OVERRIDE_TEST_KEY", "from-environment")
    (tmp_path / "secrets.env").write_text(
        "OVERRIDE_TEST_KEY=from-file\n",
        encoding="utf-8",
    )
    path = tmp_path / "config.yaml"
    path.write_text(
        """
zotero: {library_id: "1", api_key: "${OVERRIDE_TEST_KEY}"}
ai: {enabled: false}
email: {enabled: false}
""",
        encoding="utf-8",
    )

    assert load_config(path).zotero.api_key == "from-environment"


def test_missing_zotero_credentials_are_reported(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("ai: {enabled: false}\nemail: {enabled: false}\n", encoding="utf-8")
    config = load_config(path)

    try:
        config.validate("profile")
    except ConfigError as error:
        assert "library_id" in str(error)
        assert "api_key" in str(error)
    else:
        raise AssertionError("expected ConfigError")


def test_default_env_expression_can_be_empty(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
zotero: {library_id: "1", api_key: "x"}
sources:
  openalex_api_key: ${NOT_DEFINED_TEST_KEY:-}
ai: {enabled: false}
email: {enabled: false, recipients: ["${NOT_DEFINED_RECIPIENT:-}"]}
""",
        encoding="utf-8",
    )
    config = load_config(path)
    assert config.sources.openalex_api_key == ""
    assert config.email.recipients == []


def test_example_config_is_valid_yaml(monkeypatch):
    monkeypatch.setenv("ZOTERO_USER_ID", "1")
    monkeypatch.setenv("ZOTERO_API_KEY", "x")
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    monkeypatch.setenv("SMTP_SENDER", "sender@example.com")
    monkeypatch.setenv("SMTP_PASSWORD", "x")
    monkeypatch.setenv("EMAIL_RECIPIENT", "reader@example.com")
    path = Path(__file__).resolve().parents[1] / "config.example.yaml"
    config = load_config(path)
    assert config.email.recipients == ["reader@example.com"]
    names = {journal.name for journal in config.sources.journals}
    assert "npj Computational Materials" in names
    assert "Nature Machine Intelligence" in names


def test_init_command_writes_packaged_template(tmp_path):
    destination = tmp_path / "config.yaml"
    _init_config(destination, force=False)
    assert destination.exists()
    assert "zotero:" in destination.read_text(encoding="utf-8")
    assert (tmp_path / "secrets.env").exists()
    assert "ZOTERO_API_KEY" in (tmp_path / "secrets.env").read_text(encoding="utf-8")


def test_init_never_overwrites_existing_secrets(tmp_path):
    destination = tmp_path / "config.yaml"
    secrets = tmp_path / "secrets.env"
    secrets.write_text("TOKEN=keep-me\n", encoding="utf-8")

    _init_config(destination, force=True)

    assert secrets.read_text(encoding="utf-8") == "TOKEN=keep-me\n"
