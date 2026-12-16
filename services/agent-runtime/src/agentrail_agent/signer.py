"""The agent's session key: encrypted at rest, usable only to sign x402 authorizations (ADR-039).

The key lives in an Ethereum V3 keystore (scrypt), readable only by its owner (mode 0600 is enforced). In
memory it is held by this object alone, which exposes the address and `sign_x402`, nothing that returns the
key. It is never logged, never put in an LLM prompt and never returned by a tool. The session key is a
*scoped* key: the owner's passkey installs it with on-chain limits, and can revoke it or pause the account
at any time.
"""

from __future__ import annotations

import json
import os
import secrets
import stat
from pathlib import Path

from eth_account import Account

from agentrail_shared.userop import session_signature as user_op_session_signature
from agentrail_shared.x402.payer import Authorization, session_signature


class KeystoreError(Exception):
    pass


class SessionSigner:
    __slots__ = ("__key", "address")

    def __init__(self, key: bytes) -> None:
        if len(key) != 32:  # noqa: PLR2004
            raise KeystoreError("session key must be 32 bytes")
        self.__key = key
        self.address: str = Account.from_key(key).address

    def __repr__(self) -> str:
        return f"SessionSigner({self.address})"

    def __reduce__(self) -> tuple[object, ...]:
        raise TypeError("SessionSigner cannot be pickled")

    @classmethod
    def from_keystore(cls, path: Path, password: str) -> SessionSigner:
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            raise KeystoreError(f"{path} is readable by others (mode {mode:o}); chmod 600 it")
        try:
            key = Account.decrypt(json.loads(path.read_text()), password)
        except ValueError as e:
            raise KeystoreError("cannot decrypt keystore (wrong password or corrupt file)") from e
        return cls(bytes(key))

    @staticmethod
    def new_keystore(path: Path, password: str) -> str:
        """Generate a fresh session key into an encrypted keystore (0600). Returns its address only."""
        return SessionSigner.import_keystore(path, password, secrets.token_bytes(32))

    @staticmethod
    def import_keystore(path: Path, password: str, key: bytes) -> str:
        """Encrypt an existing session key into a keystore (0600). Returns its address only."""
        if len(password) < 12:  # noqa: PLR2004
            raise KeystoreError("keystore password must be at least 12 characters")
        if len(key) != 32:  # noqa: PLR2004
            raise KeystoreError("session key must be 32 bytes")
        if path.exists():
            raise KeystoreError(f"{path} exists; refusing to overwrite a key")
        data = Account.encrypt(key, password, kdf="scrypt")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        return str(Account.from_key(key).address)

    def sign_x402(
        self, *, chain_id: int, validator: str, auth: Authorization, slot: int, token_domain_separator: bytes
    ) -> bytes:
        return session_signature(
            chain_id=chain_id,
            validator=validator,
            session_key=self.__key,
            auth=auth,
            slot=slot,
            token_domain_separator=token_domain_separator,
        )

    def sign_user_op(self, validator: str, op_hash: bytes) -> bytes:
        """UserOp signature for this session: validator || signer || EIP-191(userOpHash) (ADR-026)."""
        return user_op_session_signature(validator, self.__key, op_hash)
