from enum import StrEnum


class UserRole(StrEnum):
    SUPERUSER = "superuser"
    ADMIN = "admin"
    USER = "user"


class Permission(StrEnum):
    USERS_VIEW = "users:view"
    USERS_CREATE = "users:create"
    USERS_EDIT = "users:edit"
    USERS_MANAGE_ROLES = "users:manage_roles"
