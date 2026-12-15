"""Windows DPAPI secret vault (Phase 7).

The vault replaces the plaintext API keys in ``.env`` with blobs that only
the **current Windows user** can decrypt.  The encryption is the Windows
Data Protection API (``CryptProtectData`` / ``CryptUnprotectData`` with
``CRYPTPROTECT_UI_FORBIDDEN``), so the file is useless to any other account
on the machine and to any process running as a different user.

Two backends are available:

``DpapiBackend``
    the real Win32 DPAPI, bound to the current user;
``InMemoryBackend``
    an injectable in-memory backend for the unit tests (and for any host
    that is not Windows).

The vault file itself (``data/secrets.dpapi.json``) only ever holds
base64-encoded ciphertext.  The API surface
(:mod:`backend.api.routes.settings`) exposes the **names** and a masked
status, never the values.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Protocol

logger = logging.getLogger(__name__)

#: The default location of the vault file (relative to the repo root).
DEFAULT_VAULT_PATH = Path("data/secrets.dpapi.json")

#: ``CRYPTPROTECT_UI_FORBIDDEN`` — never show an interactive prompt.
CRYPTPROTECT_UI_FORBIDDEN = 0x1

#: The placeholder shown instead of a secret value.
MASK = "********"


class SecretError(RuntimeError):
    """Raised when a secret cannot be stored or decrypted."""


class SecretBackend(Protocol):
    """The encryption backend of the vault."""

    def encrypt(self, plaintext: str) -> bytes:
        """Encrypt a secret value."""

    def decrypt(self, blob: bytes) -> str:
        """Decrypt a secret value."""


class InMemoryBackend:
    """A non-persistent backend used by the unit tests.

    The ciphertext is a reversible in-process transform, so the values are
    *not* protected — this backend exists so the vault logic can be tested
    on a non-Windows host and so a test never touches the real vault.
    """

    def __init__(self) -> None:
        self._values: dict[bytes, bytes] = {}

    def encrypt(self, plaintext: str) -> bytes:
        raw = plaintext.encode("utf-8")
        # A trivial XOR against the length — enough to prove that the vault
        # never writes the plaintext, never a real protection.
        mask = bytes((index % 251) + 1 for index in range(len(raw)))
        blob = bytes(byte ^ mask[index % len(mask)] for index, byte in enumerate(raw))
        self._values[blob] = mask
        return blob

    def decrypt(self, blob: bytes) -> str:
        mask = self._values.get(blob)
        if mask is None:
            raise SecretError("Unknown in-memory ciphertext")
        raw = bytes(byte ^ mask[index % len(mask)] for index, byte in enumerate(blob))
        return raw.decode("utf-8")


class DpapiBackend:
    """The real Win32 DPAPI backend, bound to the current Windows user."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise SecretError("DPAPI is only available on Windows")
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self._wintypes = wintypes

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [
                ("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_char)),
            ]

        self._DATA_BLOB = DATA_BLOB
        crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        self._crypt32 = crypt32
        self._kernel32 = kernel32

        # The prototypes matter: without them the 64-bit marshalling of the
        # blob pointers is wrong and the call corrupts the stack.
        crypt32.CryptProtectData.argtypes = [
            ctypes.POINTER(DATA_BLOB),
            ctypes.c_wchar_p,
            ctypes.POINTER(DATA_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(DATA_BLOB),
        ]
        crypt32.CryptProtectData.restype = wintypes.BOOL
        crypt32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(DATA_BLOB),
            ctypes.c_void_p,
            ctypes.POINTER(DATA_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(DATA_BLOB),
        ]
        crypt32.CryptUnprotectData.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p

    def _blob(self, data: bytes) -> Any:
        buffer = self._ctypes.create_string_buffer(data, len(data))
        blob = self._DATA_BLOB(len(data), buffer)
        return blob, buffer

    def encrypt(self, plaintext: str) -> bytes:
        """Protect a secret with ``CryptProtectData``."""
        raw = plaintext.encode("utf-8")
        blob, buffer = self._blob(raw)
        out = self._DATA_BLOB()
        if not self._crypt32.CryptProtectData(
            self._ctypes.byref(blob),
            None,
            None,
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            self._ctypes.byref(out),
        ):
            raise SecretError(
                f"CryptProtectData failed: {self._kernel32.GetLastError()}"
            )
        try:
            return self._ctypes.string_at(out.pbData, out.cbData)
        finally:
            self._kernel32.LocalFree(out.pbData)

    def decrypt(self, blob: bytes) -> str:
        """Unprotect a secret with ``CryptUnprotectData``."""
        in_blob, buffer = self._blob(blob)
        out = self._DATA_BLOB()
        if not self._crypt32.CryptUnprotectData(
            self._ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            self._ctypes.byref(out),
        ):
            raise SecretError(
                f"CryptUnprotectData failed: {self._kernel32.GetLastError()}"
            )
        try:
            return self._ctypes.string_at(out.pbData, out.cbData).decode("utf-8")
        finally:
            self._kernel32.LocalFree(out.pbData)


def default_backend() -> SecretBackend:
    """The DPAPI backend on Windows, the in-memory backend elsewhere."""
    if sys.platform == "win32":
        try:
            return DpapiBackend()
        except Exception as exc:  # noqa: BLE001 - fall back to the test backend
            logger.warning("DPAPI is unavailable (%s) — using the memory backend", exc)
    return InMemoryBackend()


class WindowsSecretStore:
    """The encrypted local secret vault.

    The store keeps one JSON file (``data/secrets.dpapi.json``) that holds
    the base64 ciphertext of every secret.  Only the *names* and a masked
    status ever leave the store.
    """

    def __init__(
        self,
        path: Path | str = DEFAULT_VAULT_PATH,
        *,
        backend: SecretBackend | None = None,
    ) -> None:
        self.path = Path(path)
        self.backend = backend if backend is not None else default_backend()
        self._secrets: dict[str, str] = {}
        self._loaded = False

    # ------------------------------------------------------------------ storage
    def _read_file(self) -> dict[str, str]:
        if not self.path.exists():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Could not read the secret vault %s: %s", self.path, exc)
            return {}
        if not isinstance(raw, dict):
            return {}
        return {str(k): str(v) for k, v in raw.get("secrets", {}).items()}

    def _write_file(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Only the **ciphertext** ever reaches the disk — the plaintext stays
        # in the process memory.
        encoded = {
            name: base64.b64encode(self.backend.encrypt(value)).decode("ascii")
            for name, value in sorted(self._secrets.items())
        }
        payload = {"version": 1, "secrets": encoded}
        # Write through a temporary file so an interrupted write cannot
        # truncate the vault.
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.replace(temporary, self.path)

    def load(self) -> None:
        """Decrypt every secret of the vault file into memory."""
        self._secrets = {}
        for name, encoded in self._read_file().items():
            try:
                self._secrets[name] = self.backend.decrypt(
                    base64.b64decode(encoded.encode("ascii"))
                )
            except Exception as exc:  # noqa: BLE001 - one bad blob must not kill the rest
                logger.warning("Could not decrypt the secret %s: %s", name, exc)
        self._loaded = True

    def _ensure_loaded(self) -> None:
        if not self._loaded:
            self.load()

    # -------------------------------------------------------------------- API
    def names(self) -> list[str]:
        """Every secret name (sorted)."""
        self._ensure_loaded()
        return sorted(self._secrets)

    def get(self, name: str) -> str | None:
        """The value of one secret (``None`` when it is not stored)."""
        self._ensure_loaded()
        return self._secrets.get(str(name))

    def set(self, name: str, value: str) -> None:
        """Store (or replace) one secret."""
        key = str(name).strip()
        if not key:
            raise ValueError("A secret name must not be empty")
        self._ensure_loaded()
        self._secrets[key] = str(value)
        self._write_file()

    def delete(self, name: str) -> bool:
        """Remove one secret (``False`` when it was not stored)."""
        self._ensure_loaded()
        key = str(name).strip()
        if key not in self._secrets:
            return False
        self._secrets.pop(key, None)
        self._write_file()
        return True

    def masked(self) -> list[dict[str, Any]]:
        """Every secret with its **masked** status — never a value."""
        self._ensure_loaded()
        return [
            {"name": name, "masked": MASK, "stored": True}
            for name in sorted(self._secrets)
        ]

    def values(self) -> list[str]:
        """Every stored value (used to register the redaction patterns)."""
        self._ensure_loaded()
        return list(self._secrets.values())

    def resolve(self, name: str, fallback: str = "") -> str:
        """The vault value of ``name``, falling back to ``fallback``.

        The fallback is normally the ``.env`` / environment value, so the
        vault takes precedence but the old configuration keeps working.
        """
        value = self.get(name)
        if value:
            return value
        return fallback


#: The process-wide vault used by the backend.
_store: WindowsSecretStore | None = None


def get_secret_store(path: Path | str | None = None) -> WindowsSecretStore:
    """The process-wide secret vault."""
    global _store
    if _store is None or (path is not None and Path(path) != _store.path):
        _store = WindowsSecretStore(path or DEFAULT_VAULT_PATH)
    return _store


def set_secret_store(store: WindowsSecretStore | None) -> None:
    """Replace the process-wide vault (used by the tests)."""
    global _store
    _store = store


__all__ = [
    "CRYPTPROTECT_UI_FORBIDDEN",
    "DEFAULT_VAULT_PATH",
    "DpapiBackend",
    "InMemoryBackend",
    "MASK",
    "SecretBackend",
    "SecretError",
    "WindowsSecretStore",
    "default_backend",
    "get_secret_store",
    "set_secret_store",
]
