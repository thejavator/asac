"""Content-addressed, SHA-256 verified, Ed25519 signed Registry adapter (Étape 4 / § 8.5).

Implements ``asac.ports.registry.Registry`` for skills, hooks, providers, and Golden Path
templates. Every resolved artifact has its SHA-256 directory digest verified against the
stored content (and against any pinned ``#sha256:...`` digest or Ed25519 org signature).
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import BaseModel, ConfigDict, Field

from asac.ports.registry import Resolved

ArtifactKind = Literal["skill", "hook", "provider", "template"]

_REF_RE = re.compile(
    r"^(?:(?P<host>[a-z0-9.-]+\.[a-z]{2,})/)?"
    r"(?P<team>[a-z0-9][a-z0-9._-]{0,62})/"
    r"(?P<name>[a-z0-9][a-z0-9._-]{0,62})"
    r"@(?P<version>[A-Za-z0-9][A-Za-z0-9._+-]{0,62})"
    r"(?:#sha256:(?P<digest>[0-9a-f]{64}))?$"
)
_IGNORED = frozenset({".DS_Store", "__pycache__", ".git"})


class RegistryError(Exception):
    """Raised on invalid ref, missing artifact, digest mismatch, or invalid signature."""


class ParsedRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str | None = None
    team: str
    name: str
    version: str
    pinned_digest: str | None = None

    @property
    def canonical(self) -> str:
        prefix = f"{self.host}/" if self.host else ""
        return f"{prefix}{self.team}/{self.name}@{self.version}"

    @property
    def storage_key(self) -> str:
        return f"{self.team}/{self.name}/{self.version}"


class RegistryEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ref: str
    team: str
    name: str
    version: str
    kind: ArtifactKind = "skill"
    description: str = ""
    digest: str  # "sha256:<64 hex>"
    published_at: str
    key_id: str | None = None
    signature: str | None = None  # base64 Ed25519 signature over canonical entry fields


class RegistryIndex(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1"
    entries: dict[str, RegistryEntry] = Field(default_factory=dict)


def parse_ref(ref: str) -> ParsedRef:
    m = _REF_RE.match(ref.strip())
    if m is None:
        raise RegistryError(
            f"invalid registry ref '{ref}' (expected [host/]team/name@version[#sha256:...])"
        )
    return ParsedRef(
        host=m.group("host"),
        team=m.group("team"),
        name=m.group("name"),
        version=m.group("version"),
        pinned_digest=m.group("digest"),
    )


def compute_dir_digest(root: Path) -> str:
    """Compute a deterministic ``sha256:<hex>`` digest over all files under ``root``."""
    if not root.is_dir():
        raise RegistryError(f"artifact directory does not exist: {root}")
    h = hashlib.sha256()
    root_resolved = root.resolve()
    files: list[Path] = []
    for p in sorted(root.rglob("*")):
        if any(part in _IGNORED for part in p.relative_to(root).parts):
            continue
        if p.is_symlink():
            raise RegistryError(f"symlinks are not permitted in registry artifacts: {p.name}")
        if p.is_file():
            if not p.resolve().is_relative_to(root_resolved):
                raise RegistryError(f"path escapes artifact root: {p}")
            files.append(p)
    if not files:
        raise RegistryError(f"artifact directory is empty: {root}")
    for f in files:
        rel = f.relative_to(root).as_posix()
        data = f.read_bytes()
        h.update(rel.encode("utf-8") + b"\0" + str(len(data)).encode("ascii") + b"\0")
        h.update(data + b"\n")
    return f"sha256:{h.hexdigest()}"


def _signing_payload(entry: RegistryEntry) -> bytes:
    return json.dumps(
        {
            "ref": entry.ref,
            "kind": entry.kind,
            "digest": entry.digest,
            "published_at": entry.published_at,
            "key_id": entry.key_id,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


class FilesystemRegistry:
    """Filesystem-backed enterprise registry implementing ``asac.ports.registry.Registry``."""

    def __init__(
        self,
        root: Path,
        *,
        public_key_pem: bytes | None = None,
        private_key_pem: bytes | None = None,
    ) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._public_key_pem = public_key_pem
        self._private_key_pem = private_key_pem

    @property
    def _index_path(self) -> Path:
        return self.root / "index.json"

    def _load_index(self) -> RegistryIndex:
        if not self._index_path.is_file():
            return RegistryIndex()
        return RegistryIndex.model_validate_json(self._index_path.read_text(encoding="utf-8"))

    def _save_index(self, index: RegistryIndex) -> None:
        self._index_path.write_text(index.model_dump_json(indent=2) + "\n", encoding="utf-8")

    def publish(
        self,
        source_dir: str,
        ref: str,
        *,
        kind: ArtifactKind = "skill",
        description: str = "",
        sign_key_pem: bytes | None = None,
        key_id: str = "org-registry",
    ) -> Resolved:
        parsed = parse_ref(ref)
        src = Path(source_dir).resolve()
        digest = compute_dir_digest(src)
        if parsed.pinned_digest and f"sha256:{parsed.pinned_digest}" != digest:
            raise RegistryError(f"pinned digest mismatch on publish for {parsed.canonical}")

        index = self._load_index()
        existing = index.entries.get(parsed.storage_key)
        if existing is not None:
            if existing.digest != digest:
                raise RegistryError(
                    f"immutable version already published with different digest: {parsed.canonical}"
                )
            dest = self.root / "artifacts" / parsed.storage_key
            return Resolved(parsed.canonical, parsed.version, existing.digest, str(dest))

        dest = self.root / "artifacts" / parsed.storage_key
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True, exist_ok=True)
        for f in sorted(src.rglob("*")):
            if any(part in _IGNORED for part in f.relative_to(src).parts):
                continue
            if f.is_file():
                rel = f.relative_to(src)
                out = dest / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, out)

        key_bytes = sign_key_pem or self._private_key_pem
        entry = RegistryEntry(
            ref=parsed.canonical,
            team=parsed.team,
            name=parsed.name,
            version=parsed.version,
            kind=kind,
            description=description,
            digest=digest,
            published_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            key_id=key_id if key_bytes is not None else None,
        )
        if key_bytes is not None:
            priv = serialization.load_pem_private_key(key_bytes, password=None)
            if not isinstance(priv, Ed25519PrivateKey):
                raise RegistryError("registry signing key must be Ed25519")
            sig = base64.b64encode(priv.sign(_signing_payload(entry))).decode("ascii")
            entry = entry.model_copy(update={"signature": sig})

        index.entries[parsed.storage_key] = entry
        self._save_index(index)
        return Resolved(parsed.canonical, parsed.version, digest, str(dest))

    def resolve(
        self,
        ref: str,
        *,
        expected_digest: str | None = None,
        public_key_pem: bytes | None = None,
        require_signature: bool = False,
    ) -> Resolved:
        parsed = parse_ref(ref)
        index = self._load_index()
        entry = index.entries.get(parsed.storage_key)
        if entry is None:
            raise RegistryError(f"artifact not found in registry: {parsed.canonical}")

        artifact_dir = self.root / "artifacts" / parsed.storage_key
        actual_digest = compute_dir_digest(artifact_dir)
        if actual_digest != entry.digest:
            raise RegistryError(
                f"digest mismatch for {parsed.canonical}: index has {entry.digest}, "
                f"disk has {actual_digest} (possible tampering)"
            )

        want_digest = expected_digest or (
            f"sha256:{parsed.pinned_digest}" if parsed.pinned_digest else None
        )
        if want_digest is not None:
            normalized = (
                want_digest if want_digest.startswith("sha256:") else f"sha256:{want_digest}"
            )
            if actual_digest != normalized:
                raise RegistryError(
                    f"pinned digest mismatch for {parsed.canonical}: "
                    f"expected {normalized}, got {actual_digest}"
                )

        pub_bytes = public_key_pem or self._public_key_pem
        if require_signature or pub_bytes is not None:
            if not entry.signature:
                raise RegistryError(f"artifact {parsed.canonical} is not signed")
            if pub_bytes is None:
                raise RegistryError("public key is required to verify artifact signature")
            pub = serialization.load_pem_public_key(pub_bytes)
            if not isinstance(pub, Ed25519PublicKey):
                raise RegistryError("verification key must be Ed25519")
            try:
                pub.verify(
                    base64.b64decode(entry.signature, validate=True), _signing_payload(entry)
                )
            except (InvalidSignature, ValueError) as exc:
                raise RegistryError(
                    f"signature verification failed for {parsed.canonical}"
                ) from exc

        return Resolved(entry.ref, entry.version, actual_digest, str(artifact_dir))

    def search(self, query: str, *, kind: ArtifactKind | None = None) -> list[str]:
        q = query.strip().lower()
        index = self._load_index()
        hits: list[str] = []
        for entry in sorted(index.entries.values(), key=lambda e: e.ref):
            if kind is not None and entry.kind != kind:
                continue
            haystack = f"{entry.ref} {entry.kind} {entry.description}".lower()
            if not q or q in haystack:
                hits.append(entry.ref)
        return hits

    def install(
        self,
        ref: str,
        dest_dir: Path,
        *,
        expected_digest: str | None = None,
        public_key_pem: bytes | None = None,
        require_signature: bool = False,
    ) -> Resolved:
        """Resolve, verify digest/signature, and copy the artifact cleanly to ``dest_dir``."""
        resolved = self.resolve(
            ref,
            expected_digest=expected_digest,
            public_key_pem=public_key_pem,
            require_signature=require_signature,
        )
        src = Path(resolved.path)
        dest_dir.mkdir(parents=True, exist_ok=True)
        for f in sorted(src.rglob("*")):
            if f.is_file():
                out = dest_dir / f.relative_to(src)
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, out)
        return Resolved(resolved.ref, resolved.version, resolved.digest, str(dest_dir))
