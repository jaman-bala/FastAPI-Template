import asyncio
import secrets

from pwdlib import PasswordHash
from pwdlib.exceptions import HashVerificationError, UnknownHashError
from pwdlib.hashers.argon2 import Argon2Hasher

MAX_CONCURRENT_HASHES = 4


class Argon2PasswordHasher:
    def __init__(self) -> None:
        self._hash = PasswordHash((Argon2Hasher(),))
        self._semaphore = asyncio.Semaphore(MAX_CONCURRENT_HASHES)
        self._dummy_hash = self._hash.hash(secrets.token_urlsafe(32))

    async def hash(self, password: str) -> str:
        async with self._semaphore:
            return await asyncio.to_thread(self._hash.hash, password)

    async def verify(self, password: str, hashed: str | None) -> bool:
        async with self._semaphore:
            if hashed is None:
                await asyncio.to_thread(self._hash.verify, password, self._dummy_hash)
                return False
            try:
                return await asyncio.to_thread(self._hash.verify, password, hashed)
            except UnknownHashError, HashVerificationError:
                return False
