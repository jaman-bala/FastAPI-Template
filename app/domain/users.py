from sqlalchemy import CheckConstraint, Enum, String, true
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.base import Base
from app.domain.enums import UserRole


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("phone IS NOT NULL OR email IS NOT NULL", name="login_present"),
    )

    first_name: Mapped[str | None] = mapped_column(String(100))
    last_name: Mapped[str | None] = mapped_column(String(100))
    middle_name: Mapped[str | None] = mapped_column(String(100))

    email: Mapped[str | None] = mapped_column(String(320), unique=True)
    # E.164: "+" и до 15 цифр
    phone: Mapped[str | None] = mapped_column(String(16), unique=True)
    hashed_password: Mapped[str] = mapped_column(String(255))

    photo: Mapped[str | None] = mapped_column(String(255))
    role: Mapped[UserRole] = mapped_column(
        Enum(
            UserRole,
            native_enum=False,
            create_constraint=True,
            name="user_role",
            length=20,
            # В БД хранится значение ("user"), а не имя члена ("USER")
            values_callable=lambda enum: [member.value for member in enum],
        ),
        server_default=UserRole.USER.value,
    )
    is_active: Mapped[bool] = mapped_column(server_default=true())
