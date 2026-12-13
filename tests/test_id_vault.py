import os

import pytest
from cryptography.fernet import Fernet

from integrations.id_vault import IdVault, VaultError, load_or_create_key


def test_roundtrip_and_file_is_encrypted_on_disk(tmp_path):
    vault = IdVault(tmp_path, Fernet.generate_key())
    name = vault.save("APP-ABC12345", b"\xff\xd8\xff secret id photo bytes")
    assert b"secret id photo" not in (tmp_path / name).read_bytes()
    assert vault.load(name) == b"\xff\xd8\xff secret id photo bytes"


def test_wrong_key_cannot_read(tmp_path):
    name = IdVault(tmp_path, Fernet.generate_key()).save("APP-ABC12345", b"data")
    with pytest.raises(VaultError):
        IdVault(tmp_path, Fernet.generate_key()).load(name)


def test_delete_is_idempotent_and_path_traversal_blocked(tmp_path):
    vault = IdVault(tmp_path, Fernet.generate_key())
    name = vault.save("APP-ABC12345", b"data")
    assert vault.delete(name) and vault.delete(name)
    with pytest.raises(VaultError):
        vault.load(name)
    for bad in ("../etc/passwd", "a/b.enc", "", "x" * 200):
        with pytest.raises(VaultError):
            vault.load(bad)
    with pytest.raises(VaultError):
        vault.save("../../evil", b"x")


def test_key_from_env_file_and_generation(tmp_path):
    env_key = Fernet.generate_key().decode()
    assert load_or_create_key(env_key, tmp_path / "k") == (env_key.encode(), False)
    key, generated = load_or_create_key(None, tmp_path / "k")
    assert generated and (tmp_path / "k").exists()
    assert oct(os.stat(tmp_path / "k").st_mode)[-3:] == "600"
    assert load_or_create_key(None, tmp_path / "k")[0] == key  # stable across restarts
    with pytest.raises(VaultError):
        load_or_create_key("not-a-key", tmp_path / "k2")
