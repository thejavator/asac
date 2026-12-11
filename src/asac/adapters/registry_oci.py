"""External OCI Distribution v1.1 client for :class:`asac.ports.registry.Registry`.

Works with any standard OCI artifact registry (Harbor, Artifactory, GHCR, GitLab Container
Registry, AWS ECR, GCP Artifact Registry, Zot). Every resolved artifact is unpacked into a local
verified cache and validated fail-closed against its deterministic SHA-256 tree digest, optional
``#sha256:...`` pin, and Ed25519 organization public key (P4).
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import shutil
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from asac.adapters.registry_fs import (
    _IGNORED,
    ArtifactKind,
    RegistryEntry,
    RegistryError,
    RegistryIndex,
    _signing_payload,
    compute_dir_digest,
    parse_ref,
)
from asac.ports.registry import Resolved

OCI_MANIFEST_MEDIA = "application/vnd.oci.image.manifest.v1+json"
OCI_EMPTY_CONFIG_MEDIA = "application/vnd.oci.empty.v1+json"
OCI_LAYER_MEDIA = "application/vnd.asac.bundle.v1+tar+gzip"
OCI_INDEX_MEDIA = "application/vnd.asac.index.v1+json"
EMPTY_CONFIG_BYTES = b"{}"
EMPTY_CONFIG_DIGEST = f"sha256:{hashlib.sha256(EMPTY_CONFIG_BYTES).hexdigest()}"


def _artifact_type(kind: ArtifactKind) -> str:
    return f"application/vnd.asac.{kind}.v1"


def _pack_deterministic_targz(src: Path) -> bytes:
    """Pack ``src`` into a deterministic gzipped tar archive (zero mtime, sorted paths)."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tf:
        for item in sorted(src.rglob("*")):
            rel = item.relative_to(src)
            if any(part in _IGNORED for part in rel.parts):
                continue
            if item.is_symlink():
                raise RegistryError(f"symlinks are not permitted in OCI artifacts: {item.name}")
            if item.is_file():
                data = item.read_bytes()
                info = tarfile.TarInfo(name=rel.as_posix())
                info.size = len(data)
                info.mtime = 0
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                info.mode = 0o644
                tf.addfile(info, io.BytesIO(data))
    out = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=0) as gz:
        gz.write(raw.getvalue())
    return out.getvalue()


