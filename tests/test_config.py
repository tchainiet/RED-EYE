import pytest

from config import ConfigError, load_config

BASE = {"DISCORD_TOKEN": "tok-abc", "DISCORD_GUILD_ID": "123"}


def test_minimal_config_loads_with_defaults():
    c = load_config(dict(BASE))
    assert c.discord_guild_id == 123 and c.id_photo_grace_hours == 24
    assert not c.google_enabled and "tok-abc" in c.secrets()


def test_missing_token_or_guild_fails_clearly():
    with pytest.raises(ConfigError):
        load_config({"DISCORD_GUILD_ID": "1"})
    with pytest.raises(ConfigError):
        load_config({"DISCORD_TOKEN": "x"})


def test_non_numeric_ids_rejected():
    with pytest.raises(ConfigError):
        load_config({**BASE, "ADMIN_ROLE_ID": "abc"})
    with pytest.raises(ConfigError):
        load_config({**BASE, "ID_PHOTO_GRACE_HOURS": "-1"})


def test_google_enabled_needs_credentials_and_folder():
    c = load_config({**BASE, "GOOGLE_SERVICE_ACCOUNT_JSON": "{}", "GOOGLE_DRIVE_FOLDER_ID": "f"})
    assert c.google_enabled
