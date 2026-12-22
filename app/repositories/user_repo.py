from types import MappingProxyType

from sqlalchemy import select

from app.domain.exceptions import EmailAlreadyExistsError, PhoneAlreadyExistsError
from app.domain.login import is_email_login
from app.domain.users import User
from app.repositories.base import BaseRepository


class SqlUserRepository(BaseRepository[User]):
    model = User
    unique_errors = MappingProxyType(
        {"uq_users_phone": PhoneAlreadyExistsError, "uq_users_email": EmailAlreadyExistsError}
    )

    async def get_by_phone(self, phone: str) -> User | None:
        return await self.session.scalar(select(User).where(User.phone == phone))

    async def get_by_login(self, login: str) -> User | None:
        column = User.email if is_email_login(login) else User.phone
        return await self.session.scalar(select(User).where(column == login))
