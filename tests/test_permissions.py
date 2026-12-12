from types import SimpleNamespace as NS

from security.permissions import is_admin


def member(role_ids=(), administrator=False):
    return NS(roles=[NS(id=i) for i in role_ids], guild_permissions=NS(administrator=administrator))


def test_admin_role_grants_access():
    assert is_admin(member([5, 99]), 99)


def test_regular_member_denied():
    assert not is_admin(member([5]), 99)


def test_discord_administrator_permission_allowed_even_without_role():
    assert is_admin(member([], administrator=True), None)


def test_no_role_configured_denies_non_admins():
    assert not is_admin(member([99]), None)


def test_none_user_denied():
    assert not is_admin(None, 99)