def _extract_safe_targz(payload: bytes, dest: Path) -> None:
    """Safely extract a gzipped tar archive into ``dest`` (blocks traversal and symlinks)."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    base = dest.resolve()
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as tf:
        for member in tf.getmembers():
            rel = Path(member.name.lstrip("./"))
            if not rel.parts or rel.is_absolute() or ".." in rel.parts:
                raise RegistryError(f"unsafe path in OCI artifact: {member.name}")
            if member.issym() or member.islnk() or member.isdev():
                raise RegistryError(f"forbidden special file in OCI artifact: {member.name}")
            target = (base / rel).resolve()
            if not target.is_relative_to(base):
                raise RegistryError(f"path escapes cache root: {member.name}")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                stream = tf.extractfile(member)
                if stream is not None:
                    target.write_bytes(stream.read())


def _sign_entry(entry: RegistryEntry, private_key_pem: bytes) -> str:
    key = serialization.load_pem_private_key(private_key_pem, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise RegistryError("OCI registry signing key must be Ed25519")
    return base64.b64encode(key.sign(_signing_payload(entry))).decode("ascii")


def _verify_entry_signature(entry: RegistryEntry, public_key_pem: bytes) -> None:
    if not entry.signature:
        raise RegistryError(f"unsigned OCI artifact refused: {entry.ref}")
    key = serialization.load_pem_public_key(public_key_pem)
    if not isinstance(key, Ed25519PublicKey):
        raise RegistryError("OCI registry verification key must be Ed25519")
    try:
        raw_sig = base64.b64decode(entry.signature)
        key.verify(raw_sig, _signing_payload(entry))
    except (ValueError, InvalidSignature) as exc:
        raise RegistryError(f"invalid Ed25519 signature on OCI artifact {entry.ref}") from exc


class OciRegistry:
    """OCI Distribution v1.1 adapter implementing ``asac.ports.registry.Registry``."""

    def __init__(
        self,
        base_url: str,
        cache_dir: Path,
        *,
        namespace: str = "asac",
        token: str | None = None,
        public_key_pem: bytes | None = None,
        private_key_pem: bytes | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.namespace = namespace.strip("/")
        self.cache_dir = cache_dir.resolve()
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._public_key_pem = public_key_pem
        self._private_key_pem = private_key_pem
        headers: dict[str, str] = {"Accept": OCI_MANIFEST_MEDIA}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._client = client or httpx.Client(base_url=self.base_url, headers=headers, timeout=30.0)

    def _repo(self, team: str, name: str) -> str:
        prefix = f"{self.namespace}/" if self.namespace else ""
        return f"{prefix}{team}/{name}"

    def _index_repo(self) -> str:
        return f"{self.namespace}/index" if self.namespace else "asac/index"

    def _push_blob(self, repo: str, data: bytes) -> str:
        digest = f"sha256:{hashlib.sha256(data).hexdigest()}"
        head = self._client.head(f"/v2/{repo}/blobs/{digest}")
        if head.status_code == 200:
            return digest
        start = self._client.post(f"/v2/{repo}/blobs/uploads/")
        if start.status_code not in (200, 202):
            raise RegistryError(f"OCI blob upload init failed for {repo}: HTTP {start.status_code}")
        location = start.headers.get("Location") or f"/v2/{repo}/blobs/uploads/upload"
        sep = "&" if "?" in location else "?"
        put = self._client.put(
            f"{location}{sep}digest={digest}",
            content=data,
            headers={"Content-Type": "application/octet-stream"},
        )
        if put.status_code not in (200, 201):
            raise RegistryError(f"OCI blob upload failed for {repo}: HTTP {put.status_code}")
        return digest

    def _get_blob(self, repo: str, digest: str) -> bytes:
        resp = self._client.get(f"/v2/{repo}/blobs/{digest}")
        if resp.status_code != 200:
            raise RegistryError(f"OCI blob {digest} not found in {repo}: HTTP {resp.status_code}")
        actual = f"sha256:{hashlib.sha256(resp.content).hexdigest()}"
        if actual != digest:
            raise RegistryError(f"OCI blob digest mismatch for {repo}: {actual} != {digest}")
        return resp.content

    def _put_manifest(self, repo: str, tag: str, manifest: dict[str, Any]) -> None:
        resp = self._client.put(
            f"/v2/{repo}/manifests/{tag}",
            content=json.dumps(manifest, sort_keys=True).encode("utf-8"),
            headers={"Content-Type": OCI_MANIFEST_MEDIA},
        )
        if resp.status_code not in (200, 201):
            raise RegistryError(
                f"OCI manifest push failed for {repo}:{tag}: HTTP {resp.status_code}"
            )

    def _get_manifest(self, repo: str, tag: str) -> dict[str, Any]:
        resp = self._client.get(
            f"/v2/{repo}/manifests/{tag}",
            headers={"Accept": OCI_MANIFEST_MEDIA},
        )
        if resp.status_code != 200:
            raise RegistryError(f"OCI artifact {repo}:{tag} not found (HTTP {resp.status_code})")
        data = resp.json()
        if not isinstance(data, dict):
            raise RegistryError(f"invalid OCI manifest for {repo}:{tag}")
        return data

    def _load_index(self) -> RegistryIndex:
        repo = self._index_repo()
        try:
            manifest = self._get_manifest(repo, "latest")
        except RegistryError:
            return RegistryIndex()
        layers = manifest.get("layers") or []
        if not layers:
            return RegistryIndex()
        raw = self._get_blob(repo, str(layers[0]["digest"]))
        return RegistryIndex.model_validate_json(raw.decode("utf-8"))

    def _save_index(self, index: RegistryIndex) -> None:
        repo = self._index_repo()
        raw = index.model_dump_json(indent=2).encode("utf-8")
        cfg_digest = self._push_blob(repo, EMPTY_CONFIG_BYTES)
        layer_digest = self._push_blob(repo, raw)
        manifest: dict[str, Any] = {
            "schemaVersion": 2,
            "mediaType": OCI_MANIFEST_MEDIA,
            "artifactType": OCI_INDEX_MEDIA,
            "config": {
                "mediaType": OCI_EMPTY_CONFIG_MEDIA,
                "digest": cfg_digest,
                "size": len(EMPTY_CONFIG_BYTES),
            },
            "layers": [
                {
                    "mediaType": OCI_INDEX_MEDIA,
                    "digest": layer_digest,
                    "size": len(raw),
                }
            ],
        }
        self._put_manifest(repo, "latest", manifest)

    def publish(
        self,
        source_dir: str,
        ref: str,
        *,
        kind: ArtifactKind = "skill",
        description: str = "",
        sign_key_pem: bytes | None = None,
        key_id: str = "org-oci",
    ) -> Resolved:
        parsed = parse_ref(ref)
        src = Path(source_dir).resolve()
        tree_digest = compute_dir_digest(src)
        if parsed.pinned_digest and f"sha256:{parsed.pinned_digest}" != tree_digest:
            raise RegistryError(f"pinned digest mismatch on publish for {parsed.canonical}")

        key_bytes = sign_key_pem or self._private_key_pem
        entry = RegistryEntry(
            ref=parsed.canonical,
            team=parsed.team,
            name=parsed.name,
            version=parsed.version,
            kind=kind,
            description=description,
            digest=tree_digest,
            published_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            key_id=key_id if key_bytes is not None else None,
        )
        if key_bytes is not None:
            entry = entry.model_copy(update={"signature": _sign_entry(entry, key_bytes)})

        tar_bytes = _pack_deterministic_targz(src)
        repo = self._repo(parsed.team, parsed.name)
        cfg_digest = self._push_blob(repo, EMPTY_CONFIG_BYTES)
        layer_digest = self._push_blob(repo, tar_bytes)
        manifest: dict[str, Any] = {
            "schemaVersion": 2,
            "mediaType": OCI_MANIFEST_MEDIA,
            "artifactType": _artifact_type(kind),
            "config": {
                "mediaType": OCI_EMPTY_CONFIG_MEDIA,
                "digest": cfg_digest,
                "size": len(EMPTY_CONFIG_BYTES),
            },
            "layers": [
                {
                    "mediaType": OCI_LAYER_MEDIA,
                    "digest": layer_digest,
                    "size": len(tar_bytes),
                }
            ],
            "annotations": {
                "org.asac.entry": entry.model_dump_json(),
                "org.asac.digest": tree_digest,
                "org.asac.kind": kind,
            },
        }
        self._put_manifest(repo, parsed.version, manifest)

        index = self._load_index()
        index.entries[parsed.storage_key] = entry
        self._save_index(index)

        cache_path = self.cache_dir / parsed.storage_key
        _extract_safe_targz(tar_bytes, cache_path)
        return Resolved(parsed.canonical, parsed.version, tree_digest, str(cache_path))

    def resolve(self, ref: str) -> Resolved:
        parsed = parse_ref(ref)
        repo = self._repo(parsed.team, parsed.name)
        manifest = self._get_manifest(repo, parsed.version)
        annotations = manifest.get("annotations") or {}
        raw_entry = annotations.get("org.asac.entry")
        if not isinstance(raw_entry, str):
            raise RegistryError(f"OCI manifest for {parsed.canonical} is missing org.asac.entry")
        entry = RegistryEntry.model_validate_json(raw_entry)
        if self._public_key_pem is not None:
            _verify_entry_signature(entry, self._public_key_pem)
        if parsed.pinned_digest and entry.digest != f"sha256:{parsed.pinned_digest}":
            raise RegistryError(
                f"digest mismatch for {parsed.canonical}: expected sha256:{parsed.pinned_digest}"
            )
        layers = manifest.get("layers") or []
        if not layers:
            raise RegistryError(f"OCI manifest for {parsed.canonical} has no bundle layer")
        tar_bytes = self._get_blob(repo, str(layers[0]["digest"]))
        cache_path = self.cache_dir / parsed.storage_key
        _extract_safe_targz(tar_bytes, cache_path)
        actual_digest = compute_dir_digest(cache_path)
        if actual_digest != entry.digest:
            shutil.rmtree(cache_path, ignore_errors=True)
            raise RegistryError(
                f"extracted content digest mismatch for {parsed.canonical}: "
                f"{actual_digest} != {entry.digest}"
            )
        return Resolved(entry.ref, entry.version, actual_digest, str(cache_path))

    def list_entries(self, query: str = "") -> list[RegistryEntry]:
        needle = query.strip().lower()
        index = self._load_index()
        out: list[RegistryEntry] = []
        for entry in index.entries.values():
            haystack = f"{entry.ref} {entry.kind} {entry.description}".lower()
            if not needle or needle in haystack:
                out.append(entry)
        return sorted(out, key=lambda e: e.ref)

    def search(self, query: str) -> list[str]:
        return [e.ref for e in self.list_entries(query)]


def verify_cosign(
    oci_ref: str,
    *,
    key_path: Path | None = None,
    certificate_identity: str | None = None,
    certificate_oidc_issuer: str | None = None,
    cosign: str | None = None,
) -> bool:
    """Verify an OCI artifact signature with ``cosign verify`` (fail-closed)."""
    import subprocess

    binary = cosign or shutil.which("cosign")
    if not binary:
        raise RegistryError("cosign binary not found on PATH; refusing unverified OCI artifact")
    cmd = [binary, "verify"]
    if key_path is not None:
        cmd.extend(["--key", str(key_path)])
    else:
        if not certificate_identity or not certificate_oidc_issuer:
            raise RegistryError(
                "cosign keyless verification requires certificate_identity and "
                "certificate_oidc_issuer"
            )
        cmd.extend(
            [
                "--certificate-identity",
                certificate_identity,
                "--certificate-oidc-issuer",
                certificate_oidc_issuer,
            ]
        )
    cmd.append(oci_ref)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)  # noqa: S603
    if proc.returncode != 0:
        raise RegistryError(
            f"cosign verification failed for {oci_ref}: {proc.stderr.strip()[:200]}"
        )
    return True


__all__ = [
    "OCI_INDEX_MEDIA",
    "OCI_LAYER_MEDIA",
    "OCI_MANIFEST_MEDIA",
    "OciRegistry",
    "verify_cosign",
]
