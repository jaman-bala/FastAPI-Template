from collections.abc import Mapping
from types import MappingProxyType

from app.domain.enums import Permission, UserRole

ROLE_PERMISSIONS: Mapping[UserRole, frozenset[Permission]] = MappingProxyType(
    {
        UserRole.USER: frozenset(),
        UserRole.ADMIN: frozenset(
            {Permission.USERS_VIEW, Permission.USERS_CREATE, Permission.USERS_EDIT}
        ),
        UserRole.SUPERUSER: frozenset(Permission),
    }
)


def get_permissions_by_role(role: UserRole) -> frozenset[Permission]:
    return ROLE_PERMISSIONS[role]
